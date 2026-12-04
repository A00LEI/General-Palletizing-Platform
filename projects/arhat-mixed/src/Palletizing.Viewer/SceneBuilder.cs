using System.Windows.Media;
using System.Windows.Media.Media3D;
using Palletizing.Core;

namespace Palletizing.Viewer;

internal static class SceneBuilder
{
    private static readonly Color[] Palette =
    {
        Color.FromRgb(64, 137, 230), Color.FromRgb(52, 199, 89), Color.FromRgb(175, 82, 222),
        Color.FromRgb(255, 45, 85), Color.FromRgb(255, 159, 10), Color.FromRgb(0, 166, 166),
        Color.FromRgb(88, 86, 214), Color.FromRgb(142, 90, 60), Color.FromRgb(50, 173, 230),
        Color.FromRgb(162, 132, 94), Color.FromRgb(99, 99, 102), Color.FromRgb(48, 176, 199)
    };

    public static IReadOnlyList<BoxPlacement> OrderedBoxes(IEnumerable<LayerPlan> layers) => layers
        .Where(l => l.Kind == LayerKind.Cartons)
        .SelectMany(l => l.Boxes)
        .OrderBy(b => b.Sequence == 0 ? int.MaxValue : b.Sequence)
        .ToList();

    public static IReadOnlyList<VisualizationStep> CreateSteps(IEnumerable<LayerPlan> source)
    {
        var layers = source.ToList();
        var ordered = OrderedBoxes(layers);
        var positions = ordered.Select((box, index) => (box, index: index + 1)).ToDictionary(x => x.box, x => x.index);
        var plateEvents = new List<(int AfterBoxes, int LayerIndex, int PalletOrdinal)>();
        var plates = layers.Where(l => l.Kind == LayerKind.IntermediatePallet).OrderBy(l => l.LayerIndex).ToList();
        for (var i = 0; i < plates.Count; i++)
        {
            var support = layers.Where(l => l.Kind == LayerKind.Cartons && l.LayerIndex < plates[i].LayerIndex)
                .OrderByDescending(l => l.LayerIndex).FirstOrDefault();
            if (support == null || support.Boxes.Count == 0) continue;
            plateEvents.Add((support.Boxes.Max(b => positions[b]), plates[i].LayerIndex, i + 2));
        }

        var steps = new List<VisualizationStep>(ordered.Count + plateEvents.Count);
        var visiblePlates = new HashSet<int>();
        for (var i = 0; i < ordered.Count; i++)
        {
            steps.Add(new VisualizationStep(i + 1, ordered[i], null, 0, new HashSet<int>(visiblePlates)));
            foreach (var plate in plateEvents.Where(p => p.AfterBoxes == i + 1))
            {
                visiblePlates.Add(plate.LayerIndex);
                steps.Add(new VisualizationStep(i + 1, null, plate.LayerIndex, plate.PalletOrdinal, new HashSet<int>(visiblePlates)));
            }
        }
        return steps;
    }

