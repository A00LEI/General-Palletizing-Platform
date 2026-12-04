using Palletizing.Core;
using Palletizing.Testing;

internal static class StructuredSearchTests
{
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    internal static void Run()
    {
        Check(new PlannerOptions(true).SearchStrategy == PlannerSearchStrategy.LegacyExplore, "验收前保持旧默认");
        var initial = new HashSet<string>(); var centers = new List<string>(); var seen = new HashSet<string>();
        var options = new PlannerOptions(true) { SearchStrategy = PlannerSearchStrategy.Structured, QualityPolicy = QualityPolicy.LowFirst,
            MaxSearchStates = 0, MaxPlanningTime = TimeSpan.FromSeconds(45), TopLayerMergeEnabled = false,
            Pallet = new() { MaxStackHeight = 100 } };
        var sync = new object();
        options.SearchAudit = (stage, key) => { lock(sync) {
            if (stage == "initial-order") initial.Add(key);
            if (stage == "structured-frozen-center") centers.Add(key);
            if (stage == "outer-evaluate") Check(seen.Add(key), "完整相同顺序不得重复评估");
        } };
        var request = new OrderPlanRequest { OrderId = "STRUCTURED-FINITE", Lines = "ABCDEF".Select(s => new OrderLine {
            Sku = s.ToString(), Quantity = 1, Length = 100, Width = 100, Height = 100, UnitsPerTier = 99 }).ToList() };
        var seedQuantities = request.Lines.ToDictionary(l => l.Sku, l => l.Quantity);
        var seeds = OrderPlanner.StructuredPrefixSeeds(options, request.Lines, seedQuantities,
            new HashSet<string>(), new(TimeSpan.FromSeconds(10)));
        Check(seeds.Count > 0 && seeds.Count <= 3 * request.Lines.Count * Math.Max(1, request.Lines.Count - 1) && seeds.All(s =>
            s.Select(l => l.Sku).OrderBy(x => x).SequenceEqual(request.Lines.Select(l => l.Sku).OrderBy(x => x))),
            "实际二维二元前缀只生成最多3N(N-1)个完整、守恒、无重复SKU的有限种子");
        Check(seeds.Select(s => string.Join(",", s.Select(l => l.Sku))).SequenceEqual(
            OrderPlanner.StructuredPrefixSeeds(options, request.Lines, seedQuantities, new HashSet<string>(),
                new(TimeSpan.FromSeconds(10))).Select(s => string.Join(",", s.Select(l => l.Sku)))), "有限种子确定性");
        var result = new OrderPlanner(options).Plan(request);
        Check(result.Status == PlanStatus.Success && result.IsExecutable && result.Search.StrategyFlowCompleted && !result.Search.Truncated,
            "结构化策略应自然完成，不是时间截断");
        var expected = new HashSet<string>(initial);
        foreach (var center in centers)
        {
            var items = center.Split(',');
            for (var i = 0; i < items.Length; i++)
            for (var j = 0; j < items.Length; j++)
            {
                var move = items.ToList(); var sku = move[i]; move.RemoveAt(i); move.Insert(j, sku); expected.Add(string.Join(",", move));
                var swap = items.ToArray(); (swap[i], swap[j]) = (swap[j], swap[i]); expected.Add(string.Join(",", swap));
            }
        }
        Check(expected.SetEquals(seen), "严格覆盖初始及冻结中心的一轮完整move/swap，不增加递归邻域/全排列兜底");
        Check(centers.Count <= request.Lines.Count * 3 + 1 && centers.Count == result.Search.FrozenOrderRepresentatives,
            "代表按首SKU三种偏好加当前最好方案冻结");
        Check(result.Search.InitialOrdersEvaluated + result.Search.NeighborhoodOrdersEvaluated == seen.Count, "分阶段顺序计数守恒");
        Check(result.Search.SubsetDpOrdersGenerated > 0 && result.Search.SurrogateOrdersScored > 0,
            "少于8型号的Structured订单也应获得有限DP/二维预评分初始顺序，不再依赖不存在的全排列兜底");
        Check(result.PlanningContext!.SearchStrategy == PlannerSearchStrategy.Structured, "结果记录实际策略");
        options.SearchAudit = null; options.MaxSearchStates = 1;
        var limited = new OrderPlanner(options).Plan(request);
        Check(limited.Search.StateLimitReached && !limited.Search.StrategyFlowCompleted && limited.Search.Truncated,
            "状态保护不得被改写为策略完成");
        using var cancelled = new CancellationTokenSource(); cancelled.Cancel(); options.CancellationToken = cancelled.Token;
        var stopped = new OrderPlanner(options).Plan(request);
        Check(stopped.Status == PlanStatus.Cancelled && !stopped.Search.StrategyFlowCompleted, "取消不得伪装完成");
        options.CancellationToken = default; options.ApproachEnabled = false;
        var noPath = new OrderPlanner(options).Plan(request);
        Check(noPath.Status == PlanStatus.ValidationFailed && noPath.Errors.Any(e => e.Code == "StructuredRequiresApproach") &&
            !noPath.Search.StrategyFlowCompleted, "结构化生产模式不能静默调用无过渡点的旧深搜流程");
        Console.WriteLine($"STRUCTURED initial={initial.Count} frozen={centers.Count} evaluated={seen.Count} ms={result.Search.TotalPlanningMilliseconds}");
        CatalogProduct();
        CatalogPipeline();
        RefinementPruning();
        using (var wheel = new OrderPlanner.TopWorkScheduler(new(), new(TimeSpan.FromSeconds(10)), new(), new(), _ => { }, () => null))
        {
            var cursor = typeof(OrderPlanner.TopWorkScheduler).GetField("turn", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)!;
            var expectedWheel = new[] { 0, 0, 0, 0, 1, 1, 3, 3, 2, 4 };
            for (var i = 0; i < 100_000; i++)
            {
                Check(wheel.NextPhaseIndex() == expectedWheel[i % expectedWheel.Length], "轮转顺序不能改变");
                Check((int)cursor.GetValue(wheel)! < expectedWheel.Length, "轮转游标必须有界，不能累计到int溢出再取负余数");
            }
        }
    }

