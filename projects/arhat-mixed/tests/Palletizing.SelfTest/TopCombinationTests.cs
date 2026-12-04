using Palletizing.Core;

internal static class TopCombinationTests
{
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    internal static ArhatStackPlan Baseline(string sku)
    {
        var boxes = Enumerable.Range(0, 8).Select(i => new BoxPlacement {
            PlacementId = sku + i, Sku = sku, PalletId = sku, Sequence = i + 1,
            X = 50 + i % 2 * 1000, Y = 50 + i / 2 % 2 * 1000, Z = i < 4 ? 100 : 345,
            Length = 100, Width = 100, Height = 100, Orientation = 1, StackLevel = 1,
            LayerIndex = i < 4 ? 0 : 2, SupportColumn = i < 4 }).ToList();
        return new() { StackId = sku, TotalHeight = 345, Layers = new() {
            new() { Kind = LayerKind.Cartons, Height = 100, Boxes = boxes.Take(4).ToList() },
            new() { Kind = LayerKind.IntermediatePallet, BaseZ = 100, Height = 145, LayerIndex = 1 },
            new() { Kind = LayerKind.Cartons, BaseZ = 245, Height = 100, LayerIndex = 2, Boxes = boxes.Skip(4).ToList() }
        } };
    }
    internal static List<BoxPlacement> Layout(IEnumerable<BoxPlacement> source, bool columns)
    {
        var boxes = source.OrderBy(b => b.Sequence).Select(TopLayerMerger.CloneBox).ToList();
        var xs = columns ? new[] { 50, 170, 300, 520 } : new[] { 50, 180, 320, 450 };
        for (var i = 0; i < boxes.Count; i++)
        {
            var b = boxes[i]; b.X = xs[i % 4]; b.Y = columns ? 50 : 50 + i / 4 * 100;
            b.Z = columns ? 100 + i / 4 * 100 : 100; b.LayerIndex = 0;
            b.StackLevel = columns ? 1 + i / 4 : 1; b.SupportColumn = false; b.ApproachPoint = null;
            b.SupportedByPlacementIds = columns && i >= 4 ? new() { boxes[i - 4].PlacementId } : new();
        }
        return boxes;
    }
    internal static void Run()
    {
        CheckProfiles();
        var referenceCandidates = new Dictionary<(int, bool, bool), string>();
        foreach (var count in new[] { 2, 3 })
        foreach (var reverse in new[] { false, true })
        foreach (var quality in new[] { false, true })
        foreach (var memoEnabled in new[] { false, true })
        {
            var options = new PlannerOptions(true) { TopQualityEnabled = quality, Gripper = new() { Length = 80, Width = 80, Height = 80 },
                MaxPlanningTime = TimeSpan.FromSeconds(20) };
            var progress = new List<(string Stage, int Done)>();
            options.PlanningProgress = (stage, done, total) => progress.Add((stage, done));
            var skus = Enumerable.Range(0, count).Select(i => ((char)('A' + i)).ToString()).ToList();
            var baseline = skus.Select(Baseline).ToList();
            var sequence = 0;
            foreach (var b in baseline.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) b.Sequence = ++sequence;
            var path = ApproachPlanner.Plan(baseline, skus, options, () => false);
            Check(path.Status == ApproachStatus.Passed, "组合基线可执行");
            var parent = new OrderPlanner.CandidatePlan { Stacks = baseline, Approach = path,
                Order = skus.Select(s => new OrderLine { Sku = s, Quantity = 8, Length = 100, Width = 100, Height = 100, UnitsPerTier = 20 }).ToList(),
                Quality = LayoutScoring.Measure(baseline.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) };
            var actual = new List<OrderPlanner.CandidatePlan>();
            var parentSnapshot = Palletizing.Testing.JsonOrderAdapter.Write(parent.Stacks);
            var snapshots = new List<string>();
            var clock = new OrderPlanner.PlanningClock(options.MaxPlanningTime);
            using var scheduler = new OrderPlanner.TopWorkScheduler(options, clock, new ApproachCollisionMemo(),
                new SearchDiagnostics(), candidate => { actual.Add(candidate); snapshots.Add(Palletizing.Testing.JsonOrderAdapter.Write(candidate.Stacks)); }, () => null);
            scheduler.ReplayMemoEnabled = memoEnabled;
            scheduler.ShareLayoutKeys = memoEnabled;
            scheduler.ShareParentSnapshots = memoEnabled;
            scheduler.SingleGeometryStepPerSlice = true;
            scheduler.GeometrySource = (phase, lower, upper, baseZ, ranks) => phase != 0
                ? Array.Empty<List<BoxPlacement>?>()
                : new[] { Layout(lower.Concat(upper), !reverse), Layout(lower.Concat(upper), reverse) };
            scheduler.Add(parent);
            while (scheduler.Pending > 0 && !clock.IsExpired) scheduler.Pump(10);
            Check(!clock.IsExpired, "小例调度必须完整完成，不能用截断掩盖候选缺失");
            Check(progress.Any(p => p.Stage == "顶部快速合并" && p.Done > 0), "短于节流窗口的快排也必须至少报告一次完成进度");
            Check(parentSnapshot == Palletizing.Testing.JsonOrderAdapter.Write(parent.Stacks), "续算全过程不得修改父方案的箱序、ID、点位或支撑");
            for (var i = 0; i < actual.Count; i++)
                Check(snapshots[i] == Palletizing.Testing.JsonOrderAdapter.Write(actual[i].Stacks), "后续候选不得污染已经记录的候选快照");
            var complete = actual.Where(c => c.SavedPallets == count).ToList();
            Check(complete.Count > 0, "应产生全部总垛均合并的结果");
            var expected = new List<LayoutQuality>();
            for (var mask = 0; mask < 1 << count; mask++)
            {
                var stacks = baseline.Select((s, i) => new ArhatStackPlan { StackId = s.StackId,
                    Layers = new() { new() { Kind = LayerKind.Cartons, IsTopMerged = true,
                        Boxes = Layout(s.Layers.SelectMany(l => l.Boxes), (mask & 1 << i) != 0) } } }).ToList();
                foreach (var stack in stacks) { stack.TotalHeight = stack.Layers[0].Boxes.Max(b => b.Z); stack.Layers[0].Height = stack.TotalHeight; }
                Check(ApproachPlanner.Plan(stacks, skus, options, () => false).Status == ApproachStatus.Passed &&
                    ApproachPlanner.Plan(stacks, skus, options, () => false, replayOnly: true).Status == ApproachStatus.Passed, "串行组合独立可执行");
                expected.Add(LayoutScoring.Measure(stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)));
            }
            var minimum = expected.Min(q => q.Height);
            var best = expected.Where(q => q.Height == minimum).OrderBy(q => q, Comparer<LayoutQuality>.Create(LayoutScoring.Compare)).First();
            // Quality-on also runs real group compaction, which may legitimately improve the injected raw candidates.
            var found = complete.Any(c => c.Quality.Height <= minimum && LayoutScoring.Compare(c.Quality, best) <= 0);
            Console.WriteLine($"COMBINATIONS stacks={count} reverse={reverse} quality={quality} memo={memoEnabled} expectedHeight={minimum} actualMin={complete.Min(c => c.Quality.Height)} expectedVoid={best.SlabVoidRatio:R} found={found}");
            Check(found, "生产调度必须覆盖完整组合最优，不能用中间完整评分剪掉未来优胜者");
            var exact = Palletizing.Testing.JsonOrderAdapter.Write(actual.Select(c => new {
                c.Stacks, c.Quality, c.SavedPallets, c.AddedPallets }).ToList());
            if (!memoEnabled) referenceCandidates[(count, reverse, quality)] = exact;
            else Check(referenceCandidates[(count, reverse, quality)] == exact,
                "重放复用与禁用参考的完整候选流、次序、支撑、点位及质量必须精确一致");
        }
    }
    private static void CheckProfiles()
    {
        var source = Baseline("A").Layers.SelectMany(l => l.Boxes).ToList();
        var flat = Layout(source, false); var columns = Layout(source, true);
        var pf = TopContinuationProfile.Create(flat)!; var pc = TopContinuationProfile.Create(columns)!;
        Check(!pf.Dominates(pc) && !pc.Dominates(pf), "不同高度带不可由完整比率支配");
        Check(TopContinuationProfile.Create(flat, () => true) == null, "中止统计不是完成证书");
        BoxPlacement Box(string id, int x, int y, int z, int level) => new() { PlacementId = id, PalletId = "A", Sku = "A",
            X = x, Y = y, Z = z, Length = 100, Width = 100, Height = 100, StackLevel = level, Orientation = 1 };
        var isolated = new[] { Box("0", 50, 50, 100, 1), Box("1", 150, 50, 100, 1), Box("2", 350, 50, 100, 1) };
        var connected = new[] { Box("0", 50, 50, 100, 1), Box("1", 250, 50, 100, 1), Box("2", 150, 200, 100, 1) };
        var pi = TopContinuationProfile.Create(isolated)!; var pn = TopContinuationProfile.Create(connected)!;
        Check(!pi.Dominates(pn) && !pn.Dominates(pi), "空洞与最大孤立距各有优劣必须同时保留");
        var partialSupport = new[] { Box("0", 50, 50, 100, 1), Box("1", 170, 50, 100, 1),
            Box("2", 60, 50, 200, 2), Box("3", 180, 50, 200, 2) };
        var fullSupport = new[] { Box("0", 50, 50, 100, 1), Box("1", 250, 50, 100, 1),
            Box("2", 50, 50, 200, 2), Box("3", 250, 50, 200, 2) };
        var ps = TopContinuationProfile.Create(partialSupport)!; var pt = TopContinuationProfile.Create(fullSupport)!;
        Check(!ps.Dominates(pt) && !pt.Dominates(ps), "紧凑度与最差支撑率各有优劣必须同时保留");
        var random = new Random(91338); var certificates = 0;
        for (var test = 0; test < 300; test++)
        {
            var a = Layout(source, test % 2 == 0); var b = a.Select(TopLayerMerger.CloneBox).ToList();
            // Use a uniform expansion per layout, preserving nonintersection and support columns.
            var step = 110 + random.Next(5) * 20;
            for (var i = 0; i < b.Count; i++) b[i].X = 50 + i % 4 * step;
            var p = TopContinuationProfile.Create(a)!; var q = TopContinuationProfile.Create(b)!;
            if (!p.Dominates(q) && !q.Dominates(p)) continue;
            certificates++;
            var better = p.Dominates(q) ? a : b; var worse = p.Dominates(q) ? b : a;
            for (var context = 0; context < 8; context++)
            {
                var other = Layout(Baseline("C").Layers.SelectMany(l => l.Boxes), context % 2 == 0);
                var offset = random.Next(20);
                foreach (var box in other) { box.X += offset; box.Z += context * 150; }
                var before = context % 2 == 0;
                var actual = LayoutScoring.Measure(before ? other.Concat(better) : better.Concat(other));
                var expected = LayoutScoring.Measure(before ? other.Concat(worse) : worse.Concat(other));
                Check(LayoutScoring.Compare(actual, expected) <= 0 && actual.Height <= expected.Height,
                    "原始逐项支配在变化的公共前缀/后缀垛中必须保持不劣");
            }
        }
        Check(certificates > 100, "随机测试必须实际触发大量支配证书");
    }
}