    public static void RunSelfTest()
    {
        BoxPlacement Box(int sequence, string sku, int layer, bool support = false) => new()
        {
            Sequence = sequence, Sku = sku, LayerIndex = layer, X = 250 + sequence * 180, Y = 350,
            Z = layer * 100 + 100, Length = 160, Width = 120, Height = 100, SupportColumn = support
        };
        var first = Box(1, "A", 0);
        var second = Box(2, "B", 2, true);
        var third = Box(3, "B", 4);
        var layers = new List<LayerPlan>
        {
            new() { LayerIndex = 0, Kind = LayerKind.Cartons, Boxes = new List<BoxPlacement> { first } },
            new() { LayerIndex = 1, Kind = LayerKind.IntermediatePallet, BaseZ = 100, Height = 145 },
            new() { LayerIndex = 2, Kind = LayerKind.Cartons, Boxes = new List<BoxPlacement> { second } },
            new() { LayerIndex = 3, Kind = LayerKind.IntermediatePallet, BaseZ = 345, Height = 145 },
            new() { LayerIndex = 4, Kind = LayerKind.Cartons, Boxes = new List<BoxPlacement> { third } }
        };
        var steps = CreateSteps(layers);
        if (steps.Count != 5 || steps[2].CurrentBox != second || steps[2].VisiblePalletLayerIndices.Contains(3) ||
            !steps[3].IsPalletPlacement || steps[3].CompletedBoxes != 2 || steps[3].PalletOrdinal != 3 ||
            steps[4].CurrentBox != third) throw new InvalidOperationException("可视化事件顺序检查失败");
        if (!steps[2].ProgressLabel(3).Contains("型号 B", StringComparison.Ordinal) ||
            steps[3].DetailLabel(0) != "2~3箱间，码放第3层托盘")
            throw new InvalidOperationException("箱号、型号或托盘步骤文案检查失败");
        if (Pallet(new PalletSpecification(), 0, 145) is not Model3DGroup palletModel || palletModel.Children.Count != 10)
            throw new InvalidOperationException("托盘绘制检查失败");

        var scene = Build(new PalletSpecification(), layers, steps[4], null);
        var normalA = (Model3DGroup)scene.Children[4];
        var supportB = (Model3DGroup)scene.Children[5];
        var normalB = (Model3DGroup)scene.Children[6];
        var axes = (Model3DGroup)scene.Children[scene.Children.Count - 1];
        if (normalA.Children.Count != 7 || supportB.Children.Count <= normalB.Children.Count ||
            PanelColor(normalA) == PanelColor(normalB) || PanelColor(supportB) != PanelColor(normalB))
            throw new InvalidOperationException("型号配色或支撑柱外观检查失败");
        var origin = ScenePoint(0, 0, 0);
        var x = ScenePoint(1, 0, 0) - origin;
        var y = ScenePoint(0, 1, 0) - origin;
        var z = ScenePoint(0, 0, 1) - origin;
        if (axes.Children.Count != 7 || Vector3D.DotProduct(Vector3D.CrossProduct(x, y), z) <= 0 ||
            axes.Bounds.SizeX < 350 || axes.Bounds.SizeY < 350 || axes.Bounds.SizeZ < 350)
            throw new InvalidOperationException("明显右手用户坐标系检查失败");
        third.ApproachPoint = new ApproachPoint { X = third.X + 160, Y = third.Y + 120, Z = third.Z + 100 };
        var withPath = Build(new PalletSpecification(), layers, steps[4], null);
        if (withPath.Children.Count != scene.Children.Count + 2 || !steps[4].DetailLabel(3).Contains("蓝线过渡"))
            throw new InvalidOperationException("过渡点纸箱虚影/进入线段显示检查失败");
        var ghost = (Model3DGroup)withPath.Children[withPath.Children.Count - 3];
        var ghostMaterial = (MaterialGroup)((GeometryModel3D)ghost.Children[0]).Material;
        if (((SolidColorBrush)((DiffuseMaterial)ghostMaterial.Children[0]).Brush).Opacity >= 0.5)
            throw new InvalidOperationException("过渡点纸箱必须使用半透明虚影");
        var segment = withPath.Children[withPath.Children.Count - 2];
        if (segment.Bounds.SizeX < 160 || segment.Bounds.SizeY < 100 || segment.Bounds.SizeZ < 120)
            throw new InvalidOperationException("过渡点坐标映射检查失败");
        var tool = new GripperSpecification { Length = 301, Width = 251, ContactHeight = 30 };
        var withTool = Build(new PalletSpecification(), layers, steps[4], null, gripper: tool);
        var e = GripperGeometry.At(third, tool);
        var bounds = withTool.Children[withTool.Children.Count - 4].Bounds;
        if (withTool.Children.Count != withPath.Children.Count + 3 || Math.Abs(bounds.X - e.X) > 1e-8 ||
            Math.Abs(bounds.Y - e.Z) > 1e-8 || Math.Abs(bounds.SizeY - e.Height) > 1e-8 ||
            Math.Abs(bounds.Z + e.Y + e.Width) > 1e-8)
            throw new InvalidOperationException("显示工具包围盒必须与核心几何一致");
    }