    private static void RefinementPruning()
    {
        var low = TopCombinationTests.Layout(TopCombinationTests.Baseline("A").Layers.SelectMany(l => l.Boxes), false);
        var high = TopCombinationTests.Layout(TopCombinationTests.Baseline("A").Layers.SelectMany(l => l.Boxes), true);
        var tied = low.Select(TopLayerMerger.CloneBox).ToList(); foreach (var b in tied) b.X += 30;
        var material = 2 * low.Sum(b => (double)b.Length * b.Width * b.Height);
        Check(TopRefinementDominance.Select(new[] { high, low, tied }, material, 1600, () => false)
            .SequenceEqual(new[] { low, tied }), "只能剔除均高严格失优的XY精排种子，同均高的空间差异必须保留");
        Check(TopRefinementDominance.Select(new[] { high, low }, 1e20, 1600, () => false).Count == 2,
            "超过精确整数范围时必须保守保留所有种子");
        Check(TopRefinementDominance.Select(new[] { high, low }, material, 1600, () => true).Count == 0,
            "中断不能返回部分已认证的优胜种子");
        var options = new PlannerOptions(true) { SearchStrategy = PlannerSearchStrategy.Structured, QualityPolicy = QualityPolicy.LowFirst,
            MaxPlanningTime = TimeSpan.FromSeconds(20), Gripper = new() { Length = 80, Width = 80, Height = 80 } };
        var baseline = new[] { "A", "B" }.Select(TopCombinationTests.Baseline).ToList();
        var path = ApproachPlanner.Plan(baseline, new[] { "A", "B" }, options, () => false);
        Check(path.Status == ApproachStatus.Passed, "精排剪枝测试父方案应通过路径");
        var parent = new OrderPlanner.CandidatePlan { Stacks = baseline, Approach = path,
            Order = new[] { "A", "B" }.Select(s => new OrderLine { Sku = s, Quantity = 8, Length = 100, Width = 100, Height = 100 }).ToList(),
            Quality = LayoutScoring.Measure(baseline.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) };
        List<OrderPlanner.CandidatePlan> Run(bool prune)
        {
            var actual = new List<OrderPlanner.CandidatePlan>(); var diagnostics = new SearchDiagnostics();
            var clock = new OrderPlanner.PlanningClock(options.MaxPlanningTime);
            using var scheduler = new OrderPlanner.TopWorkScheduler(options, clock, new(), diagnostics, actual.Add, () => null);
            scheduler.RefinementDominanceEnabled = prune;
            scheduler.CatalogLocalDominanceEnabled = false; scheduler.CatalogScorePruningEnabled = false;
            scheduler.GeometrySource = (phase, lo, hi, z, ranks) => phase == 0 ? new[] {
                TopCombinationTests.Layout(lo.Concat(hi), true), TopCombinationTests.Layout(lo.Concat(hi), false) }
                : Array.Empty<List<BoxPlacement>?>();
            scheduler.Add(parent); while (scheduler.Pending > 0 && !clock.IsExpired) scheduler.Pump(10);
            Check(!clock.IsExpired && actual.Count > 0, "精排剪枝完整参考应自然完成");
            Check(prune ? diagnostics.TopCompactionSeedsPruned == 2 : diagnostics.TopCompactionSeedsPruned == 0,
                "两个局部高柱种子的失优应实际命中，不能仅增加计数");
            foreach (var c in actual) Check(ApproachPlanner.Plan(c.Stacks, new[] { "A", "B" }, options, () => false,
                replayOnly: true).Status == ApproachStatus.Passed, "剪枝后的完整候选仍应独立原点位重放通过");
            return actual;
        }
        var reference = Run(false); var reduced = Run(true);
        foreach (var c in reference)
            Check(reduced.Any(r => r.SavedPallets == c.SavedPallets && r.Quality.Height <= c.Quality.Height &&
                LayoutScoring.Compare(r.Quality, c.Quality, QualityPolicy.LowFirst) <= 0),
                "每个被省去的精排结果必须有同托盘数、不更高、新评分不劣的完整可执行替代");
    }

