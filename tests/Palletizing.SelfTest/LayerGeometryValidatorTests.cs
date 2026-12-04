using Palletizing.Core;

internal static class LayerGeometryValidatorTests
{
    internal static void Run()
    {
        var random = new Random(917); var options = new PlannerOptions(true); var ranks = new[] { "A", "B" };
        for (var test = 0; test < 2500; test++)
        {
            var boxes = new List<BoxPlacement>();
            for (var i = 0; i < 20; i++)
            {
                var lower = new BoxPlacement { PlacementId = "L"+i, Sku="A", PalletId="S", X=60+i%5*210, Y=60+i/5*210,
                    Length=100, Width=100, Height=100, Z=100, Orientation=1 };
                boxes.Add(lower);
                if (i%2 == 0) boxes.Add(new BoxPlacement { PlacementId="U"+i, Sku="B", PalletId="S", X=lower.X, Y=lower.Y,
                    Length=100, Width=100, Height=100, Z=200, StackLevel=2, Orientation=1, SupportedByPlacementIds=new(){lower.PlacementId} });
            }
            var chosen = boxes[random.Next(boxes.Count)];
            switch (test%12)
            {
                case 0: chosen.X += random.Next(-500,500); break;
                case 1: chosen.Y += random.Next(-500,500); break;
                case 2: chosen.Z += random.Next(-100,2000); break;
                case 3: chosen.StackLevel = random.Next(-2,5); break;
                case 4: chosen.Sku="Unknown"; break;
                case 5: chosen.SupportedByPlacementIds.Add("Unknown"); break;
                case 6: chosen.Length += random.Next(1,500); break;
                case 7: boxes.Reverse(); break;
                case 8: boxes.Add(chosen); break;
            }
            var stacks = new[] { new ArhatStackPlan { StackId="S", Layers=new(){new(){Kind=LayerKind.Cartons, Boxes=boxes}} } };
            var before = System.Text.Json.JsonSerializer.Serialize(stacks);
            var old = ApproachPlanner.ValidateGeometryReference(stacks,ranks,options,()=>false,out var oldReason);
            var current = ApproachPlanner.ValidateGeometry(stacks,ranks,options,()=>false,out var reason);
            if (old != current || reason != oldReason) throw new Exception($"几何验证规则/错误顺序不同: {test} {oldReason}/{reason}");
            if (before != System.Text.Json.JsonSerializer.Serialize(stacks)) throw new Exception("几何验证修改了输入");
            if (ApproachPlanner.ValidateGeometry(stacks,ranks,options,()=>true,out _)) throw new Exception("不能忽略取消");
        }
    }
}