    public static Model3DGroup Build(PalletSpecification pallet, IEnumerable<LayerPlan> source, VisualizationStep state, int? layerFilter,
        ISet<string>? conflicts = null, GripperSpecification? gripper = null)
    {
        var layers = source.ToList();
        var ordered = OrderedBoxes(layers);
        var completed = Math.Clamp(state.CompletedBoxes, 0, ordered.Count);
        var colors = ordered.Select(b => b.Sku).Distinct(StringComparer.Ordinal)
            .Select((sku, index) => (sku, color: PaletteColor(index))).ToDictionary(x => x.sku, x => x.color, StringComparer.Ordinal);
        var root = new Model3DGroup();
        root.Children.Add(new AmbientLight(Color.FromRgb(72, 78, 88)));
        root.Children.Add(new DirectionalLight(Color.FromRgb(255, 250, 240), new Vector3D(-1, -2.4, -1.2)));
        root.Children.Add(new DirectionalLight(Color.FromRgb(145, 180, 225), new Vector3D(1.2, -0.7, 1)));
        root.Children.Add(Pallet(pallet, 0, 146.7));

        foreach (var box in ordered.Take(completed).Where(b => layerFilter == null || b.LayerIndex == layerFilter))
            root.Children.Add(Carton(box, ReferenceEquals(box, state.CurrentBox),
                conflicts?.Contains(box.PlacementId) == true ? Colors.Red : colors[box.Sku]));

        foreach (var plate in layers.Where(l => l.Kind == LayerKind.IntermediatePallet && (layerFilter == null || l.LayerIndex == layerFilter)))
        {
            if (state.VisiblePalletLayerIndices.Contains(plate.LayerIndex))
                root.Children.Add(Pallet(pallet, plate.BaseZ + plate.Height, plate.Height));
        }
        if (state.CurrentBox is { ApproachPoint: not null } target)
        {
            root.Children.Add(ApproachGhost(target, colors[target.Sku]));
            root.Children.Add(ApproachSegment(target));
            if (gripper?.Anchor == GripperAnchor.Center)
            {
                foreach (var point in new ApproachPoint?[] { null, target.ApproachPoint })
                {
                    var e = GripperGeometry.At(target, gripper, point);
                    root.Children.Add(Box(e.X + e.Length / 2, e.Y + e.Width / 2, e.Z + e.Height / 2,
                        e.Length, e.Width, e.Height, Colors.MediumSeaGreen, point == null ? .3 : .15, 24));
                }
                root.Children.Add(Box(target.X, target.Y, target.Z + 4, 10, 10, 8, Colors.LimeGreen, 1, 24));
            }
        }
        root.Children.Add(CoordinateSystem(pallet));
        return root;
    }

    private static Model3DGroup ApproachGhost(BoxPlacement target, Color color)
    {
        var p = target.ApproachPoint!;
        var ghost = new BoxPlacement
        {
            X = (int)Math.Round(p.X), Y = (int)Math.Round(p.Y), Z = (int)Math.Round(p.Z),
            Length = target.Length, Width = target.Width, Height = target.Height,
            Orientation = target.Orientation, Sku = target.Sku
        };
        return Carton(ghost, false, Adjust(color, 1.2), 0.24);
    }

    private static Model3DGroup ApproachSegment(BoxPlacement target)
    {
        var p = target.ApproachPoint!;
        var start = ScenePoint(p.X, p.Y, p.Z);
        var end = ScenePoint(target.X, target.Y, target.Z);
        var direction = end - start;
        var side = Vector3D.CrossProduct(direction, new Vector3D(0, 1, 0));
        if (side.Length < 1e-8) side = new Vector3D(1, 0, 0);
        side.Normalize(); side *= 3;
        var mesh = new MeshGeometry3D { Positions = new() { start - side, start + side, end + side, end - side },
            TriangleIndices = new() { 0, 1, 2, 0, 2, 3 } };
        var material = Material(Colors.DeepSkyBlue, 1, 24);
        return new Model3DGroup { Children = new Model3DCollection {
            new GeometryModel3D(mesh, material) { BackMaterial = material },
            Box(p.X, p.Y, p.Z, 16, 16, 16, Colors.DeepSkyBlue, 1, 24) } };
    }

    private static Model3DGroup CoordinateSystem(PalletSpecification pallet)
    {
        var group = new Model3DGroup();
        var length = Math.Min(400, Math.Min(pallet.Length, pallet.Width) * 0.4);
        var thickness = Math.Max(8, length / 40);
        var red = Color.FromRgb(255, 59, 48);
        var green = Color.FromRgb(52, 199, 89);
        var blue = Color.FromRgb(0, 122, 255);
        group.Children.Add(Box(0, 0, thickness, thickness * 2, thickness * 2, thickness * 2, Colors.White, 1, 48));
        group.Children.Add(Box(length / 2, 0, thickness, length, thickness, thickness, red, 1, 48));
        group.Children.Add(Box(0, length / 2, thickness, thickness, length, thickness, green, 1, 48));
        group.Children.Add(Box(0, 0, length / 2, thickness, thickness, length, blue, 1, 48));
        group.Children.Add(Box(length, 0, thickness, thickness * 3, thickness * 3, thickness * 3, red, 1, 48));
        group.Children.Add(Box(0, length, thickness, thickness * 3, thickness * 3, thickness * 3, green, 1, 48));
        group.Children.Add(Box(0, 0, length, thickness * 3, thickness * 3, thickness * 3, blue, 1, 48));
        return group;
    }