    private static void CatalogPipeline()
    {
        var options = new PlannerOptions(true) { SearchStrategy = PlannerSearchStrategy.Structured,
            QualityPolicy = QualityPolicy.LowFirst, TopQualityEnabled = false, MaxPlanningTime = TimeSpan.FromSeconds(20),
            Gripper = new() { Length = 80, Width = 80, Height = 80 } };
        var skus = new[] { "A", "B" };
        var stacks = skus.Select(TopCombinationTests.Baseline).ToList();
        var path = ApproachPlanner.Plan(stacks, skus, options, () => false);
        Check(path.Status == ApproachStatus.Passed, "流水目录的父方案应可执行");
        var parents = new[] { stacks, stacks.AsEnumerable().Reverse().ToList() }.Select(s => new OrderPlanner.CandidatePlan {
            Stacks = s, Approach = path, Order = skus.Select(sku => new OrderLine { Sku = sku, Quantity = 8,
                Length = 100, Width = 100, Height = 100, UnitsPerTier = 20 }).ToList(),
            Quality = LayoutScoring.Measure(s.SelectMany(p => p.Layers).SelectMany(l => l.Boxes)) }).ToList();
        List<string> Run(bool stream, int pulses)
        {
            var actual = new List<string>(); var clock = new OrderPlanner.PlanningClock(options.MaxPlanningTime);
            var diagnostics = new SearchDiagnostics();
            using var scheduler = new OrderPlanner.TopWorkScheduler(options, clock, new(), diagnostics,
                c => actual.Add(JsonOrderAdapter.Write(c.Stacks)), () => null);
            scheduler.StreamCatalogParents = stream;
            scheduler.StructuredNullPulseBatch = pulses;
            scheduler.CatalogScorePruningEnabled = false; scheduler.CatalogLocalDominanceEnabled = false;
            scheduler.GeometrySource = (phase, lo, hi, z, ranks) => phase == 0
                ? Enumerable.Repeat<List<BoxPlacement>?>(null, 71).Concat(new[] {
                    TopCombinationTests.Layout(lo.Concat(hi), true), TopCombinationTests.Layout(lo.Concat(hi), false) })
                : Array.Empty<List<BoxPlacement>?>();
            foreach (var parent in parents) scheduler.Add(parent);
            Check(scheduler.Pending > 0, "尚未展开的目录必须计入未完成任务");
            if (stream) Check(diagnostics.TopCatalogParents == 0, "流水模式登记阶段不得展开所有目录");
            while (scheduler.Pending > 0 && !clock.IsExpired) scheduler.Pump(10);
            Check(!clock.IsExpired && diagnostics.TopCatalogParents == 2 && actual.Count == 16,
                "流水模式必须完成每个原始父方案及其完整局部组合");
            return actual.OrderBy(s => s, StringComparer.Ordinal).ToList();
        }
        Check(Run(true, 64).SequenceEqual(Run(false, 1)), "流水目录/空脉冲批处理与全部展开/单脉冲参考应产生完全相同的可执行组合");
    }

