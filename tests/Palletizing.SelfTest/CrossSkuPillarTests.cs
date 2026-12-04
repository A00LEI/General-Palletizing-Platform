using System.Reflection;
using Palletizing.Core;
using Palletizing.Testing;

internal static class CrossSkuPillarTests
{
    private static void Check(bool ok,string message){if(!ok)throw new Exception(message);}
    internal static OrderLine Line(string sku,int count,int upt=8) => new(){Sku=sku,Quantity=count,
        Length=450,Width=450,Height=100,UnitsPerTier=upt,Weight=sku=="A"?1000:2000,CanSupportIntermediatePallet=true};
    internal static OrderPlanner.CandidatePlan Build(List<OrderLine> lines,PlannerOptions o,bool mixed) =>
        (OrderPlanner.CandidatePlan)typeof(OrderPlanner).GetMethod("BuildArhatCandidate",BindingFlags.Static|BindingFlags.NonPublic)!
        .Invoke(null,new object[]{o.Pallet,o.ArhatCartonGap,lines,lines.ToDictionary(l=>l.Sku,l=>l.Quantity),new HashSet<string>(),
            new HashSet<string>(),int.MaxValue,new OrderPlanner.PlanningClock(TimeSpan.FromSeconds(15)),int.MaxValue,mixed})!;
    internal static void Run()
    {
        var o=new PlannerOptions(){Gripper=new(){Length=150,Width=120,Height=60}};
        var lines=new List<OrderLine>{Line("A",2,6),Line("B",2,8),Line("C",1,20)};
        lines[2].Height=200;
        var source=JsonOrderAdapter.Write(lines);
        var old=Build(lines,o,false);var mixed=Build(lines,o,true);
        Check(old.Stacks.Count==2 && mixed.Stacks.Count==1,"A2+B2同尺寸不同UPT能承托，不改旧候选");
        var bottom=mixed.Stacks[0].Layers[0];
        Check(bottom.Boxes.Count(b=>b.SupportColumn)==4 && bottom.Boxes.Select(b=>b.Sku).Distinct().Count()==2,"保留四箱真实SKU");
        Check(OrderPlanner.BoundaryStructureValid(mixed.Stacks,lines,o.Pallet,()=>false),"混SKU四柱统一认证");
        var order=lines.Select(l=>l.Sku).ToList();
        Check(ApproachPlanner.Plan(mixed.Stacks,order,o,()=>false).Status==ApproachStatus.Passed,"混柱完整进入路径");
        Check(ApproachPlanner.Plan(mixed.Stacks,order,o,()=>false,replayOnly:true).Status==ApproachStatus.Passed,"真实ID独立重放");
        Check(source==JsonOrderAdapter.Write(lines),"规划不能合并/污染原始SKU主数据");
        lines[1].CanSupportIntermediatePallet=false;
        Check(!OrderPlanner.BoundaryStructureValid(mixed.Stacks,lines,o.Pallet,()=>false),"不能把不可承托SKU计入四柱");
        Check(Build(lines,o,true).Stacks.Count==2,"不可承托箱不能生成混柱");
        lines[1].CanSupportIntermediatePallet=true;lines[1].Height=101;
        Check(Build(lines,o,true).Stacks.Count==2,"不同高度不可凑柱");
        lines[1].Height=100;lines[1].Width=449;
        Check(Build(lines,o,true).Stacks.Count==2,"仅同高但不同底面尺寸不放宽");
        lines[1].Width=450;
        var tokens=lines.Take(2).SelectMany(l=>Enumerable.Range(0,l.Quantity).Select(i=>new BoxToken(l,i))).ToList();
        Check(SupportPillars.TryPack(o.Pallet,5,tokens,true,()=>true)==null,"取消不生成部分四柱");
        var turned=lines.Take(2).Select(l=>Line(l.Sku,2)).ToList();
        foreach(var l in turned){l.Length=350;l.Width=550;}
        var rotated=SupportPillars.TryPack(o.Pallet,20,turned.SelectMany(l=>Enumerable.Range(0,2).Select(i=>new BoxToken(l,i))).ToList(),true,()=>false);
        Check(rotated!=null && rotated.Placed.Select(p=>p.Orientation).Distinct().Count()==2,"混SKU保留相邻角交错90度");
        // A remaining above a plate that needs B below creates a real A/B dependency cycle.
        var dead=mixed.Stacks.Select(TopLayerMerger.CloneStack).ToList();dead[0].Layers[2].Boxes[0].Sku="A";
        Check(ApproachPlanner.Plan(dead,order,o,()=>false).Status!=ApproachStatus.Passed,"A→B→A跨托盘死锁必须拒绝");
        var request=new OrderPlanRequest{OrderId="CROSS-SKU",Lines=new(){new(){Sku="A",Quantity=6,Length=535,Width=356,Height=109,UnitsPerTier=6},
            new(){Sku="B",Quantity=6,Length=535,Width=356,Height=109,UnitsPerTier=6}}};
        var result=new OrderPlanner(o).Plan(request);
        Check(result.Success&&result.IsExecutable&&result.Summary.ConservationOk&&result.Allocations.All(a=>a.HalfPalletQuantity==0&&a.ArhatQuantity==6),
            "先按真实SKU分配工位，不把A6+B6作为虚拟两层半托");
    }
}
