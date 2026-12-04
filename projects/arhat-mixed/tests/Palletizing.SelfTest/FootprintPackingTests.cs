using Palletizing.Core;
using Palletizing.Testing;

internal static class FootprintPackingTests
{
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    internal static void Run()
    {
        var tokens = new List<BoxToken> { new(new() { Sku = "A", Length = 120, Width = 80, Height = 100 }, 17),
            new(new() { Sku = "B", Length = 100, Width = 60, Height = 200 }, 42) };
        var renamed = tokens.Select((t, i) => new BoxToken(new() { Sku = "000" + i, Length = t.Line.Length,
            Width = t.Line.Width, Height = 350 }, 900 + i)).ToList();
        using var service = new FootprintPackingService(() => false);
        string Key(IReadOnlyList<FootprintPackingService.Placement> r) => string.Join(";", r.Select(p =>
            $"{p.InputIndex}:{p.Rect.X},{p.Rect.Y},{p.Rect.Width},{p.Rect.Height},{p.Orientation}"));
        using var first = service.Steps(300, 300, 5, tokens, false).GetEnumerator();
        Check(first.MoveNext(), "第一个消费者应可暂停");
        var second = service.Steps(300, 300, 5, renamed, false).Where(r => r != null).Select(r => Key(r!)).ToList();
        var original = new List<string>(); if (first.Current != null) original.Add(Key(first.Current));
        while (first.MoveNext()) if (first.Current != null) original.Add(Key(first.Current));
        Check(original.SequenceEqual(second) && service.Created == 1 && service.Hits == 1,
            "共享续算必须保留两个消费者全部结果，返回输入序号而非调用者ID");
        Check(FootprintPackingService.Key(300, 300, 5, tokens) == FootprintPackingService.Key(300, 300, 5, renamed),
            "二维足迹键排除SKU、ID与箱高");
        Check(FootprintPackingService.Key(300, 300, 5, tokens) != FootprintPackingService.Key(300, 300, 5, tokens.AsEnumerable().Reverse().ToList()),
            "禁止重新排列足迹来猜测等价");
        var swapped = tokens.Select(t => new BoxToken(new() { Length = t.Line.Width, Width = t.Line.Length }, t.TokenIndex)).ToList();
        Check(FootprintPackingService.Key(300, 300, 5, tokens) != FootprintPackingService.Key(300, 300, 5, swapped), "禁止交换长宽猜测等价");
        Check(FootprintPackingService.Key(300, 300, 5, tokens) != FootprintPackingService.Key(300, 300, 6, tokens), "间隙属于几何身份");
        var stop = false; using var cancelled = new FootprintPackingService(() => stop);
        using (var cursor = cancelled.Steps(300, 300, 5, tokens, true).GetEnumerator())
        { Check(cursor.MoveNext(), "取消夹点"); stop = true; Check(!cursor.MoveNext(), "取消应退出"); }
        Check(cancelled.CacheBytes == 0, "取消不能作为已完成无解缓存");
        stop = false;
        Check(cancelled.Steps(300, 300, 5, renamed, true).Any(r => r != null) && cancelled.Created == 2,
            "取消后新请求重新计算而不是缓存无解");

        // Exact integration oracle: same ordered columns, mapped back to their own IDs,
        // Z and support dependencies. Vary dimension ordering, heights, base and levels.
        var random = new Random(54002);
        var options = new PlannerOptions(true) { SearchStrategy = PlannerSearchStrategy.Structured,
            Pallet = new() { Length = 600, Width = 600, MaxStackHeight = 1600 } };
        using var shared = new FootprintPackingService(() => false);
        for (var t = 0; t < 60; t++)
        {
            var ranks = new Dictionary<string, int> { ["A"] = 0, ["B"] = 1 };
            var source = Enumerable.Range(0, 8).Select(i => new BoxPlacement { PlacementId = $"T{t}-{i}",
                Sku = i < 4 ? "A" : "B", Sequence = i + 1, PalletId = "TOP", Length = i < 4 ? 120 : 80,
                Width = i < 4 ? 80 : 100, Height = i < 4 ? 100 + t : 60 + t, Orientation = 1 }).ToList();
            var baseZ = random.Next(4) * 100; var levels = random.Next(1, 5);
            var expected = TopLayerMerger.ColumnSteps(source, baseZ, options.Pallet, 5, ranks, levels, () => false, false)
                .Where(x => x != null).ToList();
            var actual = TopLayerMerger.ColumnSteps(source, baseZ, options.Pallet, 5, ranks, levels, () => false, false,
                footprints: shared).Where(x => x != null).ToList();
            Check(JsonOrderAdapter.Write(expected) == JsonOrderAdapter.Write(actual), "二维共享前后完整箱坐标、姿态、ID及支撑引用必须精确相等");
        }
        Check(shared.Hits > 0 && shared.AuditRepeated > 0, "不同箱高/ID实际命中相同二维足迹");
        FiniteVariants();
    }

