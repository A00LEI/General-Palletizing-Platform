using Palletizing.Core;

internal static class LowFirstQualityTests
{
    private static void Check(bool value,string message){if(!value)throw new Exception(message);}
    internal static void Run()
    {
        var low=new LayoutQuality{Height=500,VerticalMaterialCenter=100,MaterialHeightRms=120,SlabVoidRatio=.3};
        var high=new LayoutQuality{Height=500,VerticalMaterialCenter=200,MaterialHeightRms=220,SlabVoidRatio=0};
        Check(LayoutScoring.Compare(low,high)>0&&LayoutScoring.Compare(low,high,QualityPolicy.LowFirst)<0,"新旧偏好必须区分，不是只新增显示字段");
        high.VerticalMaterialCenter=100;
        Check(LayoutScoring.Compare(low,high,QualityPolicy.LowFirst)<0,"均值相同时惩罚更高的二阶矩");
        var flat=Enumerable.Range(0,4).Select(i=>new BoxPlacement{Sku="A",PalletId="P",PlacementId="B"+i,
            X=50+i%2*100,Y=50+i/2*100,Z=100,Length=100,Width=100,Height=100,StackLevel=1}).ToList();
        var tower=flat.Select(TopLayerMerger.CloneBox).ToList();
        for(var i=0;i<4;i++){tower[i].X=50;tower[i].Y=50;tower[i].Z=(i+1)*100;tower[i].StackLevel=i+1;}
        var a=LayoutScoring.Measure(flat);var b=LayoutScoring.Measure(tower);
        Check(Math.Abs(a.MaterialHeightRms-100/Math.Sqrt(3))<1e-10&&Math.Abs(b.MaterialHeightRms-400/Math.Sqrt(3))<1e-10,"连续体积分不是只取箱中心平方");
        Check(LayoutScoring.Compare(a,b,QualityPolicy.LowFirst)<0,"低而铺满优于独柱");
        var memo=new LayoutQualityMemo();var first=memo.Measure(tower);var hit=memo.Measure(tower);
        Check(first.MaterialHeightRms==b.MaterialHeightRms&&hit.MaterialHeightRms==b.MaterialHeightRms,"缓存/克隆不能丢失RMS");
        OrderPlanner.CandidatePlan Candidate(int height,double center)=>new(){Order=new(){new(){Sku="A"}},Quality=new(){Height=height,VerticalMaterialCenter=center}};
        var frontier=new List<OrderPlanner.CandidatePlan>();var baseline=Candidate(100,90);var tooHigh=Candidate(126,10);
        OrderPlanner.SelectHeightWindow(frontier,baseline,25,QualityPolicy.LowFirst);
        Check(OrderPlanner.SelectHeightWindow(frontier,tooHigh,25,QualityPolicy.LowFirst)==baseline,"低物料位置不能突破25mm窗口");
        var boundary=Candidate(125,20);
        Check(OrderPlanner.SelectHeightWindow(frontier,boundary,25,QualityPolicy.LowFirst)==boundary,"25mm边界允许新偏好取舍");
        Check(new PlannerOptions(true).QualityPolicy==QualityPolicy.Legacy,"验收前不得切换生产默认");
    }
}