    private static Model3DGroup Carton(BoxPlacement box, bool active, Color color, double opacity = 1)
    {
        var group = new Model3DGroup();
        var l = Math.Max(8, box.Length - 6);
        var w = Math.Max(8, box.Width - 6);
        var h = Math.Max(8, box.Height - 6);
        var pad = Math.Min(7, Math.Min(l, Math.Min(w, h)) / 5);
        var panel = Math.Max(1.2, Math.Min(2.2, Math.Min(l, Math.Min(w, h)) / 12));
        var edge = active ? Color.FromRgb(255, 214, 10) : Adjust(color, 0.42);
        var top = Adjust(color, active ? 1.28 : 1.16);
        var side = Adjust(color, 0.82);
        var centerZ = box.Z - box.Height / 2.0;

        group.Children.Add(Box(box.X, box.Y, centerZ, l, w, h, edge, opacity, 24));
        group.Children.Add(Box(box.X, box.Y, centerZ + h / 2, l - pad * 2, w - pad * 2, panel, top, opacity, 40));
        group.Children.Add(Box(box.X, box.Y - w / 2, centerZ, l - pad * 2, panel, h - pad * 2, side, opacity, 22));
        group.Children.Add(Box(box.X, box.Y + w / 2, centerZ, l - pad * 2, panel, h - pad * 2, color, opacity, 22));
        group.Children.Add(Box(box.X - l / 2, box.Y, centerZ, panel, w - pad * 2, h - pad * 2, side, opacity, 22));
        group.Children.Add(Box(box.X + l / 2, box.Y, centerZ, panel, w - pad * 2, h - pad * 2, color, opacity, 22));

        var bandL = box.Orientation == 1 ? l * 0.58 : Math.Min(20, l * 0.18);
        var bandW = box.Orientation == 1 ? Math.Min(20, w * 0.18) : w * 0.58;
        group.Children.Add(Box(box.X, box.Y, centerZ + h / 2 + panel,
            Math.Max(4, bandL), Math.Max(4, bandW), panel, active ? Colors.White : Adjust(color, 0.55), 0.96 * opacity, 48));
        if (box.SupportColumn)
        {
            var marker = Adjust(color, 0.55);
            group.Children.Add(Box(box.X, box.Y, centerZ + h / 2 + panel * 1.8,
                Math.Max(4, Math.Min(20, l * 0.18)), Math.Max(4, w * 0.58), panel, marker, 0.96 * opacity, 48));
            var cap = Math.Max(5, Math.Min(14, Math.Min(l, w) * 0.12));
            foreach (var dx in new[] { -l * 0.37, l * 0.37 })
            foreach (var dy in new[] { -w * 0.37, w * 0.37 })
                group.Children.Add(Box(box.X + dx, box.Y + dy, centerZ + h / 2 + panel * 2.2,
                    cap, cap, panel * 3, marker, opacity, 36));
        }
        return group;
    }

    private static Model3D Pallet(PalletSpecification pallet, double topZ, double height)
    {
        var group = new Model3DGroup();
        var slatWidth = pallet.Width / 9.0;
        var wood = Color.FromRgb(171, 119, 69);
        for (var i = 0; i < 7; i++)
            group.Children.Add(Box(pallet.Length / 2.0, pallet.Width * (i + 1) / 8.0, topZ - 11,
                pallet.Length, slatWidth, 22, i % 2 == 0 ? Adjust(wood, 1.08) : wood, 1, 36));
        for (var i = 0; i < 3; i++)
            group.Children.Add(Box(pallet.Length / 2.0, pallet.Width * (i + 1) / 4.0, topZ - height / 2,
                pallet.Length * 0.88, pallet.Width / 8.0, Math.Max(24, height - 30), Adjust(wood, 0.72), 1, 20));
        return group;
    }