    private static void FiniteVariants()
    {
        using var service = new FootprintPackingService(() => false);
        for (var sample = 0; sample < 35; sample++)
        {
            var random = new Random(540916 + sample);
            var tokens = Enumerable.Range(0, 8).Select(i => new BoxToken(new OrderLine {
                Sku = "S" + i, Length = random.Next(40, 140), Width = random.Next(40, 140) }, i)).ToList();
            var original = service.Steps(400, 320, 5, tokens, false).Where(x => x != null).ToList();
            var variants = service.Steps(400, 320, 5, tokens, false, true).Where(x => x != null).ToList();
            string Key(IReadOnlyList<FootprintPackingService.Placement> x) => string.Join(";", x.Select(p =>
                $"{p.InputIndex},{p.Rect.X},{p.Rect.Y},{p.Rect.Width},{p.Rect.Height},{p.Orientation}"));
            var types = tokens.Select(t => (t.Line.Length, t.Line.Width)).Distinct().Count();
            Check(variants.Count <= 25 + 12 * (types + 1), "有限族受线性公式约束，不得扩展递归或姿态全排列");
            if (original.Count > 0) Check(Key(original[0]!) == Key(variants[0]!), "保留原快路径作为首候选");
            Check(variants.Select(x => Key(x!)).SequenceEqual(service.Steps(400, 320, 5, tokens, false, true)
                .Where(x => x != null).Select(x => Key(x!))), "完成缓存保留全部变体并确定性复用");
            foreach (var layout in variants)
            {
                Check(layout!.Select(p => p.InputIndex).OrderBy(x => x).SequenceEqual(Enumerable.Range(0, 8)), "变体输入序号完整唯一");
                foreach (var p in layout!)
                {
                    var t = tokens[p.InputIndex];
                    Check(p.Rect.Width == (p.Orientation == 0 ? t.Line.Length : t.Line.Width) &&
                        p.Rect.Height == (p.Orientation == 0 ? t.Line.Width : t.Line.Length), "轴转换后朝向仍相对原始尺寸");
                    Check(p.Rect.X >= 0 && p.Rect.Y >= 0 && p.Rect.Right <= 400 && p.Rect.Top <= 320, "不越托盘边界");
                    foreach (var q in layout.Where(q => q.InputIndex != p.InputIndex))
                        Check(p.Rect.Right + 5 <= q.Rect.X || q.Rect.Right + 5 <= p.Rect.X ||
                            p.Rect.Top + 5 <= q.Rect.Y || q.Rect.Top + 5 <= p.Rect.Y, "旋转/换序不能绕过实际间隙");
                }
            }
        }
        var stop = false; using var cancelled = new FootprintPackingService(() => stop);
        var input = Enumerable.Range(0, 3).Select(i => new BoxToken(new OrderLine { Length = 100, Width = 80 }, i)).ToArray();
        using (var cursor = cancelled.Steps(400, 300, 5, input, false, true).GetEnumerator())
        { Check(cursor.MoveNext(), "有限族暂停夹点"); stop = true; Check(!cursor.MoveNext(), "有限族支持取消"); }
        Check(cancelled.CacheBytes == 0, "未完成变体不能缓存为完成");
    }
}
