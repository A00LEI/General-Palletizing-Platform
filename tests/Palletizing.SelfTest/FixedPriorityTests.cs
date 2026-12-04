using System.Reflection;
using Palletizing.Core;
using Palletizing.Testing;

internal static class FixedPriorityTests
{
    private static void Check(bool ok,string why){if(!ok)throw new Exception(why);}
    private static OrderLine Line(string sku,int quantity,int upt=16)=>new(){Sku=sku,Quantity=quantity,
        Length=310,Width=208,Height=300,Weight=2500,UnitsPerTier=upt,CanSupportIntermediatePallet=true};
    private static OrderPlanner.CandidatePlan Build(List<OrderLine> lines,HashSet<string> protect,int cap=int.MaxValue)=>
        (OrderPlanner.CandidatePlan)typeof(OrderPlanner).GetMethod("BuildArhatCandidate",BindingFlags.Static|BindingFlags.NonPublic)!
            .Invoke(null,new object[]{new PalletSpecification(),5,lines,lines.ToDictionary(l=>l.Sku,l=>l.Quantity),
                new HashSet<string>(),protect,int.MaxValue,new OrderPlanner.PlanningClock(TimeSpan.FromSeconds(15)),cap,false})!;
    private static void Replay(OrderPlanResult r,PlannerOptions o)
    {
        Check(r.Success&&r.IsExecutable&&r.Summary.ConservationOk,"生产完整成功与守恒");
        Check(ApproachPlanner.Plan(r.ArhatStacks,r.SkuCallSequence,o,()=>false,true).Status==ApproachStatus.Passed,"独立未缓存原点位重放");
    }
    internal static void Production()
    {
        var request=new OrderPlanRequest{OrderId="SYNTH-FIXED",Lines=new(){Line("TEST-A",24)}};
        var o=new PlannerOptions(); var r=new OrderPlanner(o).Plan(request); Replay(r,o);
        Check(r.Summary.ArhatStackCount==1 && r.Summary.PhysicalPalletCount==2 && r.Quality.Height==745,"24箱保留16固定+145托盘+8尾数，高745，不为省托改600");
        Check(r.Search.RetainedFixedLayerCount==1 && r.Search.RetainedFixedCartonCount==16 && r.Search.FixedRetentionOptimalityProven,"保留统计来自实际层");
        var fixedLayer=r.ArhatStacks[0].Layers[0];
        Check(fixedLayer.IsFixedPattern&&fixedLayer.Boxes.Count==16&&fixedLayer.FixedPatternBlockId!=null&&!fixedLayer.IsTopMerged,"固定层身份及保护；上方自由尾数允许自行合并");
        Check(r.Search.FixedBlockDecisions.Single().Retained && r.ArhatStacks[0].Layers.Last().Boxes.Count==8,"保留决策与尾数数量真实");
        Check(r.Search.FeasibleHeightGroups.Any(g=>g.FixedLayerCount==1&&g.ArhatPhysicalPalletCount==2),"高度分组包括保留等级");
        Check(!r.Search.PrimaryObjectivesProven,"旧无约束托盘下界1不能冒充新目标最优证明");
        var again=new OrderPlanner(o).Plan(request);
        Check(JsonOrderAdapter.Write(r.ArhatStacks)==JsonOrderAdapter.Write(again.ArhatStacks) && JsonOrderAdapter.Write(r.TaskSteps)==JsonOrderAdapter.Write(again.TaskSteps),"固定层输出确定性");
        var copy=System.Text.Json.JsonSerializer.Deserialize<OrderPlanResult>(JsonOrderAdapter.Write(r),JsonOrderAdapter.Options)!;
        Check(copy.ArhatStacks[0].Layers[0].FixedPatternBlockId==fixedLayer.FixedPatternBlockId && copy.Search.FixedBlockDecisions.Single().Retained,"新增JSON字段往返");
        var changed=r.ArhatStacks.Select(TopLayerMerger.CloneStack).ToList();changed[0].Layers[0].Boxes[0].X++;
        Check(!FixedPatternPolicy.Validate(changed,request.Lines,o.Pallet,()=>false),"最终证书不能只信固定标签，模板坐标被改必须拒绝");
        var historical=System.Text.Json.JsonSerializer.Deserialize<OrderPlanResult>("{}",JsonOrderAdapter.Options)!;
        Check(historical.PlanningContext==null && historical.Search.RetainedFixedLayerCount==0,"旧JSON不冒充认证");
        var cancel=new PlannerOptions{CancellationToken=new CancellationToken(true)};
        var cancelled=new OrderPlanner(cancel).Plan(request);
        Check(!cancelled.Success && cancelled.Search.FixedBlockDecisions.All(d=>d.Reason!="NotRetainedInSelectedPlan"),"取消不报告固定不可行");
    }
    internal static void Reservations()
    {
        var a=Line("A",1,20);a.Length=200;a.Width=180;a.Height=100;
        var b=Line("B",16);
        var lines=new List<OrderLine>{a,b};
        var built=Build(lines,new(){"B"},3);
        Check(built.Stacks.SelectMany(s=>s.Layers).Single(l=>l.IsFixedPattern).Boxes.Count==16,"A尾数不吞B整层且cap3不缩掉16箱");
        Check(built.Stacks.SelectMany(s=>s.Layers).Where(l=>l.Boxes.Any(x=>x.Sku=="A")).All(l=>l.Boxes.All(x=>x.Sku=="A")),"自由层不借保护块填缝");
        var noSupport=Line("B",24);noSupport.CanSupportIntermediatePallet=false;
        var terminal=Build(new(){noSupport},new(){"B"});
        Check(terminal.Stacks.Count==2 && terminal.Stacks[0].Layers[0].IsFixedPattern && !terminal.Stacks[0].Layers[0].HasIntermediatePalletAbove,"不能承上托的固定层保留并结束该垛");
        var mixed=new List<OrderLine>{Line("A",8),Line("B",8)};
        var together=Build(mixed,new(){"A"},1);
        Check(together.Stacks.Count==1&&together.Stacks[0].Layers.Single().IsFixedPattern&&together.Stacks[0].Layers[0].Boxes.Select(x=>x.Sku).Distinct().Count()==2,"连续同型同UPT跨SKU固定块");
        var o=new PlannerOptions();var result=new OrderPlanner(o).Plan(new(){OrderId="FIXED-MIXED",Lines=mixed});Replay(result,o);
        Check(result.Search.RetainedFixedCartonCount==16 && result.Search.FixedBlockDecisions.Single().Skus.Count==2,"真实SKU及诊断跨SKU配额");
        var mismatch=new List<OrderLine>{Line("A",8),Line("B",8,20)};
        Check(FixedPatternPolicy.Reservations(FixedPatternPolicy.Tokens(mismatch,mismatch.ToDictionary(l=>l.Sku,l=>l.Quantity)),new HashSet<string>(),()=>false).Count==0,"UPT不同不能凑固定整层");
        var upper=together.Stacks[0].Layers[0];
        var pair=new ArhatStackPlan{Layers=new(){new(){Kind=LayerKind.Cartons,Height=100},new(){Kind=LayerKind.IntermediatePallet,Height=145},upper}};
        Check(!FixedPatternPolicy.CanMergeTop(pair),"仅顶层固定也受保护");
        Check(TopLayerMerger.TryMerge(pair,o.Pallet,5,.9,new Dictionary<string,int>{{"A",0},{"B",1}},()=>false)==TopMergeStatus.NotApplicable,"旧同步合并入口不能绕过保护");
        var oldKey=TopSnapshotPool.Key(upper); var clone=TopLayerMerger.CloneLayer(upper); clone.FixedPatternBlockId="OTHER";
        Check(TopSnapshotPool.Key(clone)!=oldKey,"保护身份隔离快照键");
    }
    internal static void Objective()
    {
        var retained=Build(new(){Line("A",24)},new(){"A"});
        Check(OrderPlanner.LayerCapacityCeiling(retained,false)==8,"单SKU模式容量超过最大普通层只产生重复布局");
        Check(OrderPlanner.LayerCapacityCeiling(retained,true)==16,"混合柱可能保留比单SKU回溯更长的前缀，必须保留原容量范围");
        retained.Quality=new(){Height=745,MinimumFeasibleHeight=745};
        var free=new OrderPlanner.CandidatePlan{Stacks=new(){new(){Layers=new(){new(){Kind=LayerKind.Cartons,Height=600}}}},Quality=new(){Height=600,MinimumFeasibleHeight=600},FixedLayerCount=999};
        Check(OrderPlanner.CompareBound(1,FixedRetention.Measure(retained.Stacks),2,free)<0,"旧一托incumbent不能压过两托固定层；忽略失真旧计数");
        Check(OrderPlanner.CompareBound(2,FixedRetention.Measure(retained.Stacks),2,free)>0,"少总垛仍优先");
        var frontier=new List<OrderPlanner.CandidatePlan>{free};
        Check(OrderPlanner.SelectHeightWindow(frontier,retained,25,QualityPolicy.LowFirst)==retained&&retained.Quality.MinimumFeasibleHeight==745,"不能用无固定层600+25窗口剪745固定方案");
        var o=new PlannerOptions(); var diag=new SearchDiagnostics();
        using(var scheduler=new OrderPlanner.TopWorkScheduler(o,new OrderPlanner.PlanningClock(TimeSpan.FromSeconds(15)),
            new ApproachCollisionMemo(),diag,_=>{},()=>free))
        {
            Check(!scheduler.DominatedForTest(retained),"顶部调度旧少托上界不可剪更保固定父方案");
            Check(!scheduler.CompleteHeightDominatedForTest(retained,745),"顶部高度窗按固定保留分组");
        }
        var small=new FixedRetention(1,8); var large=new FixedRetention(1,16);
        Check(large.CompareTo(small)<0,"同固定层数优先覆盖更多箱");
    }
}
