using Palletizing.Core;
using Palletizing.Testing;

internal static class CrossSkuTopTests
{
    private static void Check(bool ok,string message){if(!ok)throw new Exception(message);}
    internal static List<BoxPlacement> Boxes()=>Enumerable.Range(0,6).Select(i=>new BoxPlacement {
        PlacementId="B"+i,Sequence=i+1,Sku=i<3?"A":"B",PalletId="TOP",LayerIndex=0,
        Length=200,Width=200,Height=100,Z=100,Orientation=1,Weight=i<3?1000:2000 }).ToList();
    internal static void Run()
    {
        var boxes=Boxes(); var before=JsonOrderAdapter.Write(boxes);
        var ranks=new Dictionary<string,int>{{"A",0},{"B",1}};
        var o=new PlannerOptions {Pallet=new(){Length=610,Width=210,MaxStackHeight=200,IntermediatePalletHeight=50},
            Gripper=new(){Length=80,Width=70,Height=50}};
        List<List<BoxPlacement>> Columns(bool cross)=>TopLayerMerger.ColumnSteps(boxes,0,o.Pallet,5,ranks,2,()=>false,false,
            crossSku:cross).Where(x=>x!=null).Select(x=>x!).ToList();
        Check(Columns(false).Count==0,"原A3/B3分别组列需四列，三列宽托盘放不下");
        var combined=Columns(true);
        Check(combined.Count>0,"联合成三列，每列A底B顶，真实数量不变");
        foreach(var raw in combined)
        {
            Check(raw.Count==6&&raw.Count(b=>b.StackLevel==1)==3&&raw.Where(b=>b.StackLevel==1).All(b=>b.Sku=="A"),"按真实SKU拓扑填列");
            Check(raw.Select(b=>b.PlacementId).Distinct().Count()==6 && raw.All(b=>b.Weight==(b.Sku=="A"?1000:2000)),"真实ID及重量保留");
            var stack=new ArhatStackPlan{StackId="TOP",TotalHeight=200,Layers=new(){new(){Kind=LayerKind.Cartons,Height=200,IsTopMerged=true,Boxes=raw}}};
            Check(ApproachPlanner.ValidateGeometry(new[]{stack},new[]{"A","B"},o,()=>false,out _),"真实同高支撑及引用");
            Check(ApproachPlanner.Plan(new[]{stack},new[]{"A","B"},o,()=>false).Status==ApproachStatus.Passed,"真实SKU路径认证");
            Check(ApproachPlanner.Plan(new[]{stack},new[]{"A","B"},o,()=>false,true).Status==ApproachStatus.Passed,"最终原点位重放");
        }
        Check(before==JsonOrderAdapter.Write(boxes),"候选不能污染父层/身份");
        var gapRanks=new Dictionary<string,int>{{"A",0},{"B",2},{"OTHER",1}};
        Check(ContinuousGeometryRuns.Create(boxes,gapRanks).Count==2,"不能把在别处出现的中间SKU从整单顺序中抹掉");
        using(var memo=new TopColumnMemo(o,()=>false))
        {
            Check(memo.Steps(boxes,0,ranks,2,false,true).Any(x=>x!=null),"跨SKU候选进入共享列服务");
            Check(!memo.Steps(boxes,0,gapRanks,2,false,true).Any(x=>x!=null),"不同调用间隔不能复用跨SKU列结果");
        }
        Check(!TopLayerMerger.ColumnSteps(boxes,0,o.Pallet,5,ranks,2,()=>true,false,crossSku:true).Any(),"取消不生成不完整新列");
        var big=new PlannerOptions{Pallet=new(){Length=610,Width=410,MaxStackHeight=300},Gripper=new(){Length=80,Width=70,Height=50}};
        var metrics=new TopWorkMetrics();
        var layouts=TopLayerMerger.LayoutSteps(boxes.Take(3).ToList(),boxes.Skip(3).ToList(),0,big,ranks,1,()=>false,()=>false,metrics:metrics)
            .Where(x=>x!=null).Select(x=>x!).ToList();
        Check(metrics.CrossSkuBlockAttempts>0 && metrics.CrossSkuColumnJobs>0 && metrics.CrossSkuColumnLayouts>0,"原候选后追加跨SKU块及列，记录实际工作量");
        Check(layouts.Any(x=>x.Count==6&&x.All(b=>b.StackLevel==1)),"同尺寸连续段组成共同底面矩形块");
        var mixedAxes=Boxes(); mixedAxes[0].Length=300;mixedAxes[0].Width=200;
        mixedAxes[3].Length=200;mixedAxes[3].Width=300;
        Check(!GeometryTypeKey.From(mixedAxes[0]).Equals(GeometryTypeKey.From(mixedAxes[3])),"原始长宽互换不混组");
        Check(before==JsonOrderAdapter.Write(boxes),"块和列均不改变原SKU列表");
    }
}
