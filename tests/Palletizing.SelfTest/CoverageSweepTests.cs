using System.Diagnostics;
using Palletizing.Core;

internal static class CoverageSweepTests
{
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    private static BoxPlacement Box(int x, int y, int width, int height) => new() {
        X = x + width / 2, Y = y + height / 2, Length = width, Width = height, Height = 100, Z = 100, StackLevel = 1 };
    internal static void Run()
    {
        var random = new Random(914); var aToB = new Dictionary<string, string>(); var bToA = new Dictionary<string, string>();
        for (var sample = 0; sample < 15000; sample++)
        {
            var target = new Rect2(random.Next(-200, 200), random.Next(-200, 200), random.Next(0, 700), random.Next(0, 700));
            var boxes = Enumerable.Range(0, sample % 45).Select(i => Box(random.Next(-300, 600), random.Next(-300, 600), random.Next(1, 450), random.Next(1, 450))).ToList();
            if (sample % 3 == 0 && boxes.Count > 0) boxes.Add(boxes[0]); // Equal and same-reference overlapping support.
            Check(BitConverter.DoubleToInt64Bits(TopLayerMerger.CoverageRatioReference(target, boxes)) ==
                BitConverter.DoubleToInt64Bits(TopLayerMerger.CoverageRatio(target, boxes)), "矩形并集必须与原实现逐比特一致");
            foreach (var b in boxes) b.PalletId = "S" + random.Next(3);
            foreach (var whole in new[] { true, false })
            {
                var groups = boxes.Select(b => b.PalletId).Distinct().Select((id, i) => (id, i)).ToDictionary(x => x.id, x => x.i);
                var oldKey = (whole ? "W" : "S") + string.Join(";", boxes.Select(b =>
                    (whole ? groups[b.PalletId] + ":" : "") + $"{b.X},{b.Y},{b.Z},{b.Length},{b.Width},{b.Height},{b.StackLevel}"));
                var newKey = (whole ? "W" : "S") + LayoutQualityMemo.GeometryKey(boxes, whole);
                Check(!aToB.TryGetValue(oldKey, out var expected) || expected == newKey, "原键相同则新键必须相同");
                Check(!bToA.TryGetValue(newKey, out expected) || expected == oldKey, "新键相同不得合并不同原键");
                aToB[oldKey] = newKey; bToA[newKey] = oldKey;
            }
        }
        var rectangles = new[] { Box(0,0,3,3), Box(1,1,3,3), Box(3,0,1,4), Box(-1,2,3,2), Box(0,0,4,4), Box(0,0,3,3) };
        for (var mask = 0; mask < 64; mask++)
        {
            var selected = rectangles.Where((_, i) => (mask & (1 << i)) != 0).ToList(); var cells = 0;
            for (var x = 0; x < 4; x++) for (var y = 0; y < 4; y++)
                if (selected.Any(b => { var r = TopLayerMerger.Footprint(b); return r.X <= x && r.Right > x && r.Y <= y && r.Top > y; })) cells++;
            Check(TopLayerMerger.CoverageRatio(new(0,0,4,4), selected) == cells / 16d, "并集面积必须等于独立单位网格穷举");
        }
    }
    internal static void Measure()
    {
        var random = new Random(941);
        var layouts = Enumerable.Range(0, 1500).Select(i => Enumerable.Range(0, 12 + i % 50)
            .Select(_ => Box(random.Next(1100), random.Next(1100), random.Next(50,350), random.Next(50,350))).ToList()).ToList();
        var target = new Rect2(0,0,1200,1200);
        foreach (var boxes in layouts.Take(100)) { TopLayerMerger.CoverageRatioReference(target, boxes); TopLayerMerger.CoverageRatio(target, boxes); }
        for (var round = 0; round < 3; round++) foreach (var fast in new[] { false, true })
        {
            GC.Collect(); GC.WaitForPendingFinalizers(); GC.Collect(); var allocated = GC.GetAllocatedBytesForCurrentThread(); var watch = Stopwatch.StartNew(); var sum = 0d;
            foreach (var boxes in layouts) sum += fast ? TopLayerMerger.CoverageRatio(target, boxes) : TopLayerMerger.CoverageRatioReference(target, boxes);
            watch.Stop(); Console.WriteLine(System.Text.Json.JsonSerializer.Serialize(new { round, fast, milliseconds=watch.Elapsed.TotalMilliseconds, allocated=GC.GetAllocatedBytesForCurrentThread()-allocated, sum }));
        }
    }
}