    private static void CatalogProduct()
    {
        foreach (var count in new[] { 2, 3 })
        foreach (var contextCrossesBase in new[] { false, true })
        {
            var options = new PlannerOptions(true) { SearchStrategy = PlannerSearchStrategy.Structured, QualityPolicy = QualityPolicy.LowFirst,
                TopQualityEnabled = false, MaxPlanningTime = TimeSpan.FromSeconds(20),
                Gripper = new() { Length = 80, Width = 80, Height = 80, ClearanceZ = contextCrossesBase ? 101 : 0 } };
            var skus = Enumerable.Range(0, count).Select(i => ((char)('A' + i)).ToString()).ToList();
            var baseline = skus.Select(TopCombinationTests.Baseline).ToList();
            var path = ApproachPlanner.Plan(baseline, skus, options, () => false);
            // A gripper extending beneath carton bottom legitimately collides with the intermediate
            // pallet; use the normal safe context for the baseline and assert no false local certificate below.
            if (contextCrossesBase)
            {
                Check(path.Status != ApproachStatus.Passed, "工具跨越底面必须实际检查中间托盘");
                continue;
            }
            var parent = new OrderPlanner.CandidatePlan { Stacks = baseline, Approach = path,
                Order = skus.Select(s => new OrderLine { Sku = s, Quantity = 8, Length = 100, Width = 100, Height = 100, UnitsPerTier = 20 }).ToList(),
                Quality = LayoutScoring.Measure(baseline.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) };
            var snapshot = JsonOrderAdapter.Write(parent.Stacks); var actual = new List<OrderPlanner.CandidatePlan>();
            var diagnostics = new SearchDiagnostics(); var clock = new OrderPlanner.PlanningClock(options.MaxPlanningTime);
            using var scheduler = new OrderPlanner.TopWorkScheduler(options, clock, new(), diagnostics, actual.Add, () => null);
            scheduler.CatalogScorePruningEnabled = false; // Exhaustive product reference, including dominated full layouts.
            scheduler.CatalogLocalDominanceEnabled = false;
            scheduler.GeometrySource = (phase, lo, hi, z, ranks) => {
                Check(phase != 2, "Structured不得创建任意深搜订阅");
                return phase == 0 ? new[] { TopCombinationTests.Layout(lo.Concat(hi), true), TopCombinationTests.Layout(lo.Concat(hi), false) }
                    : Array.Empty<List<BoxPlacement>?>();
            };
            scheduler.Add(parent);
            while (scheduler.Pending > 0 && !clock.IsExpired) scheduler.Pump(10);
            Check(!clock.IsExpired && diagnostics.TopCatalogParents == 1, "局部结果不能递归注册新整单父方案");
            Check(actual.Count == (int)Math.Pow(3, count) - 1 && actual.Count(c => c.SavedPallets == count) == (1 << count),
                "局部目录必须包含基线且覆盖全部笛卡尔组合，不能每垛只取单一最好");
            Check(snapshot == JsonOrderAdapter.Write(parent.Stacks), "组合不可修改原父方案");
            foreach (var candidate in actual)
            {
                Check(candidate.Stacks.Count == count && candidate.Stacks.Sum(s => 1 + s.Layers.Count(l => l.Kind == LayerKind.IntermediatePallet)) == count * 2 - candidate.SavedPallets,
                    "组合托盘守恒且绝不增垛");
                Check(ApproachPlanner.Plan(candidate.Stacks, skus, options, () => false, replayOnly: true).Status == ApproachStatus.Passed,
                    "每个完整组合必须独立原点位重放通过");
            }
            var pruned = new List<OrderPlanner.CandidatePlan>(); var reducedDiagnostics = new SearchDiagnostics();
            using var reduced = new OrderPlanner.TopWorkScheduler(options, new(options.MaxPlanningTime), new(),
                reducedDiagnostics, pruned.Add, () => null);
            reduced.GeometrySource = scheduler.GeometrySource;
            reduced.Add(parent);
            while (reduced.Pending > 0) reduced.Pump(10);
            foreach (var reference in actual)
                Check(pruned.Any(c => c.SavedPallets == reference.SavedPallets && c.Quality.Height <= reference.Quality.Height &&
                    LayoutScoring.Compare(c.Quality, reference.Quality, options.QualityPolicy) <= 0),
                    "被支配组合必须有同成本、不更高且评分不劣的完整替代；高度窗口不会排除这个替代");
            Check(reducedDiagnostics.TopCombinationScorePrunes > 0 && pruned.Count < actual.Count,
                "必须实际消除重复完整重放而不是只增加计数");
        }
    }
}
