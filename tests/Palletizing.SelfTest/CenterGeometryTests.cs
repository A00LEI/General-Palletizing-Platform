using Palletizing.Core;
using Palletizing.Testing;

internal static class CenterGeometryTests
{
    private static void Check(bool value, string message) { if (!value) throw new Exception(message); }
    // Frozen pre-refactor numeric formula; do not replace it with the shared helper.
    private static bool Original(BoxPlacement b, ApproachPoint p, ApproachPlanner.Solid obstacle, PlannerOptions o)
    {
        var dx = p.X-b.X; var dy=p.Y-b.Y; var dz=p.Z-b.Z;
        if(double.IsNaN(dx+dy+dz)||double.IsInfinity(dx+dy+dz)||dz<=0)return false;
        var carton=ApproachPlanner.Solid.Box(b);
        var gx=Math.Max(0,Math.Max(obstacle.X-carton.X-carton.L,carton.X-obstacle.X-obstacle.L));
        var gy=Math.Max(0,Math.Max(obstacle.Y-carton.Y-carton.W,carton.Y-obstacle.Y-obstacle.W));
        if(obstacle.Z+obstacle.H>carton.Z+1e-8&&obstacle.Z<carton.Z+carton.H&&gx<o.ApproachSqueezeClearance-1e-8&&gy<o.ApproachSqueezeClearance-1e-8)
        {
            var open=obstacle.X+obstacle.L<=carton.X+1e-8&&dx>1e-8||obstacle.X>=carton.X+carton.L-1e-8&&dx< -1e-8||
                obstacle.Y+obstacle.W<=carton.Y+1e-8&&dy>1e-8||obstacle.Y>=carton.Y+carton.W-1e-8&&dy< -1e-8;
            if(!open)return false;
        }
        if(ApproachPlanner.SweptIntersects(carton,obstacle,dx,dy,dz))return false;
        var g=o.Gripper!;var rotate=g.RotateWithCarton&&b.Orientation==2;
        var l=(rotate?g.Width:g.Length)+2.0*g.ClearanceXY;var w=(rotate?g.Length:g.Width)+2.0*g.ClearanceXY;
        return !ApproachPlanner.SweptIntersects(new(b.X-l/2,b.Y-w/2,b.Z+g.ContactHeight-g.ClearanceZ,l,w,g.Height+2.0*g.ClearanceZ),obstacle,dx,dy,dz);
    }
    internal static void Run()
    {
        var random = new Random(91554);
        for(var i=0;i<5000;i++)
        {
            var b=new BoxPlacement{X=300,Y=400,Z=100+random.Next(300),Length=random.Next(50,600),Width=random.Next(50,600),Height=100,Orientation=i%2+1};
            var o=new PlannerOptions(true){Gripper=new(){Length=random.Next(50,601),Width=random.Next(50,601),Height=150,
                ContactHeight=i%7,ClearanceXY=i%11,ClearanceZ=i%3,RotateWithCarton=i%3!=0},ApproachSqueezeClearance=i%2==0?30:0};
            var p=new ApproachPoint{X=b.X+random.Next(-300,301)+.25,Y=b.Y+random.Next(-300,301)+.75,Z=b.Z+random.Next(0,200)};
            var obstacle=new ApproachPlanner.Solid(random.Next(700),random.Next(800),random.Next(300),random.Next(50,500),random.Next(50,500),random.Next(50,400));
            Check(Original(b,p,obstacle,o)==ApproachPlanner.PathClear(b,p,obstacle,o),"中心重构不得改变原生产扫掠判定");
            var e=GripperGeometry.At(b,o.Gripper);var ep=GripperGeometry.At(b,o.Gripper,p);
            Check(e.X+e.Length/2==b.X&&e.Y+e.Width/2==b.Y,"奇偶尺寸及旋转必须居中");
            Check(Math.Abs(ep.X-e.X-(p.X-b.X))<1e-10&&Math.Abs(ep.Z-e.Z-(p.Z-b.Z))<1e-10,"过渡工具平移一致");
        }
        var box=new BoxPlacement{X=50,Y=50,Z=100,Length=100,Width=100,Height=100,Orientation=1};
        var up=new ApproachPoint{X=50,Y=50,Z=200};var options=new PlannerOptions(true);
        Check(ApproachPlanner.PathFailure(box,up,new(-100,0,0,100,100,100),options)==PathConflictReason.SqueezeDirection,"无实体交但挤压方向不合格");
        options.ApproachSqueezeClearance=0;
        Check(ApproachPlanner.PathFailure(box,up,new(130,0,0,100,100,160),options)==PathConflictReason.GripperSweep,"仅夹具超边碰撞");
        Check(ApproachPlanner.PathFailure(box,new(){X=250,Y=50,Z=200},new(150,0,0,100,100,300),options)==PathConflictReason.CartonSweep,"中途箱体碰撞");
        Check(ApproachPlanner.PathFailure(box,up,new(0,0,-100,100,100,100),options,false)==PathConflictReason.None,"允许终点接触");
        var request=new OrderPlanRequest{OrderId="CENTER",Lines=new(){new(){Sku="A",Quantity=1,Length=100,Width=100,Height=100,UnitsPerTier=99}}};
        var planner=new OrderPlanner(options);options.Gripper!.Length=9999;
        var result=planner.Plan(request);Check(result.IsExecutable&&result.PlanningContext!.Gripper!.Length==300,"配置深拷贝和实际摘要");
        result.PlanningContext!.Gripper!.Length=8888;
        Check(planner.Plan(request).PlanningContext!.Gripper!.Length==300,"结果修改不能污染规划器");
        var json=JsonOrderAdapter.Write(result);
        using(var document=System.Text.Json.JsonDocument.Parse(json))
            Check(document.RootElement.GetProperty("planningContext").GetProperty("gripper").GetProperty("anchor").GetString()=="Center","JSON新增字段/枚举");
        var invalid=new OrderPlanner(new(){Gripper=new(){Anchor=(GripperAnchor)99}}).Plan(request);
        Check(!invalid.IsExecutable&&invalid.Errors.Any(e=>e.Code=="UnsupportedGripperAnchor"),"未实现角点必须拒绝");
    }
}