    private static GeometryModel3D Box(double x, double y, double z, double l, double w, double h,
        Color color, double opacity, double specular)
    {
        var x1 = x - l / 2; var x2 = x + l / 2;
        var y1 = y - w / 2; var y2 = y + w / 2;
        var z1 = z - h / 2; var z2 = z + h / 2;
        var mesh = new MeshGeometry3D
        {
            Positions = new Point3DCollection
            {
                ScenePoint(x1,y1,z1), ScenePoint(x2,y1,z1), ScenePoint(x2,y1,z2), ScenePoint(x1,y1,z2),
                ScenePoint(x1,y2,z1), ScenePoint(x2,y2,z1), ScenePoint(x2,y2,z2), ScenePoint(x1,y2,z2)
            },
            TriangleIndices = new Int32Collection
            {
                0,2,1, 0,3,2, 4,5,6, 4,6,7,
                0,1,5, 0,5,4, 3,7,6, 3,6,2,
                0,4,7, 0,7,3, 1,2,6, 1,6,5
            }
        };
        var material = Material(color, opacity, specular);
        return new GeometryModel3D(mesh, material) { BackMaterial = material };
    }

    private static Point3D ScenePoint(double x, double y, double z) => new(x, z, -y);

    private static Material Material(Color color, double opacity, double specular)
    {
        var brush = new SolidColorBrush(color) { Opacity = opacity };
        brush.Freeze();
        var group = new MaterialGroup();
        group.Children.Add(new DiffuseMaterial(brush));
        group.Children.Add(new SpecularMaterial(new SolidColorBrush(Color.FromArgb(150, 255, 255, 255)), specular));
        group.Freeze();
        return group;
    }

    private static Color PanelColor(Model3DGroup carton)
    {
        var model = (GeometryModel3D)carton.Children[3];
        var materials = (MaterialGroup)model.Material;
        return ((SolidColorBrush)((DiffuseMaterial)materials.Children[0]).Brush).Color;
    }

    private static Color PaletteColor(int index) => index < Palette.Length
        ? Palette[index]
        : Hsv(index * 137.508 % 360, 0.52, 0.88);

    private static Color Adjust(Color color, double factor) => Color.FromRgb(
        (byte)Math.Clamp(color.R * factor, 0, 255),
        (byte)Math.Clamp(color.G * factor, 0, 255),
        (byte)Math.Clamp(color.B * factor, 0, 255));

    private static Color Hsv(double hue, double saturation, double value)
    {
        var c = value * saturation;
        var x = c * (1 - Math.Abs(hue / 60 % 2 - 1));
        var m = value - c;
        (double r, double g, double b) = hue switch
        {
            < 60 => (c, x, 0d), < 120 => (x, c, 0d), < 180 => (0d, c, x),
            < 240 => (0d, x, c), < 300 => (x, 0d, c), _ => (c, 0d, x)
        };
        return Color.FromRgb((byte)((r + m) * 255), (byte)((g + m) * 255), (byte)((b + m) * 255));
    }

}

internal sealed record VisualizationStep(
    int CompletedBoxes,
    BoxPlacement? CurrentBox,
    int? PlacedPalletLayerIndex,
    int PalletOrdinal,
    IReadOnlySet<int> VisiblePalletLayerIndices)
{
    public static VisualizationStep Empty { get; } = new(0, null, null, 0, new HashSet<int>());
    public bool IsPalletPlacement => PlacedPalletLayerIndex.HasValue;

    public string ProgressLabel(int totalBoxes) => IsPalletPlacement
        ? $"{CompletedBoxes}~{CompletedBoxes + 1}箱间 · 第{PalletOrdinal}层托盘"
        : CurrentBox == null ? $"0 / {totalBoxes}" : $"第 {CompletedBoxes}/{totalBoxes} 箱 · 型号 {CurrentBox.Sku}";

    public string DetailLabel(int cartonOrdinal) => IsPalletPlacement
        ? $"{CompletedBoxes}~{CompletedBoxes + 1}箱间，码放第{PalletOrdinal}层托盘"
        : CurrentBox == null ? "空托盘状态 · 尚未码放纸箱" :
            $"第 {CompletedBoxes} 箱完成 · 型号 {CurrentBox.Sku} · 纸箱层 {cartonOrdinal} · " +
            $"StackLevel {CurrentBox.StackLevel} · 支撑纸箱 " +
            $"{(CurrentBox.SupportedByPlacementIds.Count == 0 ? "无" : string.Join(",", CurrentBox.SupportedByPlacementIds))} · " +
            $"({CurrentBox.X}, {CurrentBox.Y}, {CurrentBox.Z}) mm" +
            (CurrentBox.ApproachPoint is { } p ? $" · 蓝线过渡 ({p.X:0.##}, {p.Y:0.##}, {p.Z:0.##}) mm" : " · 无过渡点");
}
