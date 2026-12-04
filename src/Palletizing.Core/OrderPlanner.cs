using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Threading.Tasks;

namespace Palletizing.Core;

/// <summary>带固定运行配置的离线整单码垛规划器，可重复用于多张订单。</summary>
public sealed partial class OrderPlanner
{
    private readonly PlannerOptions options;
    private readonly bool productionPoliciesNormalized;

    public OrderPlanner() : this(new PlannerOptions()) { }

    public OrderPlanner(PlannerOptions options)
    {
        if (options == null) throw new ArgumentNullException(nameof(options));
        this.options = new PlannerOptions
        {
            HistoricalComparison = options.HistoricalComparison,
            SearchStrategy = options.SearchStrategy,
            QualityPolicy = options.QualityPolicy,
            TopPlacementPolicy = options.TopPlacementPolicy,
            Pallet = options.Pallet == null ? null! : new PalletSpecification
            {
                Length = options.Pallet.Length,
                Width = options.Pallet.Width,
                MaxStackHeight = options.Pallet.MaxStackHeight,
                IntermediatePalletHeight = options.Pallet.IntermediatePalletHeight
            },
            MaxSearchStates = options.MaxSearchStates,
            MaxPlanningTime = options.MaxPlanningTime,
            ArhatCartonGap = options.ArhatCartonGap,
            ApproachEnabled = options.ApproachEnabled,
            ApproachHorizontalFactor = options.ApproachHorizontalFactor,
            ApproachHeightFactor = options.ApproachHeightFactor,
            ApproachSqueezeClearance = options.ApproachSqueezeClearance,
            TopQualityEnabled = options.TopQualityEnabled,
            TopQualityHeightAllowance = options.TopQualityHeightAllowance,
            CancellationToken = options.CancellationToken,
            TopLayerMergeEnabled = options.TopLayerMergeEnabled,
            TopMergeMinSupportRatio = options.TopMergeMinSupportRatio,
            CollisionEnabled = options.CollisionEnabled,
            SearchProgress = options.SearchProgress,
            PlanningProgress = options.PlanningProgress,
            ValidatedTopObserver = options.ValidatedTopObserver,
            SearchAudit = options.SearchAudit,
            DeferredAudit = options.DeferredAudit,
            DiscoveryDiversityEnabled = options.DiscoveryDiversityEnabled,
            Gripper = options.Gripper == null ? null : new GripperSpecification
            {
                Anchor = options.Gripper.Anchor,
                Length = options.Gripper.Length,
                Width = options.Gripper.Width,
                Height = options.Gripper.Height,
                ClearanceXY = options.Gripper.ClearanceXY,
                ClearanceZ = options.Gripper.ClearanceZ,
                ContactHeight = options.Gripper.ContactHeight,
                RotateWithCarton = options.Gripper.RotateWithCarton
            }
        };
        if (!options.HistoricalComparison)
        {
            productionPoliciesNormalized = options.SearchStrategy != PlannerSearchStrategy.Structured ||
                options.QualityPolicy != QualityPolicy.LowFirst || options.TopPlacementPolicy != TopPlacementPolicy.SpaceCompact ||
                !options.ApproachEnabled || !options.TopQualityEnabled || !options.TopLayerMergeEnabled;
            this.options.SearchStrategy = PlannerSearchStrategy.Structured;
            this.options.QualityPolicy = QualityPolicy.LowFirst;
            this.options.TopPlacementPolicy = TopPlacementPolicy.SpaceCompact;
            this.options.ApproachEnabled = this.options.TopQualityEnabled = this.options.TopLayerMergeEnabled = true;
        }
    }

    public OrderPlanResult Plan(OrderPlanRequest? request)
    {
        var clock = new PlanningClock(options.MaxPlanningTime, options.CancellationToken);
        var result = new OrderPlanResult
        {
            PlanningContext = PlanningContext.Capture(options),
            OrderId = request?.OrderId ?? string.Empty,
            Status = PlanStatus.ValidationFailed
        };
        if (productionPoliciesNormalized) result.Warnings.Add(new PlanIssue { Code = "ProductionPoliciesFixed",
            Message = "5.4已固定启用Structured、LowFirst、SpaceCompact、生产过渡点、顶部合并和质量优化；旧策略选择/关闭字段仅保留接口兼容，本次已归一化。实际参数见planningContext。" });
        if (request == null)
        {
            AddError(result, "RequestNull", "订单请求不能为空");
            return Finish(result, clock);
        }

        var lines = ValidateAndMerge(request, options, result);
        if (result.Errors.Count > 0) return Finish(result, clock);

        var fixedPatternFallbacks = FindFixedPatternFallbacks(options.Pallet!, lines);
        foreach (var sku in fixedPatternFallbacks)
            result.Warnings.Add(new PlanIssue
            {
                Code = "FixedPatternFallback",
                Sku = sku,
                Message = "纸箱尺寸不满足预设固定垛型，已改用通用二维EMS排样"
            });

        Allocate(lines, result);
        if (!BuildHalfPallets(options.Pallet!, lines, fixedPatternFallbacks, result, clock))
        {
            if (clock.IsExpired) SetTimeLimit(result, false);
            else result.Status = PlanStatus.NoFeasiblePlan;
            return Finish(result, clock);
        }

        var arhatLines = result.Allocations
            .Where(a => a.ArhatQuantity > 0)
            .Select(a => lines.Single(l => l.Sku == a.Sku))
            .ToList();
        var halfOnlyLines = result.Allocations
            .Where(a => a.ArhatQuantity == 0)
            .Select(a => lines.Single(l => l.Sku == a.Sku))
            .ToList();

        var lowerBounds = CalculateLowerBounds(options.Pallet, arhatLines, result.Allocations,
            options.TopLayerMergeEnabled);
        var search = SearchArhatOrders(options, arhatLines, result.Allocations, fixedPatternFallbacks,
            lowerBounds, clock);
        result.Search = search.Diagnostics;
        DescribeFixedRetention(result,search.Best,arhatLines,fixedPatternFallbacks);
        result.Search.MixedSkuSupportLayers = search.Best == null ? 0 : search.Best.Stacks.SelectMany(s=>s.Layers)
            .Count(l=>l.HasIntermediatePalletAbove && l.Boxes.Where(b=>b.SupportColumn).Select(b=>b.Sku).Distinct().Count()>1);
        result.Search.LowerBoundPhysicalPalletCount = result.HalfPallets.Count +
            (options.TopLayerMergeEnabled
                ? Math.Max(lowerBounds.ArhatStacks,
                    lowerBounds.CartonLayers - lowerBounds.ArhatStacks)
                : lowerBounds.CartonLayers);
        if (search.Best == null)
        {
            result.Collision = search.Collision;
            result.Approach = search.Approach;
            if (options.ApproachEnabled && clock.IsExpired)
                result.Approach.Status = options.CancellationToken.IsCancellationRequested ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached;
            if (search.Diagnostics.TimeLimitReached) SetTimeLimit(result, false);
            else
            {
                result.Status = search.Diagnostics.Truncated ? PlanStatus.SearchLimitReached : PlanStatus.CandidateSearchExhausted;
                AddError(result, result.Status.ToString(),
                    search.Diagnostics.Truncated ? "达到型号顺序搜索上限，尚未找到可执行方案" : "未找到满足垛型及夹具约束的方案");
            }
            return Finish(result, clock);
        }

        result.ArhatStacks = search.Best.Stacks;
        result.Approach = search.Best.Approach;
        result.Quality = search.Best.Quality;
        result.Collision = search.Best.Collision;
        result.SkuCallSequence = search.Best.Order.Select(l => l.Sku)
            .Concat(halfOnlyLines.Select(l => l.Sku)).ToList();
        var baselinePhysicalPallets = result.HalfPallets.Count + result.ArhatStacks.Count +
                                      result.ArhatStacks.Sum(stack => stack.Layers.Count(layer =>
                                          layer.Kind == LayerKind.IntermediatePallet));
        var topMergeWatch = Stopwatch.StartNew();
        if (!options.ApproachEnabled) ApplyTopLayerMerges(search.Best, result, clock);
        topMergeWatch.Stop();
        result.Search.TopLayerMergeMilliseconds = topMergeWatch.ElapsedMilliseconds;
        BuildTaskSteps(lines, result);
        NormalizeOutputOrder(result);
        FinalizeSummary(result, baselinePhysicalPallets);
        if (options.ApproachEnabled)
        {
            result.Summary.SavedPalletCount = search.Best.SavedPallets;
            result.Summary.PathAddedPalletCount = search.Best.AddedPallets;
            // Cooperative work is spread across candidates; report its total wall time, not an unset winner timer.
            result.Search.TopLayerMergeMilliseconds = result.Search.TopSchedulingMilliseconds;
            result.Search.ExecutionValidationMilliseconds = search.Best.ValidationMilliseconds;
            // Fixed-work safety finalization of the retained snapshot, not further candidate search.
            // Even after search timeout/cancellation, recheck the actual normalized output points without
            // the scheduler's replay cache. Like task materialization, this is included in total elapsed time.
            var finalReplayWatch = Stopwatch.StartNew();
            var finalReplay = ApproachPlanner.Plan(result.ArhatStacks, result.SkuCallSequence, options,
                () => false, replayOnly: true);
            result.Search.FinalOutputReplayMilliseconds = finalReplayWatch.ElapsedMilliseconds;
            result.IsExecutable = result.Approach.Status == ApproachStatus.Passed &&
                finalReplay.Status == ApproachStatus.Passed && ValidateTaskReplay(result) &&
                BoundaryStructureValid(result.ArhatStacks, lines, options.Pallet, () => false) &&
                FixedPatternPolicy.Validate(result.ArhatStacks,lines,options.Pallet,()=>false);
            result.Warnings.AddRange(search.Best.Warnings);
            if (!result.IsExecutable)
            {
                result.TaskSteps.Clear();
                AddError(result, "ExecutionValidationFailed", "最终任务或原点位重放不满足箱数、ID、SKU、支撑/托盘时序或路径，禁止执行");
                result.Status = PlanStatus.NoFeasiblePlan;
                return Finish(result, clock);
            }
        }
        else result.Warnings.Add(new PlanIssue { Code = "ApproachDisabled", Message = "过渡点已关闭：仅用于旧版几何对照，不是完整路径生产方案" });
        FinalizeSearchDiagnostics(result);

        if (!result.Summary.ConservationOk)
        {
            result.Status = PlanStatus.NoFeasiblePlan;
            AddError(result, "ConservationFailed", "规划箱数与输入箱数不守恒");
            return Finish(result, clock);
        }

        if (result.Search.TimeLimitReached) SetTimeLimit(result, true);
        else result.Status = result.Search.Truncated ? PlanStatus.SearchLimitReached : PlanStatus.Success;
        if (result.Search.Truncated && !result.Search.TimeLimitReached)
            result.Warnings.Add(new PlanIssue { Code = "SearchTruncated", Message = "已返回当前最优方案，但候选顺序搜索达到上限" });
        return Finish(result, clock);
    }

    private static List<OrderLine> ValidateAndMerge(OrderPlanRequest request, PlannerOptions options,
        OrderPlanResult result)
    {
        if (string.IsNullOrWhiteSpace(request.OrderId)) AddError(result, "OrderIdRequired", "订单号不能为空");
        if (options.Pallet == null)
        {
            AddError(result, "PalletRequired", "托盘参数不能为空");
            return new List<OrderLine>();
        }
        else
        {
            if (options.Pallet.Length <= 0 || options.Pallet.Width <= 0)
                AddError(result, "InvalidPalletSize", "托盘长宽必须大于0");
            if (options.Pallet.MaxStackHeight <= 0 || options.Pallet.IntermediatePalletHeight <= 0)
                AddError(result, "InvalidPalletHeight", "最大垛高及中间托盘高度必须大于0");
        }
        if (request.Lines == null || request.Lines.Count == 0)
            AddError(result, "LinesRequired", "订单至少需要一个型号");
        if (options.MaxSearchStates < 0)
            AddError(result, "InvalidSearchLimit", "最大搜索状态数不能小于0，0表示不设上限");
        if (!Enum.IsDefined(typeof(PlannerSearchStrategy), options.SearchStrategy) ||
            !Enum.IsDefined(typeof(QualityPolicy), options.QualityPolicy) ||
            !Enum.IsDefined(typeof(TopPlacementPolicy), options.TopPlacementPolicy))
            AddError(result, "InvalidPlanningPolicy", "搜索/评分策略未实现或无效");
        if (options.TopPlacementPolicy == TopPlacementPolicy.SpaceCompact && !options.ApproachEnabled)
            AddError(result, "SpaceCompactRequiresApproach", "局部空间选位对照要求启用生产过渡点；不静默改用旧离线分支");
        if (options.SearchStrategy == PlannerSearchStrategy.Structured && !options.ApproachEnabled)
            AddError(result, "StructuredRequiresApproach", "Structured要求启用生产过渡点；关闭过渡点的旧版对照请显式使用LegacyExplore，不能静默转入旧深搜");
        if (options.Gripper != null && options.Gripper.Anchor != GripperAnchor.Center)
            AddError(result, "UnsupportedGripperAnchor", "目前只支持Center；角点参考尚未标定实现");
        if (options.MaxPlanningTime < TimeSpan.Zero)
            AddError(result, "InvalidTimeLimit", "规划时间上限不能小于0");
        if (options.ArhatCartonGap < 0)
            AddError(result, "InvalidArhatCartonGap", "叠罗汉纸箱间隙不能小于0");
        if (options.TopMergeMinSupportRatio <= 0 || options.TopMergeMinSupportRatio > 1 ||
            double.IsNaN(options.TopMergeMinSupportRatio) || double.IsInfinity(options.TopMergeMinSupportRatio))
            AddError(result, "InvalidTopMergeMinSupportRatio", "顶部合并最小支撑比例必须大于0且不超过1");
        if (options.TopQualityHeightAllowance < 0 || options.TopQualityHeightAllowance > 25)
            AddError(result, "InvalidQualityAllowance", "顶部质量高度额度必须在0至25mm内");
        if (new[] { options.ApproachHorizontalFactor, options.ApproachHeightFactor }.Any(v => v <= 0 || double.IsNaN(v) || double.IsInfinity(v)) ||
            options.ApproachSqueezeClearance < 0 || double.IsNaN(options.ApproachSqueezeClearance) || double.IsInfinity(options.ApproachSqueezeClearance))
            AddError(result, "InvalidApproachParameters", "过渡点偏移系数必须为有限正数，挤压范围必须为有限非负数");
        if (options.CollisionEnabled || options.ApproachEnabled)
        {
            var g = options.Gripper;
            if (g == null || g.Length <= 0 || g.Width <= 0 || g.Height <= 0 || g.ClearanceXY < 0 || g.ClearanceZ < 0 ||
                g.ContactHeight < 0 || double.IsNaN(g.ContactHeight) || double.IsInfinity(g.ContactHeight))
                AddError(result, "InvalidGripper", "生产过渡点/避碰模式必须提供合法夹具尺寸、安全间隙及本体接触高度");
        }
        if (result.Errors.Count > 0) return new List<OrderLine>();

        var merged = new List<OrderLine>();
        foreach (var input in request.Lines ?? new List<OrderLine>())
        {
            if (input == null) { AddError(result, "LineNull", "订单明细不能为空"); continue; }
            var raw = CloneLine(input);
            raw.Sku = (input.Sku ?? string.Empty).Trim();
            if (raw.Sku.Length == 0) { AddError(result, "SkuRequired", "型号不能为空"); continue; }
            if (raw.Quantity <= 0 || raw.Length <= 0 || raw.Width <= 0 || raw.Height <= 0 || raw.UnitsPerTier <= 0)
            {
                AddError(result, "InvalidLine", "数量、长宽高、每层箱数必须大于0", raw.Sku);
                continue;
            }
            if (!FitsPallet(raw, options.Pallet))
            {
                AddError(result, "CartonTooLarge", "纸箱任一允许方向均无法放入托盘", raw.Sku);
                continue;
            }
            var existing = merged.FirstOrDefault(l => l.Sku == raw.Sku);
            if (existing == null)
            {
                merged.Add(CloneLine(raw));
                continue;
            }
            if (!SameMaster(existing, raw))
            {
                AddError(result, "DuplicateSkuMismatch", "同一型号存在不一致的尺寸或主数据", raw.Sku);
                continue;
            }
            if (existing.Quantity > int.MaxValue - raw.Quantity) { AddError(result, "QuantityOverflow", "合并数量超过整数范围", raw.Sku); continue; }
            existing.Quantity += raw.Quantity;
        }
        return merged;
    }

    private static void Allocate(IReadOnlyList<OrderLine> lines, OrderPlanResult result)
    {
        foreach (var line in lines)
        {
            var fullLayers = line.Quantity / line.UnitsPerTier;
            var halfLayers = fullLayers >= 2 ? fullLayers : 0;
            var halfQty = halfLayers * line.UnitsPerTier;
            result.Allocations.Add(new SkuAllocation
            {
                Sku = line.Sku,
                InputQuantity = line.Quantity,
                HalfPalletLayers = halfLayers,
                HalfPalletQuantity = halfQty,
                ArhatQuantity = line.Quantity - halfQty
            });
        }
    }

    private static bool BuildHalfPallets(PalletSpecification pallet, IReadOnlyList<OrderLine> lines,
        ISet<string> fixedPatternFallbacks, OrderPlanResult result, PlanningClock clock)
    {
        var palletNo = 0;
        foreach (var allocation in result.Allocations.Where(a => a.HalfPalletQuantity > 0))
        {
            if (clock.IsExpired) return false;
            var line = lines.Single(l => l.Sku == allocation.Sku);
            var plan = new HalfPalletPlan
            {
                PalletId = $"HP-{++palletNo:000}",
                Sku = line.Sku,
                LayerCount = allocation.HalfPalletLayers,
                CartonCount = allocation.HalfPalletQuantity,
                TotalHeight = allocation.HalfPalletLayers * line.Height
            };
            if (plan.TotalHeight > pallet.MaxStackHeight)
            {
                AddError(result, "HalfPalletTooHigh", "半托高度超过最大垛高", line.Sku);
                return false;
            }

            var useFixedPattern = LayerPacker.HasFixedPattern(line.UnitsPerTier) &&
                                  !fixedPatternFallbacks.Contains(line.Sku);
            LayerPacker? emsLayout = null;
            for (var layerIndex = 0; layerIndex < allocation.HalfPalletLayers; layerIndex++)
            {
                if (clock.IsExpired) return false;
                var tokens = Enumerable.Range(0, line.UnitsPerTier)
                    .Select(i => new BoxToken(line, layerIndex * line.UnitsPerTier + i)).ToList();
                LayerPacker? packer;
                if (useFixedPattern)
                {
                    packer = new LayerPacker(pallet.Length, pallet.Width);
                    if (!packer.TryPlaceFixed(tokens, layerIndex)) packer = null;
                }
                else
                {
                    emsLayout ??= LayerPacker.TryPackBest(pallet.Length, pallet.Width, tokens, () => clock.IsExpired);
                    if (clock.IsExpired) return false;
                    packer = emsLayout;
                }
                if (packer == null)
                {
                    AddError(result, "UnitsPerTierDoesNotFit", $"每层{line.UnitsPerTier}箱无法放入托盘", line.Sku);
                    return false;
                }
                var layer = ToLayer(packer.Placed, plan.PalletId, StationKind.HalfPallet,
                    layerIndex, layerIndex * line.Height, false, false, useFixedPattern);
                if (!useFixedPattern && plan.Layers.Count > 0 && !IsFullySupported(layer, plan.Layers[plan.Layers.Count - 1]))
                {
                    AddError(result, "UnsupportedHalfPalletLayer", "通用排样的上层纸箱未得到下层完整支撑", line.Sku);
                    return false;
                }
                plan.Layers.Add(layer);
            }
            AssignHalfPalletSequences(plan, useFixedPattern);
            result.HalfPallets.Add(plan);
        }
        return true;
    }

    private static SearchOutcome SearchArhatOrders(PlannerOptions options, List<OrderLine> arhatLines,
        IReadOnlyList<SkuAllocation> allocations, ISet<string> fixedPatternFallbacks, LowerBounds lowerBounds,
        PlanningClock clock)
    {
        var stateLimit = options.MaxSearchStates == 0 ? int.MaxValue : options.MaxSearchStates;
        var diagnostics = new SearchDiagnostics
        {
            Strategy = options.SearchStrategy,
            CandidateScope = options.SearchStrategy == PlannerSearchStrategy.Structured
                ? "Initial orders; frozen per-first-SKU quality/height/pallet-potential representatives plus incumbent; one complete move/swap neighborhood; finite top families and one alignment pass; no arbitrary 2D/3D DFS. Finite adjacent-stack boundary merge (first certified layout per seed) and supported post-top consolidation. Additional real-prefix mixed-SKU equal-size pillars and continuous equal-size SKU block/column layouts; original candidates retained."
                : "Legacy adaptive discovery, recursive neighborhoods, permutation fallback and top DFS. Additional adjacent-stack boundary family is finite, first certified layout per seed, without DFS; supported post-top consolidation.",
            MaxStates = options.MaxSearchStates,
            MaxPlanningTimeMilliseconds = clock.LimitMilliseconds,
            LowerBoundArhatStackCount = lowerBounds.ArhatStacks,
            ParallelWorkers = Environment.ProcessorCount
        };
        diagnostics.CandidateScope += " Fixed full-layer reservations are immutable within each candidate; fixed-first, single-release, single-retained and all-free fallback selections (deduplicated, at most 2N+2). No fixed layer participates in top merging.";
        if (clock.IsExpired)
        {
            diagnostics.Truncated = true;
            diagnostics.TimeLimitReached = true;
            return new SearchOutcome { Diagnostics = diagnostics };
        }
        if (arhatLines.Count == 0)
        {
            diagnostics.StrategyFlowCompleted = true;
            options.SearchProgress?.Invoke(1, 1);
            return new SearchOutcome { Diagnostics = diagnostics, Best = new CandidatePlan {
                Approach = new ApproachReport { Status = options.ApproachEnabled ? ApproachStatus.Passed : ApproachStatus.NotChecked },
                Collision = new CollisionReport { Enabled = options.CollisionEnabled, Valid = true } } };
        }

        CandidatePlan? best = null;
        var frontier = new List<CandidatePlan>();
        long pathTicks = 0;
        long geometryHits = 0;
        long incumbentPruned = 0;
        var pathCollisionMemo = new ApproachCollisionMemo();
        var geometryCache = new CompletedCache<SearchEvaluation>(16L * 1024 * 1024);
        var rejectedCollision = new CollisionReport { Enabled = options.CollisionEnabled, Valid = false };
        var rejectedApproach = new ApproachReport { Status = options.ApproachEnabled ? ApproachStatus.CandidateSearchExhausted : ApproachStatus.NotChecked };
        var quantities = allocations.ToDictionary(allocation => allocation.Sku,
            allocation => allocation.ArhatQuantity, StringComparer.Ordinal);
        var eligibleChoiceSkus = arhatLines.Count(l => LayerPacker.HasFixedPattern(l.UnitsPerTier) &&
                                               !fixedPatternFallbacks.Contains(l.Sku) && quantities[l.Sku]>0);
        var choiceCount = eligibleChoiceSkus==0?1:eligibleChoiceSkus==1?2:2*eligibleChoiceSkus+2;
        var expectedStates = (int)Math.Min(stateLimit,
            (long)FactorialBound(arhatLines.Count, int.MaxValue) * choiceCount);
        var supportSkus = new HashSet<string>(arhatLines
            .Where(line => line.CanSupportIntermediatePallet &&
                           quantities[line.Sku] >= 4)
            .Select(line => line.Sku), StringComparer.Ordinal);
        var localOrders = new Queue<List<OrderLine>>();
        var queuedLocalOrders = new HashSet<string>(StringComparer.Ordinal);
        var evaluatedOrders = new HashSet<string>(StringComparer.Ordinal);
        var promisingCenters = new Dictionary<string, CandidatePlan>(StringComparer.Ordinal);
        var expandedCenters = new HashSet<string>(StringComparer.Ordinal);
        var expandedIncumbents = new HashSet<string>(StringComparer.Ordinal);
        var neighborhoodsExpanded = 0;
        var structured = options.SearchStrategy == PlannerSearchStrategy.Structured;
        var representativesFrozen = false;
        var diverse=options.DiscoveryDiversityEnabled&&arhatLines.Count>=8&&options.ApproachEnabled;
        var centerArchive=new OrderCenterArchive(arhatLines.Select(l=>l.Sku), options.QualityPolicy);
        var diversityOrders=new Queue<List<OrderLine>>();
        var laneWheel=new DiscoveryLaneWheel(); // incumbent/quality, initial, diverse, complete permutation fallback.
        var centerTurn=0;
        var generationWatch = Stopwatch.StartNew();
        var initialOrders = GenerateInitialOrders(options, arhatLines, quantities, fixedPatternFallbacks,
            lowerBounds, clock, out var subsetDpOrders, out var surrogateOrders, out var dominatedPrefixes);
        diagnostics.SubsetDpOrdersGenerated = subsetDpOrders;
        diagnostics.SurrogateOrdersScored = surrogateOrders;
        diagnostics.SubsetDpDominatedPrefixes = dominatedPrefixes;
        if (options.SearchAudit != null)
            foreach (var initial in initialOrders) options.SearchAudit("initial-order", string.Join(",", initial.Select(l => l.Sku)));
        generationWatch.Stop();
        var evaluationWatch = new Stopwatch();
        var initialIndex = 0;
        using var permutations = EnumeratePermutations(arhatLines.OrderByDescending(line => line.Height)
            .ThenBy(line => line.Sku).ToList(), clock).GetEnumerator();
        var permutationsCompleted = false;
        var pendingWork = new Queue<SearchWorkItem>();
        TopWorkScheduler topScheduler = null!;
        using var schedulerLifetime = topScheduler = new TopWorkScheduler(options, clock, pathCollisionMemo, diagnostics,
            candidate => Accept(new SearchEvaluation(null, null) { Candidates = new List<CandidatePlan> { candidate } }), () => best);

        bool TryNextOrder(out List<OrderLine> order)
        {
            while (true)
            {
                if (structured)
                {
                    if (clock.IsExpired) { order = null!; return false; }
                    if (!representativesFrozen && initialIndex < initialOrders.Count)
                        order = initialOrders[initialIndex++];
                    else if (representativesFrozen && localOrders.Count > 0)
                    { order = localOrders.Dequeue(); queuedLocalOrders.Remove(OrderKey(order)); }
                    else { order = null!; return false; }
                    if (!evaluatedOrders.Add(OrderKey(order))) continue;
                    if (representativesFrozen) diagnostics.NeighborhoodOrdersEvaluated++;
                    else diagnostics.InitialOrdersEvaluated++;
                    return true;
                }
                if(diverse)
                {
                    if(clock.IsExpired){order=null!;return false;}
                    if(localOrders.Count==0)
                    {
                        var center=centerArchive.Take(0,()=>clock.IsExpired);
                        if(center!=null){neighborhoodsExpanded++;options.SearchAudit?.Invoke("expand-quality",string.Join(",",center.Order.Select(l=>l.Sku)));
                            EnqueueLocalOrders(center.Order,supportSkus,localOrders,queuedLocalOrders,evaluatedOrders);}
                    }
                    if(diversityOrders.Count==0)
                    {
                        var mode=centerTurn++%2==0?2:1;
                        var center=centerArchive.Take(mode,()=>clock.IsExpired);
                        if(center!=null){neighborhoodsExpanded++;options.SearchAudit?.Invoke(mode==2?"expand-first-sku":"expand-height",string.Join(",",center.Order.Select(l=>l.Sku)));
                            EnqueueLocalOrders(center.Order,supportSkus,diversityOrders,queuedLocalOrders,evaluatedOrders);}
                    }
                    List<OrderLine>? chosen=null;
                    for(var attempt=0;attempt<laneWheel.Length&&chosen==null;attempt++)
                    {
                        var lane=laneWheel.Next();
                        if(lane==0&&localOrders.Count>0){chosen=localOrders.Dequeue();queuedLocalOrders.Remove(OrderKey(chosen));}
                        else if(lane==1&&initialIndex<initialOrders.Count)chosen=initialOrders[initialIndex++];
                        else if(lane==2&&diversityOrders.Count>0){chosen=diversityOrders.Dequeue();queuedLocalOrders.Remove(OrderKey(chosen));}
                        else if(lane==3&&!permutationsCompleted)
                        {if(permutations.MoveNext())chosen=permutations.Current;else permutationsCompleted=true;}
                    }
                    if(chosen==null){order=null!;return false;}
                    if(evaluatedOrders.Add(OrderKey(chosen))){order=chosen;return true;}
                    continue;
                }
                if (arhatLines.Count >= 8 && localOrders.Count == 0 && neighborhoodsExpanded < 32)
                {
                    var center = promisingCenters.Where(pair => !expandedCenters.Contains(pair.Key))
                        .Select(pair => pair.Value)
                        .OrderBy(candidate => candidate.Stacks.Count)
                        .ThenByDescending(candidate => FixedRetention.Measure(candidate.Stacks).Layers)
                        .ThenByDescending(candidate => FixedRetention.Measure(candidate.Stacks).Cartons)
                        .ThenBy(CandidatePhysicalPallets)
                        .ThenBy(candidate => candidate.Quality, Comparer<LayoutQuality>.Create((a,b) => LayoutScoring.Compare(a,b,options.QualityPolicy)))
                        .ThenBy(candidate => OrderKey(candidate.Order), StringComparer.Ordinal)
                        .FirstOrDefault();
                    if (center != null)
                    {
                        expandedCenters.Add(OrderKey(center.Order));
                        neighborhoodsExpanded++;
                        options.SearchAudit?.Invoke("expand-center", string.Join(",", center.Order.Select(l => l.Sku)));
                        EnqueueLocalOrders(center.Order, supportSkus, localOrders, queuedLocalOrders, evaluatedOrders);
                    }
                }
                if (localOrders.Count > 0)
                {
                    order = localOrders.Dequeue();
                    queuedLocalOrders.Remove(OrderKey(order));
                }
                else if (initialIndex < initialOrders.Count)
                {
                    order = initialOrders[initialIndex++];
                }
                else if (!permutationsCompleted && permutations.MoveNext())
                {
                    order = permutations.Current;
                }
                else
                {
                    permutationsCompleted = true;
                    order = null!;
                    return false;
                }
                if (evaluatedOrders.Add(OrderKey(order))) return true;
            }
        }

        bool TryNextWork(out SearchWorkItem work)
        {
            while (pendingWork.Count == 0)
            {
                if (!TryNextOrder(out var order)) { work = null!; return false; }
                foreach (var fixedSkus in FixedLayerChoices(order, quantities, fixedPatternFallbacks))
                    pendingWork.Enqueue(new SearchWorkItem(order, fixedSkus));
            }
            work = pendingWork.Dequeue();
            return true;
        }

        bool TryNextWorkTimed(out SearchWorkItem work)
        {
            generationWatch.Start();
            var found = TryNextWork(out work);
            generationWatch.Stop();
            return found;
        }

        SearchEvaluation Evaluate(SearchWorkItem work)
        {
            options.SearchAudit?.Invoke("outer-evaluate", string.Join(",", work.Order.Select(l => l.Sku)));
            if (options.ApproachEnabled)
            {
                var watch = Stopwatch.StartNew();
                var incumbentStacks = best?.Stacks.Count ?? int.MaxValue;
                var incumbentPhysical = best == null ? int.MaxValue : CandidatePhysicalPallets(best);
                var key = string.Join("|", work.Order.Select(l => $"{l.Length},{l.Width},{l.Height},{l.Weight},{l.UnitsPerTier},{quantities[l.Sku]},{l.CanSupportIntermediatePallet},{work.FixedSkus.Contains(l.Sku)},{fixedPatternFallbacks.Contains(l.Sku)}"));
                var incumbentRetention = best == null ? new FixedRetention(0,0) : FixedRetention.Measure(best.Stacks);
                key += $"|bound:{incumbentStacks},{incumbentRetention},{incumbentPhysical}";
                var evaluated = geometryCache.Get(key, () => EvaluateExecutable(work, options, quantities,
                    fixedPatternFallbacks, clock, pathCollisionMemo, incumbentStacks, incumbentPhysical, incumbentRetention,
                    lowerBounds.ArhatStacks, count => System.Threading.Interlocked.Add(ref incumbentPruned, count)),
                    e => e.Candidates.Concat(e.Deferred).Concat(e.Boundaries.Select(b => b.Parent)).Sum(c => 1024L + c.Stacks.Sum(s => s.Layers.Sum(l => l.Boxes.Count * 512L))),
                    () => !clock.IsExpired, out var cacheHit);
                if (!cacheHit)
                {
                    System.Threading.Interlocked.Add(ref pathTicks, watch.ElapsedMilliseconds);
                    return evaluated; // The creating work already has the correct SKU identities; no full-plan clone/remap.
                }
                System.Threading.Interlocked.Increment(ref geometryHits);
                var mapped = new SearchEvaluation(null, null) { RejectedApproach = evaluated.RejectedApproach };
                foreach (var original in evaluated.Candidates)
                {
                    var skuMap = original.Order.Select((l, i) => (l.Sku, To: work.Order[i].Sku)).ToDictionary(x => x.Sku, x => x.To);
                    var stacks = original.Stacks.Select(TopLayerMerger.CloneStack).ToList();
                    foreach (var b in stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) b.Sku = skuMap[b.Sku];
                    mapped.Candidates.Add(new CandidatePlan { Order = work.Order, Stacks = stacks,
                        Approach = original.Approach, Collision = original.Collision, AddedPallets = original.AddedPallets,
                        SavedPallets = original.SavedPallets, MergeMilliseconds = original.MergeMilliseconds,
                        ValidationMilliseconds = original.ValidationMilliseconds, Warnings = original.Warnings,
                        Quality = LayoutScoring.Measure(stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) });
                }
                foreach (var boundary in evaluated.Boundaries)
                {
                    var original = boundary.Parent;
                    var skuMap = original.Order.Select((l, i) => (l.Sku, To: work.Order[i].Sku)).ToDictionary(x => x.Sku, x => x.To);
                    var stacks = original.Stacks.Select(TopLayerMerger.CloneStack).ToList();
                    foreach (var b in stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) b.Sku = skuMap[b.Sku];
                    mapped.Boundaries.Add(new BoundarySeed { Target = boundary.Target, Parent = new CandidatePlan {
                        Order = work.Order, Stacks = stacks, AddedPallets = original.AddedPallets, SavedPallets = original.SavedPallets } });
                }
                foreach (var original in evaluated.Deferred)
                {
                    var skuMap = original.Order.Select((l, i) => (l.Sku, To: work.Order[i].Sku)).ToDictionary(x => x.Sku, x => x.To);
                    var stacks = original.Stacks.Select(TopLayerMerger.CloneStack).ToList();
                    foreach (var b in stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) b.Sku = skuMap[b.Sku];
                    mapped.Deferred.Add(new CandidatePlan { Order = work.Order, Stacks = stacks, Approach = original.Approach,
                        AddedPallets = original.AddedPallets, Quality = LayoutScoring.Measure(stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) });
                }
                System.Threading.Interlocked.Add(ref pathTicks, watch.ElapsedMilliseconds);
                return mapped;
            }
            var physicalCutoff = int.MaxValue; // Historical path: do not prune retained fixed layers by the old pallet-only bound.
            var candidate = BuildArhatCandidate(options.Pallet, options.ArhatCartonGap, work.Order, quantities,
                fixedPatternFallbacks, work.FixedSkus, physicalCutoff, clock);
            if (candidate == null || !options.CollisionEnabled)
            {
                if (candidate != null) candidate.Collision = new CollisionReport { Enabled = false, Valid = true };
                return new SearchEvaluation(candidate, null);
            }

            AssignArhatSequences(candidate.Stacks, work.Order, candidate.FixedLayers);
            candidate.Collision = CollisionChecker.Check(
                candidate.Stacks.SelectMany(stack => stack.Layers).SelectMany(layer => layer.Boxes),
                options.Gripper!, () => clock.IsExpired);
            return candidate.Collision.Valid
                ? new SearchEvaluation(candidate, null)
                : new SearchEvaluation(null, candidate.Collision);
        }

        bool Accept(SearchEvaluation evaluation)
        {
            if (evaluation.RejectedApproach != null) rejectedApproach = evaluation.RejectedApproach;
            if (evaluation.RejectedCollision != null &&
                (rejectedCollision.Conflicts.Count == 0 ||
                 evaluation.RejectedCollision.Conflicts.Count < rejectedCollision.Conflicts.Count))
                rejectedCollision = evaluation.RejectedCollision;
            if (options.ApproachEnabled)
            {
                var previous = best;
                foreach (var boundary in evaluation.Boundaries) topScheduler.AddBoundary(boundary);
                foreach (var candidate in evaluation.Candidates)
                {
                    AuditCandidate(options, "final-entry", candidate);
                    ObserveHeight(diagnostics, candidate, clock.ElapsedMilliseconds);
                    if (diagnostics.FirstExecutableMilliseconds == 0) diagnostics.FirstExecutableMilliseconds = Math.Max(1, clock.ElapsedMilliseconds);
                    if (candidate.SavedPallets > 0 && diagnostics.FirstTopSavingMilliseconds == 0)
                        diagnostics.FirstTopSavingMilliseconds = Math.Max(1, clock.ElapsedMilliseconds);
                    if (structured && !representativesFrozen) centerArchive.Observe(candidate, () => clock.IsExpired);
                    if (!structured && arhatLines.Count >= 8)
                    {
                        if(diverse)centerArchive.Observe(candidate,()=>clock.IsExpired);
                        else
                        {
                        var orderKey = OrderKey(candidate.Order);
                        if (!promisingCenters.TryGetValue(orderKey, out var center) ||
                            CompareCost(candidate, center) < 0 || CompareCost(candidate, center) == 0 &&
                            LayoutScoring.Compare(candidate.Quality, center.Quality, options.QualityPolicy) < 0)
                            promisingCenters[orderKey] = candidate;
                        }
                    }
                    if (best != null && CompareCost(candidate, best) > 0) continue;
                    if (best == null || CompareCost(candidate, best) < 0) frontier.Clear();
                    best = SelectHeightWindow(frontier, candidate, options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0, options.QualityPolicy);
                }
                foreach (var candidate in evaluation.Deferred)
                {
                    if(structured ? !representativesFrozen : diverse)centerArchive.Observe(candidate,()=>clock.IsExpired);
                    options.DeferredAudit?.Invoke(candidate);
                    topScheduler.Add(candidate);
                }
                if (best != previous)
                {
                    diagnostics.LastImprovementMilliseconds = clock.ElapsedMilliseconds;
                    // Top-only improvements must feed the same neighborhood search as outer improvements.
                    // Previously this depended on the unrelated outer batch's 'improved' flag.
                    if (!structured && best != null && QueueIncumbentNeighborhood(best.Order, supportSkus, localOrders,
                            queuedLocalOrders, evaluatedOrders, expandedIncumbents))
                        options.SearchAudit?.Invoke("expand-incumbent", string.Join(",", best.Order.Select(l => l.Sku)));
                }
                return best != previous;
            }
            if (evaluation.Candidate == null || best != null && Compare(evaluation.Candidate, best) >= 0) return false;
            best = evaluation.Candidate;
            if (structured && !representativesFrozen) centerArchive.Observe(best, () => clock.IsExpired);
            return true;
        }

        // Structured discovery has an evaluation barrier: representatives cannot be frozen
        // while the last initial batch (or its top catalogs) still has unobserved results.
        void RunStructuredPhase()
        {
            while (!clock.IsExpired && diagnostics.StatesEvaluated < stateLimit)
            {
                var capacity = Math.Min(best == null ? 1 : Math.Max(8, Environment.ProcessorCount * 2),
                    stateLimit - diagnostics.StatesEvaluated);
                var batch = new List<SearchWorkItem>(capacity);
                while (batch.Count < capacity && TryNextWorkTimed(out var next)) batch.Add(next);
                if (batch.Count == 0) break;
                var values = new SearchEvaluation[batch.Count];
                evaluationWatch.Start();
                Parallel.For(0, batch.Count, new ParallelOptions { MaxDegreeOfParallelism = Environment.ProcessorCount },
                    i => values[i] = clock.IsExpired ? new SearchEvaluation(null, null) : Evaluate(batch[i]));
                evaluationWatch.Stop();
                diagnostics.StatesEvaluated += batch.Count;
                foreach (var value in values) Accept(value);
                // Structured phases have deterministic barriers. Do not let a wall-clock
                // top slice change which later initial/neighborhood orders receive evaluation.
                options.SearchProgress?.Invoke(diagnostics.StatesEvaluated, expectedStates);
                options.PlanningProgress?.Invoke(representativesFrozen ? "冻结邻域顺序评估" : "初始顺序评估",
                    diagnostics.StatesEvaluated, expectedStates);
            }
            while (!clock.IsExpired && topScheduler.Pending > 0) topScheduler.Pump(40);
        }

        options.SearchProgress?.Invoke(0, expectedStates);
        options.PlanningProgress?.Invoke("垛型与路径", 0, expectedStates);
        // 只串行求一个可执行保底解；随后用小批次并行。这样既尽早得到剪枝上界，
        // 又不会让前16个重路径状态串行占满整段时限。
        var warmupLimit = Math.Min(stateLimit,
            options.ApproachEnabled ? 1 : Math.Max(1, Environment.ProcessorCount));
        if (structured)
        {
            expectedStates = Math.Min(stateLimit, initialOrders.Count * choiceCount);
            RunStructuredPhase();
            if (!clock.IsExpired && initialIndex == initialOrders.Count && pendingWork.Count == 0 && topScheduler.Pending == 0)
            {
                var representatives = centerArchive.FreezeByFirstSku(() => clock.IsExpired).Select(c => c.Order).ToList();
                if (best != null && !representatives.Any(o => OrderKey(o) == OrderKey(best.Order))) representatives.Add(best.Order);
                diagnostics.FrozenOrderRepresentatives = representatives.Count;
                foreach (var order in representatives)
                {
                    if (clock.IsExpired) break;
                    options.SearchAudit?.Invoke("structured-frozen-center", string.Join(",", order.Select(l => l.Sku)));
                    EnqueueLocalOrders(order, supportSkus, localOrders, queuedLocalOrders, evaluatedOrders);
                    neighborhoodsExpanded++;
                }
                representativesFrozen = !clock.IsExpired;
                expectedStates = (int)Math.Min(stateLimit, (long)diagnostics.StatesEvaluated + localOrders.Count * (long)choiceCount);
                if (representativesFrozen) RunStructuredPhase();
            }
        }
        while (!structured && diagnostics.StatesEvaluated < warmupLimit && TryNextWorkTimed(out var work))
        {
            if (clock.IsExpired)
            {
                diagnostics.Truncated = true;
                diagnostics.TimeLimitReached = true;
                break;
            }
            diagnostics.StatesEvaluated++;
            evaluationWatch.Start();
            var evaluation = Evaluate(work);
            evaluationWatch.Stop();
            if (Accept(evaluation) && best != null && !options.ApproachEnabled)
                EnqueueLocalOrders(best.Order, supportSkus, localOrders, queuedLocalOrders, evaluatedOrders);
            topScheduler.Pump(30);
            options.SearchProgress?.Invoke(diagnostics.StatesEvaluated, expectedStates);
            options.PlanningProgress?.Invoke("垛型与路径", diagnostics.StatesEvaluated, expectedStates);
        }

        // 小批次让新 incumbent 每几十个状态即可反馈给下一批，避免256个状态按旧上界做完昂贵路径。
        var batchSize = options.ApproachEnabled
            ? Math.Max(8, Environment.ProcessorCount * 2)
            : Math.Max(32, Environment.ProcessorCount * 16);
        while (!structured && !diagnostics.TimeLimitReached && diagnostics.StatesEvaluated < stateLimit)
        {
            var batch = new List<SearchWorkItem>(Math.Min(batchSize,
                stateLimit - diagnostics.StatesEvaluated));
            while (batch.Count < batch.Capacity && TryNextWorkTimed(out var work)) batch.Add(work);
            if (batch.Count == 0) break;

            var evaluations = new SearchEvaluation[batch.Count];
            var batchWatch = Stopwatch.StartNew();
            evaluationWatch.Start();
            Parallel.For(0, batch.Count, new ParallelOptions { MaxDegreeOfParallelism = Environment.ProcessorCount },
                index => evaluations[index] = clock.IsExpired
                    ? new SearchEvaluation(null, null)
                    : Evaluate(batch[index]));
            evaluationWatch.Stop();
            diagnostics.StatesEvaluated += batch.Count;
            var improved = false;
            foreach (var evaluation in evaluations) improved |= Accept(evaluation);
            topScheduler.Pump((int)Math.Min(1000, Math.Max(40, batchWatch.ElapsedMilliseconds)));
            if (improved && best != null && !options.ApproachEnabled)
                EnqueueLocalOrders(best.Order, supportSkus, localOrders, queuedLocalOrders, evaluatedOrders);
            options.SearchProgress?.Invoke(diagnostics.StatesEvaluated, expectedStates);
            options.PlanningProgress?.Invoke("垛型与路径", diagnostics.StatesEvaluated, expectedStates);
            if (!clock.IsExpired) continue;
            diagnostics.Truncated = true;
            diagnostics.TimeLimitReached = true;
        }
        while (!clock.IsExpired && topScheduler.Pending > 0) topScheduler.Pump(40);

        var completed = (structured ? representativesFrozen && initialIndex == initialOrders.Count : permutationsCompleted) &&
            localOrders.Count == 0 && diversityOrders.Count==0 && pendingWork.Count == 0 && topScheduler.Pending == 0;
        diagnostics.TimeLimitReached |= clock.IsExpired;
        diagnostics.Truncated |= clock.IsExpired;
        diagnostics.Truncated |= !completed;
        diagnostics.StrategyFlowCompleted = completed && !clock.IsExpired;
        diagnostics.StateLimitReached = !completed && diagnostics.StatesEvaluated >= stateLimit && !clock.IsExpired;
        diagnostics.OrderGenerationMilliseconds = generationWatch.ElapsedMilliseconds;
        diagnostics.CandidateEvaluationMilliseconds = evaluationWatch.ElapsedMilliseconds;
        diagnostics.ApproachPlanningMilliseconds = pathTicks;
        diagnostics.GeometryCacheHits = geometryHits;
        diagnostics.PathCollisionCacheHits = pathCollisionMemo.Hits;
        diagnostics.PathCollisionCacheMisses = pathCollisionMemo.Misses;
        diagnostics.PathCollisionCacheResets = pathCollisionMemo.Resets;
        diagnostics.PathMatricesBuilt = pathCollisionMemo.MatrixBuilds;
        diagnostics.PathActualPairChecks = pathCollisionMemo.ActualPairChecks;
        diagnostics.PathCacheEvictions = pathCollisionMemo.Evictions;
        diagnostics.PathCacheBytes = pathCollisionMemo.MatrixBytes;
        diagnostics.PendingTopJobs = topScheduler.Pending;
        diagnostics.CandidatesPrunedByIncumbent = incumbentPruned;
        diagnostics.SkuNeighborhoodsExpanded = neighborhoodsExpanded;
        diagnostics.BestArhatStackCount = best?.Stacks.Count ?? 0;
        diagnostics.ArhatStackOptimalityProven = best != null && best.Stacks.Count == lowerBounds.ArhatStacks;
        if (diagnostics.StatesEvaluated < warmupLimit || diagnostics.StatesEvaluated % batchSize != 0)
            options.SearchProgress?.Invoke(diagnostics.StatesEvaluated, completed ? diagnostics.StatesEvaluated : expectedStates);
        options.PlanningProgress?.Invoke("垛型与路径", diagnostics.StatesEvaluated,
            completed ? diagnostics.StatesEvaluated : expectedStates);
        return new SearchOutcome { Diagnostics = diagnostics, Best = best, Collision = rejectedCollision, Approach = rejectedApproach };

    }

    private static void AssignHalfPalletSequences(HalfPalletPlan plan, bool usesFixedPattern)
    {
        var sequence = 0;
        foreach (var layer in plan.Layers.OrderBy(l => l.LayerIndex))
        foreach (var box in usesFixedPattern
                     ? (IReadOnlyList<BoxPlacement>)layer.Boxes
                     : OriginFirst(layer.Boxes))
            box.Sequence = ++sequence;
    }

    private static CandidatePlan? BuildArhatCandidate(PalletSpecification pallet, int cartonGap,
        List<OrderLine> order,
        IReadOnlyDictionary<string, int> quantities, ISet<string> fixedPatternFallbacks, ISet<string> fixedLayerSkus,
        int maxPhysicalPallets, PlanningClock clock, int layerCapacity = int.MaxValue, bool mixedPillars = false)
    {
        var tokens = new List<BoxToken>();
        foreach (var line in order)
        {
            if (clock.IsExpired) return null;
            var count = quantities[line.Sku];
            for (var i = 0; i < count; i++) tokens.Add(new BoxToken(line, i));
        }
        var stacks = new List<ArhatStackPlan>();
        var fixedLayers = new HashSet<LayerPlan>();
        var fixedLayerCount = 0;
        var reserved = FixedPatternPolicy.Reservations(tokens, fixedPatternFallbacks, () => clock.IsExpired)
            .Where(b => fixedLayerSkus.Contains(b.Tokens[0].Line.Sku)).ToDictionary(b => b.Start);
        var cursor = 0;
        var stackNo = 0;
        var physicalPallets = 0;
        while (cursor < tokens.Count)
        {
            if (clock.IsExpired) return null;
            if (++physicalPallets > maxPhysicalPallets) return null;
            var stack = new ArhatStackPlan { StackId = $"AR-{++stackNo:000}" };
            var baseZ = 0;
            var layerIndex = 0;
            while (cursor < tokens.Count)
            {
                if (clock.IsExpired) return null;
                var packer = new LayerPacker(pallet.Length, pallet.Width, cartonGap);
                var selected = new List<BoxToken>();
                var scan = cursor;
                var usedFixedPattern = false;
                if (reserved.TryGetValue(cursor, out var fixedBlock))
                {
                    if (!packer.TryPlaceFixed(fixedBlock.Tokens, layerIndex)) return null;
                    selected.AddRange(fixedBlock.Tokens);
                    scan += fixedBlock.Count;
                    usedFixedPattern = true;
                    fixedLayerCount++;
                }
                else
                {
                    while (scan < tokens.Count && selected.Count < layerCapacity)
                    {
                        if (clock.IsExpired) return null;
                        if (reserved.ContainsKey(scan)) break; // Do not consume the head of a protected next layer.
                        var token = tokens[scan];
                        if (!packer.TryPlace(token)) break;
                        selected.Add(tokens[scan]);
                        scan++;
                    }
                }
                if (selected.Count == 0) return null;

                var layerHeight = selected.Max(t => t.Line.Height);
                if (baseZ + layerHeight > pallet.MaxStackHeight)
                {
                    if (stack.Layers.Count == 0) return null;
                    break;
                }

                var remainingAfterLayer = scan < tokens.Count;
                var lastSku = selected[selected.Count - 1].Line.Sku;
                var lastSkuBoxes = selected.Where(t => t.Line.Sku == lastSku).ToList();
                var fullLayerSupport = usedFixedPattern && selected.All(t => t.Line.CanSupportIntermediatePallet);
                var supportSku = !fullLayerSupport && remainingAfterLayer && lastSkuBoxes.Count >= 4 &&
                                 lastSkuBoxes[0].Line.CanSupportIntermediatePallet &&
                                 lastSkuBoxes[0].Line.Height == layerHeight
                    ? lastSku
                    : null;

                var hasPlate = false;
                if (remainingAfterLayer && (fullLayerSupport || !usedFixedPattern && (supportSku != null || mixedPillars)) &&
                    baseZ + layerHeight + pallet.IntermediatePalletHeight + tokens[scan].Line.Height <= pallet.MaxStackHeight)
                {
                    if (fullLayerSupport)
                    {
                        hasPlate = true;
                    }
                    else
                    {
                        var repacked = SupportPillars.TryPack(pallet, cartonGap, selected, mixedPillars, () => clock.IsExpired);
                        if (repacked != null)
                        {
                            packer = repacked;
                            hasPlate = true;
                        }
                    }
                }
                if (!usedFixedPattern && !hasPlate && remainingAfterLayer && TryBacktrackLayerForPlate(
                        pallet, cartonGap, tokens, cursor, scan, baseZ,
                        out var backtrackedPacker, out var backtrackedTokens, out var backtrackedScan,
                        out var backtrackedHeight, clock, mixedPillars))
                {
                    packer = backtrackedPacker;
                    selected = backtrackedTokens;
                    scan = backtrackedScan;
                    layerHeight = backtrackedHeight;
                    usedFixedPattern = false;
                    fullLayerSupport = false;
                    hasPlate = true;
                }
                if (!hasPlate && !usedFixedPattern) packer.Center();

                var layer = ToLayer(packer.Placed, stack.StackId, StationKind.Arhat,
                    layerIndex++, baseZ, hasPlate, fullLayerSupport, usedFixedPattern);
                if (usedFixedPattern) layer.FixedPatternBlockId = fixedBlock!.Id;
                if (usedFixedPattern) fixedLayers.Add(layer);
                stack.Layers.Add(layer);
                baseZ += layerHeight;
                cursor = scan;

                if (hasPlate)
                {
                    if (++physicalPallets > maxPhysicalPallets) return null;
                    stack.Layers.Add(new LayerPlan
                    {
                        LayerIndex = layerIndex++,
                        Kind = LayerKind.IntermediatePallet,
                        BaseZ = baseZ,
                        Height = pallet.IntermediatePalletHeight
                    });
                    baseZ += pallet.IntermediatePalletHeight;
                }
                else if (cursor < tokens.Count) break;
            }
            stack.TotalHeight = baseZ;
            var volume = stack.Layers.SelectMany(l => l.Boxes)
                .Sum(b => (double)b.Length * b.Width * b.Height);
            stack.VolumeUtilization = stack.TotalHeight == 0 ? 0 :
                volume / ((double)pallet.Length * pallet.Width * stack.TotalHeight);
            stacks.Add(stack);
        }

        ConsolidateAdjacentStacks(pallet, cartonGap, stacks, order, mixedPillars, () => clock.IsExpired);
        AssignArhatSequences(stacks, order, fixedLayers);
        return new CandidatePlan
        {
            Order = order, Stacks = stacks, Collision = new CollisionReport(), FixedLayerCount = fixedLayerCount,
            FixedLayers = fixedLayers
        };
    }

    private static IEnumerable<HashSet<string>> FixedLayerChoices(IEnumerable<OrderLine> order,
        IReadOnlyDictionary<string, int> quantities, ISet<string> fixedPatternFallbacks)
    {
        var ordered = order.ToList();
        var eligible = new HashSet<string>(FixedPatternPolicy.Reservations(
            FixedPatternPolicy.Tokens(ordered, quantities), fixedPatternFallbacks, () => false)
            .Select(b => b.Tokens[0].Line.Sku), StringComparer.Ordinal);
        // Fixed-first plus finite, explicit fallback selections. Never enumerate a power set.
        var seen = new HashSet<string>(StringComparer.Ordinal);
        var variants = new List<HashSet<string>> { eligible };
        if (eligible.Count > 1)
            foreach (var sku in ordered.Select(l=>l.Sku).Where(eligible.Contains))
            {
                variants.Add(new HashSet<string>(eligible.Where(s=>s!=sku),StringComparer.Ordinal));
                variants.Add(new HashSet<string>(new[]{sku},StringComparer.Ordinal));
            }
        variants.Add(new HashSet<string>(StringComparer.Ordinal));
        foreach (var variant in variants)
            if (seen.Add(string.Join("|",variant.OrderBy(s=>s,StringComparer.Ordinal).Select(s=>s.Length+":"+s)))) yield return variant;
    }

    private static LayerPacker? TryPackWithPillars(PalletSpecification pallet, int cartonGap,
        List<BoxToken> selected, string supportSku)
    {
        var pillars = selected.Where(t => t.Line.Sku == supportSku).Take(4).ToList();
        var others = selected.Except(pillars).ToList();
        var packer = new LayerPacker(pallet.Length, pallet.Width, cartonGap);
        if (!packer.TryPlacePillars(pillars)) return null;
        return others.All(packer.TryPlace) ? packer : null;
    }

    private static bool TryBacktrackLayerForPlate(PalletSpecification pallet, int cartonGap,
        IReadOnlyList<BoxToken> tokens,
        int cursor, int scan, int baseZ, out LayerPacker packer, out List<BoxToken> selected,
        out int nextCursor, out int layerHeight, PlanningClock clock, bool mixedPillars = false)
    {
        for (var end = scan - 1; end >= cursor + 4; end--)
        {
            if (clock.IsExpired) break;
            var prefix = tokens.Skip(cursor).Take(end - cursor).ToList();
            var supportSku = prefix[prefix.Count - 1].Line.Sku;
            var support = prefix.Where(t => t.Line.Sku == supportSku).ToList();
            var height = prefix.Max(t => t.Line.Height);
            if (!mixedPillars && (support.Count < 4 || !support[0].Line.CanSupportIntermediatePallet || support[0].Line.Height != height))
                continue;
            if (baseZ + height + pallet.IntermediatePalletHeight + tokens[end].Line.Height > pallet.MaxStackHeight)
                continue;
            var repacked = SupportPillars.TryPack(pallet, cartonGap, prefix, mixedPillars, () => clock.IsExpired);
            if (repacked == null) continue;
            packer = repacked;
            selected = prefix;
            nextCursor = end;
            layerHeight = height;
            return true;
        }
        packer = null!;
        selected = null!;
        nextCursor = scan;
        layerHeight = 0;
        return false;
    }

    private static void ConsolidateAdjacentStacks(PalletSpecification pallet, int cartonGap,
        List<ArhatStackPlan> stacks,
        IReadOnlyList<OrderLine> order, bool mixedPillars = false, Func<bool>? stop = null)
    {
        for (var index = 0; index + 1 < stacks.Count;)
        {
            var lower = stacks[index];
            var upper = stacks[index + 1];
            if (lower.TotalHeight + pallet.IntermediatePalletHeight + upper.TotalHeight > pallet.MaxStackHeight ||
                !TryPrepareTopForPallet(pallet, cartonGap, lower, order, mixedPillars, stop))
            {
                index++;
                continue;
            }

            var plateBase = lower.TotalHeight;
            var nextLayer = lower.Layers.Count;
            lower.Layers.Add(new LayerPlan
            {
                LayerIndex = nextLayer++, Kind = LayerKind.IntermediatePallet,
                BaseZ = plateBase, Height = pallet.IntermediatePalletHeight
            });
            var offset = plateBase + pallet.IntermediatePalletHeight;
            foreach (var layer in upper.Layers)
            {
                layer.BaseZ += offset;
                layer.LayerIndex = nextLayer++;
                foreach (var box in layer.Boxes)
                {
                    box.PalletId = lower.StackId;
                    box.LayerIndex = layer.LayerIndex;
                    box.Z += offset;
                }
                lower.Layers.Add(layer);
            }
            lower.TotalHeight += pallet.IntermediatePalletHeight + upper.TotalHeight;
            var volume = lower.Layers.SelectMany(l => l.Boxes).Sum(b => (double)b.Length * b.Width * b.Height);
            lower.VolumeUtilization = volume / ((double)pallet.Length * pallet.Width * lower.TotalHeight);
            stacks.RemoveAt(index + 1);
        }
        for (var i = 0; i < stacks.Count; i++)
        {
            var id = $"AR-{i + 1:000}";
            stacks[i].StackId = id;
            foreach (var box in stacks[i].Layers.SelectMany(layer => layer.Boxes)) box.PalletId = id;
        }
    }

    private static bool TryPrepareTopForPallet(PalletSpecification pallet, int cartonGap, ArhatStackPlan stack,
        IReadOnlyList<OrderLine> order, bool mixedPillars = true, Func<bool>? stop = null)
    {
        var top = stack.Layers.LastOrDefault();
        if (top == null || top.Kind != LayerKind.Cartons || top.HasIntermediatePalletAbove || top.IsTopMerged) return false;
        if (top.FullLayerSupport)
        {
            top.HasIntermediatePalletAbove = true;
            return true;
        }
        if (top.IsFixedPattern) return false; // An unstackable fixed layer may finish a stack; never turn it into pillars here.

        var supportLine = order.LastOrDefault(line => top.Boxes.Any(box => box.Sku == line.Sku));
        if (supportLine == null || !mixedPillars && (!supportLine.CanSupportIntermediatePallet || supportLine.Height != top.Height ||
            top.Boxes.Count(box => box.Sku == supportLine.Sku) < 4)) return false;
        var tokens = new List<BoxToken>();
        foreach (var line in order)
            for (var i = 0; i < top.Boxes.Count(box => box.Sku == line.Sku); i++)
                tokens.Add(new BoxToken(line, i));
        var repacked = SupportPillars.TryPack(pallet, cartonGap, tokens, mixedPillars, stop ?? (() => false));
        if (repacked == null) return false;
        var replacement = ToLayer(repacked.Placed, stack.StackId, StationKind.Arhat,
            top.LayerIndex, top.BaseZ, true);
        stack.Layers[stack.Layers.Count - 1] = replacement;
        return true;
    }

    private static LayerPlan ToLayer(IReadOnlyList<PackedToken> packed, string palletId, StationKind station,
        int layerIndex, int baseZ, bool hasPlate, bool fullLayerSupport = false, bool isFixedPattern = false)
    {
        var height = packed.Max(p => p.Token.Line.Height);
        var layer = new LayerPlan
        {
            LayerIndex = layerIndex,
            Kind = LayerKind.Cartons,
            BaseZ = baseZ,
            Height = height,
            HasIntermediatePalletAbove = hasPlate,
            IsFixedPattern = isFixedPattern,
            FullLayerSupport = fullLayerSupport
        };
        foreach (var p in packed)
        {
            layer.Boxes.Add(new BoxPlacement
            {
                Sku = p.Token.Line.Sku,
                PalletId = palletId,
                Station = station,
                LayerIndex = layerIndex,
                X = p.Rect.X + p.Rect.Width / 2,
                Y = p.Rect.Y + p.Rect.Height / 2,
                Z = baseZ + p.Token.Line.Height,
                Length = p.Rect.Width,
                Width = p.Rect.Height,
                Height = p.Token.Line.Height,
                Orientation = p.Orientation + 1,
                Weight = p.Token.Line.Weight,
                SupportColumn = p.SupportColumn
            });
        }
        return layer;
    }

    private static HashSet<string> FindFixedPatternFallbacks(PalletSpecification pallet,
        IReadOnlyList<OrderLine> lines)
    {
        var result = new HashSet<string>(StringComparer.Ordinal);
        foreach (var line in lines.Where(l => LayerPacker.HasFixedPattern(l.UnitsPerTier)))
        {
            var tokens = Enumerable.Range(0, line.UnitsPerTier).Select(i => new BoxToken(line, i)).ToList();
            for (var layerIndex = 0; layerIndex < 2; layerIndex++)
            {
                var packer = new LayerPacker(pallet.Length, pallet.Width);
                if (packer.TryPlaceFixed(tokens, layerIndex)) continue;
                result.Add(line.Sku);
                break;
            }
        }
        return result;
    }

    private static bool IsFullySupported(LayerPlan upper, LayerPlan lower)
    {
        foreach (var box in upper.Boxes)
        {
            var left = box.X - box.Length / 2;
            var top = box.Y - box.Width / 2;
            long supportedArea = 0;
            foreach (var support in lower.Boxes)
            {
                var supportLeft = support.X - support.Length / 2;
                var supportTop = support.Y - support.Width / 2;
                var overlapWidth = Math.Max(0, Math.Min(left + box.Length, supportLeft + support.Length) -
                                                Math.Max(left, supportLeft));
                var overlapHeight = Math.Max(0, Math.Min(top + box.Width, supportTop + support.Width) -
                                                 Math.Max(top, supportTop));
                supportedArea += (long)overlapWidth * overlapHeight;
            }
            if (supportedArea != (long)box.Length * box.Width) return false;
        }
        return true;
    }

    private static IReadOnlyList<BoxPlacement> OriginFirst(IEnumerable<BoxPlacement> boxes) =>
        boxes.OrderBy(b => (long)b.X * b.X + (long)b.Y * b.Y).ThenBy(b => b.Y).ThenBy(b => b.X).ToList();

    private void ApplyTopLayerMerges(CandidatePlan candidate, OrderPlanResult result, PlanningClock clock)
    {
        if (!options.TopLayerMergeEnabled) return;
        var ranks = candidate.Order.Select((line, index) => new { line.Sku, index })
            .ToDictionary(item => item.Sku, item => item.index, StringComparer.Ordinal);
        var backups = new Dictionary<string, ArhatStackPlan>(StringComparer.Ordinal);

        for (var index = 0; index < result.ArhatStacks.Count; index++)
        {
            var stack = result.ArhatStacks[index];
            var backup = TopLayerMerger.CloneStack(stack);
            var status = TopLayerMerger.TryMerge(stack, options.Pallet, options.ArhatCartonGap,
                options.TopMergeMinSupportRatio, ranks, () => clock.IsExpired,
                refine: options.TopQualityEnabled, exhaustive: options.TopQualityEnabled);
            if (status == TopMergeStatus.Merged)
            {
                backups[stack.StackId] = backup;
                continue;
            }
            if (status == TopMergeStatus.NotFeasible)
                result.Warnings.Add(new PlanIssue
                {
                    Code = "TopMergeNotFeasible",
                    Location = stack.StackId,
                    Message = $"{stack.StackId} 顶部两个纸箱层无法在约束内合并，已保留原中间托盘"
                });
            if (status == TopMergeStatus.TimeLimitReached)
            {
                foreach (var saved in backups)
                {
                    var savedIndex = result.ArhatStacks.FindIndex(item => item.StackId == saved.Key);
                    if (savedIndex >= 0) result.ArhatStacks[savedIndex] = saved.Value;
                }
                result.Warnings.Add(new PlanIssue
                {
                    Code = "TopMergeTimeLimitReached",
                    Location = stack.StackId,
                    Message = $"{stack.StackId} 顶部合并达到整单时间上限，已保留原二维方案"
                });
                result.Search.TimeLimitReached = true;
                result.Search.Truncated = true;
                result.Collision = candidate.Collision;
                return;
            }
        }

        if (backups.Count == 0) return;
        AssignArhatSequences(result.ArhatStacks, candidate.Order, candidate.FixedLayers);
        if (!options.CollisionEnabled || options.Gripper == null) return;

        var collision = CollisionChecker.Check(result.ArhatStacks.SelectMany(stack => stack.Layers)
            .SelectMany(layer => layer.Boxes), options.Gripper, () => clock.IsExpired);
        if (clock.IsExpired)
        {
            foreach (var saved in backups)
            {
                var savedIndex = result.ArhatStacks.FindIndex(item => item.StackId == saved.Key);
                if (savedIndex >= 0) result.ArhatStacks[savedIndex] = saved.Value;
            }
            result.Warnings.Add(new PlanIssue
            {
                Code = "TopMergeTimeLimitReached",
                Message = "顶部合并避碰验证达到整单时间上限，已保留原二维方案"
            });
            result.Search.TimeLimitReached = true;
            result.Search.Truncated = true;
            result.Collision = candidate.Collision;
            return;
        }
        var rejected = collision.Conflicts.Select(conflict => conflict.PalletId).Distinct(StringComparer.Ordinal)
            .Where(backups.ContainsKey).ToList();
        foreach (var stackId in rejected)
        {
            var index = result.ArhatStacks.FindIndex(stack => stack.StackId == stackId);
            if (index >= 0) result.ArhatStacks[index] = backups[stackId];
            result.Warnings.Add(new PlanIssue
            {
                Code = "TopMergeNotFeasible",
                Location = stackId,
                Message = $"{stackId} 顶部合并未通过夹具避碰检查，已回退原二维方案"
            });
        }
        if (rejected.Count > 0)
        {
            AssignArhatSequences(result.ArhatStacks, candidate.Order, candidate.FixedLayers);
            collision = CollisionChecker.Check(result.ArhatStacks.SelectMany(stack => stack.Layers)
                .SelectMany(layer => layer.Boxes), options.Gripper, () => clock.IsExpired);
        }
        result.Collision = collision;
    }

    private static void AssignArhatSequences(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<OrderLine> order,
        ISet<LayerPlan> fixedLayers)
    {
        var sequence = 0;
        var placement = 0;
        var cartonLayers = stacks.SelectMany(s => s.Layers).Where(l => l.Kind == LayerKind.Cartons).ToList();
        var oldIds = cartonLayers.SelectMany(layer => layer.Boxes)
            .Where(box => box.PlacementId.Length > 0).ToDictionary(box => box, box => box.PlacementId);
        var replacementIds = new Dictionary<string, string>(StringComparer.Ordinal);
        var uniformLayers = cartonLayers
            .Where(l => l.Kind == LayerKind.Cartons)
            .ToDictionary(l => l.Boxes[0].PalletId + ":" + l.LayerIndex,
                l => l.Boxes.Select(b => (Math.Min(b.Length, b.Width), Math.Max(b.Length, b.Width), b.Height))
                    .Distinct().Count() == 1);
        var fixedRanks = cartonLayers.Where(layer => layer.IsFixedPattern || fixedLayers.Contains(layer))
            .SelectMany(layer => layer.Boxes.Select((box, rank) => (box, rank)))
            .ToDictionary(item => item.box, item => item.rank);
        foreach (var line in order)
        {
            foreach (var box in stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
                         .Where(b => b.Sku == line.Sku).OrderBy(b => b.PalletId).ThenBy(b => b.LayerIndex)
                         .ThenBy(b => b.StackLevel)
                         .ThenBy(b => fixedRanks.ContainsKey(b) ? false :
                             uniformLayers[b.PalletId + ":" + b.LayerIndex] ? false : b.SupportColumn)
                         .ThenBy(b => fixedRanks.TryGetValue(b, out var rank) ? rank : int.MaxValue)
                         .ThenBy(b => (long)b.X * b.X + (long)b.Y * b.Y).ThenBy(b => b.Y).ThenBy(b => b.X))
            {
                box.Sequence = ++sequence;
                box.PlacementId = $"AP-{++placement:00000}";
                if (oldIds.TryGetValue(box, out var oldId)) replacementIds[oldId] = box.PlacementId;
            }
        }
        foreach (var box in cartonLayers.SelectMany(layer => layer.Boxes))
            box.SupportedByPlacementIds = box.SupportedByPlacementIds
                .Select(id => replacementIds.TryGetValue(id, out var replacement) ? replacement : id)
                .Distinct(StringComparer.Ordinal).OrderBy(id => id, StringComparer.Ordinal).ToList();
    }

    private static void BuildTaskSteps(IReadOnlyList<OrderLine> lines, OrderPlanResult result)
    {
        var step = 0;
        var allArhat = result.ArhatStacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
            .OrderBy(b => b.Sequence).ToList();
        var plateAfter = result.ArhatStacks.SelectMany(s => s.Layers.Select((l, i) => new { Stack = s, Layer = l, Index = i }))
            .Where(x => x.Layer.Kind == LayerKind.IntermediatePallet)
            .ToDictionary(x => x.Stack.StackId + ":" + (x.Layer.LayerIndex - 1), x => x.Layer);

        foreach (var sku in result.SkuCallSequence)
        {
            var allocation = result.Allocations.Single(a => a.Sku == sku);
            result.TaskSteps.Add(new TaskStep { Sequence = ++step, Type = TaskStepType.RequestSku, Station = StationKind.System, Sku = sku, Quantity = allocation.InputQuantity });
            var half = result.HalfPallets.FirstOrDefault(p => p.Sku == sku);
            if (half != null)
                result.TaskSteps.Add(new TaskStep { Sequence = ++step, Type = TaskStepType.BuildHalfPallet, Station = StationKind.HalfPallet, Sku = sku, Quantity = half.CartonCount, PalletId = half.PalletId, Details = $"{half.LayerCount}整层" });
            if (allocation.ArhatQuantity > 0)
                result.TaskSteps.Add(new TaskStep { Sequence = ++step, Type = TaskStepType.TransferToArhat, Station = StationKind.Arhat, Sku = sku, Quantity = allocation.ArhatQuantity });

            foreach (var box in allArhat.Where(b => b.Sku == sku))
            {
                result.TaskSteps.Add(new TaskStep
                {
                    Sequence = ++step, Type = TaskStepType.PlaceCarton, Station = StationKind.Arhat,
                    Sku = sku, Quantity = 1, PalletId = box.PalletId, LayerIndex = box.LayerIndex,
                    PlacementId = box.PlacementId,
                    Details = box.StackLevel == 1 ? null :
                        $"StackLevel={box.StackLevel};SupportedBy={string.Join(",", box.SupportedByPlacementIds)}"
                });
                var key = box.PalletId + ":" + box.LayerIndex;
                var isLastInLayer = allArhat.Where(b => b.PalletId == box.PalletId && b.LayerIndex == box.LayerIndex).Max(b => b.Sequence) == box.Sequence;
                if (isLastInLayer && plateAfter.TryGetValue(key, out var plate))
                    result.TaskSteps.Add(new TaskStep { Sequence = ++step, Type = TaskStepType.PlaceIntermediatePallet, Station = StationKind.Arhat, Sku = sku, PalletId = box.PalletId, LayerIndex = plate.LayerIndex, Details = $"托盘高度{plate.Height}mm" });
            }
            result.TaskSteps.Add(new TaskStep { Sequence = ++step, Type = TaskStepType.CompleteSku, Station = StationKind.System, Sku = sku, Quantity = allocation.InputQuantity });
        }
        result.TaskSteps.Add(new TaskStep { Sequence = ++step, Type = TaskStepType.CompleteOrder, Station = StationKind.System, Details = result.OrderId });
    }

    private static void FinalizeSummary(OrderPlanResult result, int baselinePhysicalPallets)
    {
        var half = result.HalfPallets.Sum(p => p.Layers.Sum(l => l.Boxes.Count));
        var arhat = result.ArhatStacks.Sum(p => p.Layers.Sum(l => l.Boxes.Count));
        result.Summary = new OrderSummary
        {
            InputCartons = result.Allocations.Sum(a => a.InputQuantity),
            HalfPalletCartons = result.Allocations.Sum(a => a.HalfPalletQuantity),
            ArhatCartons = result.Allocations.Sum(a => a.ArhatQuantity),
            PlannedCartons = half + arhat,
            HalfPalletCount = result.HalfPallets.Count,
            ArhatStackCount = result.ArhatStacks.Count,
            IntermediatePalletCount = result.ArhatStacks.Sum(s => s.Layers.Count(l => l.Kind == LayerKind.IntermediatePallet))
        };
        result.Summary.PhysicalPalletCount = result.Summary.HalfPalletCount + result.Summary.ArhatStackCount +
                                             result.Summary.IntermediatePalletCount;
        result.Summary.SavedPalletCount = Math.Max(0, baselinePhysicalPallets - result.Summary.PhysicalPalletCount);
        result.Summary.ConservationOk = result.Summary.InputCartons == result.Summary.HalfPalletCartons + result.Summary.ArhatCartons &&
                                                result.Summary.InputCartons == result.Summary.PlannedCartons;
    }

    private static void FinalizeSearchDiagnostics(OrderPlanResult result)
    {
        var diagnostics = result.Search;
        diagnostics.BestArhatStackCount = result.Summary.ArhatStackCount;
        diagnostics.BestPhysicalPalletCount = result.Summary.PhysicalPalletCount;
        diagnostics.ArhatStackOptimalityProven = diagnostics.BestArhatStackCount ==
                                                  diagnostics.LowerBoundArhatStackCount;
        diagnostics.PhysicalPalletOptimalityGap = Math.Max(0,
            diagnostics.BestPhysicalPalletCount - diagnostics.LowerBoundPhysicalPalletCount);
        diagnostics.PrimaryObjectivesProven = diagnostics.ArhatStackOptimalityProven &&
                                              diagnostics.FixedRetentionOptimalityProven && diagnostics.PhysicalPalletOptimalityGap == 0;
    }

    private static LowerBounds CalculateLowerBounds(PalletSpecification pallet, IReadOnlyList<OrderLine> lines,
        IReadOnlyList<SkuAllocation> allocations, bool topLayerMergeEnabled)
    {
        if (lines.Count == 0) return new LowerBounds();
        var quantities = allocations.ToDictionary(allocation => allocation.Sku,
            allocation => allocation.ArhatQuantity, StringComparer.Ordinal);
        var palletArea = (long)pallet.Length * pallet.Width;
        var totalArea = lines.Sum(line => (long)quantities[line.Sku] * line.Length * line.Width);
        var cartonLayers = (int)Math.Ceiling(totalArea / (double)palletArea);
        long minimumLayerHeight = 0;
        var previousHeight = 0;
        foreach (var height in lines.Select(line => line.Height).Distinct().OrderBy(height => height))
        {
            var areaAtHeight = lines.Where(line => line.Height >= height)
                .Sum(line => (long)quantities[line.Sku] * line.Length * line.Width);
            var layersAtHeight = (long)Math.Ceiling(areaAtHeight / (double)palletArea);
            minimumLayerHeight += (long)(height - previousHeight) * layersAtHeight;
            previousHeight = height;
        }

        var volume = lines.Sum(line => (double)quantities[line.Sku] * line.Length * line.Width * line.Height);
        var stackLowerBound = Math.Max(1,
            (int)Math.Ceiling(volume / (palletArea * (double)pallet.MaxStackHeight)));
        // 未合并时，每个总垛中的纸箱层除首层外都需要一张中间托盘。
        // 顶部合并每个总垛至多消去一张，因此S个总垛、L个面积下界纸箱层仍至少需要
        // max(0,L-2S)张中间托盘。这个下界比纯体积下界强，但仍不会排除可行方案。
        while (stackLowerBound < cartonLayers && minimumLayerHeight +
               (long)Math.Max(0, cartonLayers - (topLayerMergeEnabled ? 2 : 1) * stackLowerBound) * pallet.IntermediatePalletHeight >
               (long)stackLowerBound * pallet.MaxStackHeight)
            stackLowerBound++;
        return new LowerBounds { ArhatStacks = stackLowerBound, CartonLayers = cartonLayers };
    }

    private static void NormalizeOutputOrder(OrderPlanResult result)
    {
        foreach (var layer in result.HalfPallets.SelectMany(p => p.Layers)
                     .Concat(result.ArhatStacks.SelectMany(s => s.Layers)))
            layer.Boxes = layer.Boxes.OrderBy(b => b.Sequence).ToList();
        result.TaskSteps = result.TaskSteps.OrderBy(s => s.Sequence).ToList();
    }

    private static List<List<OrderLine>> GenerateInitialOrders(PlannerOptions options, List<OrderLine> lines,
        IReadOnlyDictionary<string, int> quantities, ISet<string> fixedPatternFallbacks, LowerBounds lowerBounds,
        PlanningClock clock, out int subsetDpOrdersGenerated, out int surrogateOrdersScored,
        out int subsetDpDominatedPrefixes)
    {
        var orders = new List<List<OrderLine>>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        subsetDpOrdersGenerated = 0;
        surrogateOrdersScored = 0;
        subsetDpDominatedPrefixes = 0;

        void Add(IEnumerable<OrderLine> value)
        {
            if (clock.IsExpired) return;
            var list = value.ToList();
            var key = OrderKey(list);
            if (seen.Add(key)) orders.Add(list);
        }

        Add(lines);
        var desc = lines.OrderByDescending(l => l.Height).ThenBy(l => l.Sku).ToList();
        Add(desc);
        Add(lines.OrderBy(l => l.Height).ThenBy(l => l.Sku));
        Add(lines.OrderBy(l => l.CanSupportIntermediatePallet).ThenBy(l => l.Height).ThenBy(l => l.Sku));
        Add(lines.OrderByDescending(l => l.CanSupportIntermediatePallet).ThenByDescending(l => l.Height).ThenBy(l => l.Sku));

        for (var i = 0; i < desc.Count; i++)
        {
            if (clock.IsExpired) break;
            Add(new[] { desc[i] }.Concat(desc.Where((_, index) => index != i)));
            Add(desc.Where((_, index) => index != i).Concat(new[] { desc[i] }));
        }
        for (var i = 0; i < desc.Count; i++)
        for (var j = i + 1; j < desc.Count; j++)
        {
            if (clock.IsExpired) break;
            var swapped = desc.ToList();
            (swapped[i], swapped[j]) = (swapped[j], swapped[i]);
            Add(swapped);
        }

        // Legacy small orders have a permutation fallback. Structured deliberately does
        // not, so retain the finite DP/surrogate initial generator for small orders too.
        // Approved 2026-09-16: this extends initial candidates, not the frozen neighborhood.
        if (lines.Count < 8 && options.SearchStrategy != PlannerSearchStrategy.Structured || !options.ApproachEnabled) return orders;

        // Held-Karp式SKU子集DP生成有限顺序种子：每个(mask,last)保留不同几何倾向的前缀。
        // Legacy随后有完整排列兜底；Structured没有，不能声称这些种子覆盖任意好顺序。
        if (lines.Count is > 2 and <= 15 && !clock.IsExpired)
        {
            var dp = GenerateSubsetDpOrders(lines, quantities, options.Pallet,
                out subsetDpDominatedPrefixes);
            subsetDpOrdersGenerated = dp.Count;
            foreach (var order in dp) Add(order);
        }

        // 路径验证远贵于二维排样。先用完全相同的二维建层器计算一个乐观主目标，
        // 再对少量顺序做既有的三轮二维代理初始化；只有Legacy保留全排列后备枚举。
        // Structured在这些初始顺序完成认证后另冻结一轮邻域，不递归展开那个邻域。
        var scoreCache = new Dictionary<string, SurrogateOrderScore>(StringComparer.Ordinal);
        SurrogateOrderScore Score(List<OrderLine> order)
        {
            var key = OrderKey(order);
            if (scoreCache.TryGetValue(key, out var cached)) return cached;
            if (clock.IsExpired) return SurrogateOrderScore.Worst(key);
            var best = SurrogateOrderScore.Worst(key);
            foreach (var fixedSkus in FixedLayerChoices(order, quantities, fixedPatternFallbacks))
            {
                var candidate = BuildArhatCandidate(options.Pallet, options.ArhatCartonGap, order, quantities,
                    fixedPatternFallbacks, fixedSkus, int.MaxValue, clock);
                if (candidate == null) continue;
                var maximumTopSavings = options.TopLayerMergeEnabled ? candidate.Stacks.Count(FixedPatternPolicy.CanMergeTop) : 0;
                var value = new SurrogateOrderScore(candidate.Stacks.Count,
                    CandidatePhysicalPallets(candidate) - maximumTopSavings,
                    candidate.Stacks.Sum(stack => stack.TotalHeight), -FixedRetention.Measure(candidate.Stacks).Layers, key,
                    -FixedRetention.Measure(candidate.Stacks).Cartons);
                if (value.CompareTo(best) < 0) best = value;
            }
            scoreCache[key] = best;
            return best;
        }

        var ranked = orders.Select(order => (Order: order, Score: Score(order)))
            .OrderBy(x => x.Score).ThenBy(x => OrderKey(x.Order), StringComparer.Ordinal).ToList();
        var localSeeds = new List<List<OrderLine>> { lines.ToList(), desc };
        for (var round = 0; round < 3 && !clock.IsExpired; round++)
        {
            var seeds = ranked.Take(Math.Min(12, ranked.Count)).Select(x => x.Order)
                .Concat(localSeeds).GroupBy(OrderKey).Select(group => group.First()).ToList();
            var newLocal = new List<List<OrderLine>>();
            foreach (var seed in seeds)
            {
                for (var from = 0; from < seed.Count; from++)
                for (var to = 0; to < seed.Count; to++)
                {
                    if (from == to) continue;
                    var moved = seed.ToList();
                    var line = moved[from]; moved.RemoveAt(from); moved.Insert(to, line);
                    Add(moved);
                    newLocal.Add(moved);
                }
                for (var i = 0; i < seed.Count; i++)
                for (var j = i + 1; j < seed.Count; j++)
                {
                    var swapped = seed.ToList();
                    (swapped[i], swapped[j]) = (swapped[j], swapped[i]);
                    Add(swapped);
                    newLocal.Add(swapped);
                }
            }
            ranked = orders.Select(order => (Order: order, Score: Score(order)))
                .OrderBy(x => x.Score).ThenBy(x => OrderKey(x.Order), StringComparer.Ordinal).ToList();
            localSeeds = newLocal.Select(order => (Order: order, Score: Score(order)))
                .OrderBy(x => x.Score).ThenBy(x => OrderKey(x.Order), StringComparer.Ordinal)
                .Take(12).Select(x => x.Order).ToList();
            // 已达到垛数下界时仍继续两轮减托盘；不依据代理分数删除任何顺序。
        }
        if (options.SearchStrategy == PlannerSearchStrategy.Structured && !clock.IsExpired)
        {
            foreach (var seed in StructuredPrefixSeeds(options, lines, quantities, fixedPatternFallbacks, clock))
            {
                Add(seed);
                options.SearchAudit?.Invoke("structured-prefix-seed", string.Join(",", seed.Select(l => l.Sku)));
            }
            ranked = orders.Select(order => (Order: order, Score: Score(order)))
                .OrderBy(x => x.Score).ThenBy(x => OrderKey(x.Order), StringComparer.Ordinal).ToList();
        }
        surrogateOrdersScored = scoreCache.Count;
        return ranked.Select(x => x.Order).ToList();
    }

    private static List<List<OrderLine>> GenerateSubsetDpOrders(IReadOnlyList<OrderLine> lines,
        IReadOnlyDictionary<string, int> quantities, PalletSpecification pallet, out int dominatedPrefixes)
    {
        const int modes = 9;
        var n = lines.Count;
        var fullMask = (1 << n) - 1;
        var states = new DpOrderPrefix?[modes, 1 << n, n];
        dominatedPrefixes = 0;
        for (var mode = 0; mode < modes; mode++)
        for (var index = 0; index < n; index++)
            states[mode, 1 << index, index] = new DpOrderPrefix(new[] { index },
                DpNodeCost(mode, lines[index], index, 0, quantities, pallet));

        for (var mask = 1; mask <= fullMask; mask++)
        for (var mode = 0; mode < modes; mode++)
        for (var last = 0; last < n; last++)
        {
            var prefix = states[mode, mask, last];
            if (prefix == null) continue;
            var position = prefix.Indexes.Length;
            for (var next = 0; next < n; next++)
            {
                if ((mask & (1 << next)) != 0) continue;
                var cost = prefix.Cost + DpTransitionCost(mode, lines[last], lines[next],
                    next, position, quantities, pallet);
                var indexes = new int[position + 1];
                Array.Copy(prefix.Indexes, indexes, position);
                indexes[position] = next;
                var candidate = new DpOrderPrefix(indexes, cost);
                var nextMask = mask | (1 << next);
                var current = states[mode, nextMask, next];
                if (current == null || candidate.CompareTo(current) < 0)
                {
                    if (current != null) dominatedPrefixes++;
                    states[mode, nextMask, next] = candidate;
                }
                else dominatedPrefixes++;
            }
        }

        var orders = new List<List<OrderLine>>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        for (var mode = 0; mode < modes; mode++)
        for (var last = 0; last < n; last++)
        {
            var prefix = states[mode, fullMask, last];
            if (prefix == null) continue;
            var order = prefix.Indexes.Select(index => lines[index]).ToList();
            if (seen.Add(OrderKey(order))) orders.Add(order);
        }
        return orders;
    }

    private static long DpNodeCost(int mode, OrderLine line, int originalIndex, int position,
        IReadOnlyDictionary<string, int> quantities, PalletSpecification pallet)
    {
        var area = (long)line.Length * line.Width * quantities[line.Sku];
        var palletArea = (long)pallet.Length * pallet.Width;
        switch (mode)
        {
            case 0: return (long)Math.Abs(originalIndex - position) * 1000000;
            case 1: return (long)line.Height * (linesWeight(position));
            case 2: return (long)(pallet.MaxStackHeight - line.Height) * linesWeight(position);
            case 4: return area / Math.Max(1, position + 1);
            case 5: return (palletArea * 100 - Math.Min(palletArea * 100, area)) / Math.Max(1, position + 1);
            default: return 0;
        }

        long linesWeight(int p) => p + 1L;
    }

    private static long DpTransitionCost(int mode, OrderLine from, OrderLine to, int toOriginalIndex,
        int position, IReadOnlyDictionary<string, int> quantities, PalletSpecification pallet)
    {
        var palletArea = (long)pallet.Length * pallet.Width;
        var fromArea = (long)from.Length * from.Width * quantities[from.Sku];
        var toArea = (long)to.Length * to.Width * quantities[to.Sku];
        switch (mode)
        {
            case 0:
                return DpNodeCost(mode, to, toOriginalIndex, position, quantities, pallet);
            case 1: // 高度上升路径；下降边界不利于上一层尾部形成最高支撑。
                return Math.Max(0, from.Height - to.Height) * 1000000L + to.Height * (position + 1L);
            case 2:
                return Math.Max(0, to.Height - from.Height) * 1000000L +
                       (pallet.MaxStackHeight - to.Height) * (position + 1L);
            case 3:
                return Math.Abs(from.Height - to.Height) * 1000000L + Math.Abs(toOriginalIndex - position);
            case 4:
                return Math.Max(0, fromArea - toArea) / 100 + toArea / Math.Max(1, position + 1);
            case 5:
                return Math.Max(0, toArea - fromArea) / 100 +
                       (palletArea * 100 - Math.Min(palletArea * 100, toArea)) / Math.Max(1, position + 1);
            case 6: // 相邻SKU余料面积互补，优先形成紧凑混排层。
                var combinedRemainder = (fromArea % palletArea + toArea % palletArea) % palletArea;
                return Math.Min(combinedRemainder, palletArea - combinedRemainder) +
                       Math.Abs(toOriginalIndex - position);
            case 7: // 层尾优先保留可形成四柱的型号。
                return (!to.CanSupportIntermediatePallet || quantities[to.Sku] < 4 ? palletArea * 10 : 0) +
                       Math.Max(0, from.Height - to.Height) * 1000L + Math.Abs(toOriginalIndex - position);
            default: // 综合但保持原顺序为稳定同分规则。
                return Math.Abs(from.Height - to.Height) * 10000L +
                       Math.Abs((fromArea % palletArea) - (toArea % palletArea)) / 100 +
                       Math.Abs(toOriginalIndex - position);
        }
    }

    private static IEnumerable<List<OrderLine>> EnumeratePermutations(IReadOnlyList<OrderLine> source,
        PlanningClock clock)
    {
        var indexes = Enumerable.Range(0, source.Count).ToArray();
        while (!clock.IsExpired)
        {
            yield return indexes.Select(index => source[index]).ToList();
            var pivot = indexes.Length - 2;
            while (pivot >= 0 && indexes[pivot] > indexes[pivot + 1]) pivot--;
            if (pivot < 0) yield break;
            var successor = indexes.Length - 1;
            while (indexes[successor] < indexes[pivot]) successor--;
            (indexes[pivot], indexes[successor]) = (indexes[successor], indexes[pivot]);
            Array.Reverse(indexes, pivot + 1, indexes.Length - pivot - 1);
        }
    }

    private static void EnqueueLocalOrders(IReadOnlyList<OrderLine> source, ISet<string> supportSkus,
        Queue<List<OrderLine>> queue, ISet<string> queued, ISet<string> evaluated)
    {
        void Add(List<OrderLine> order)
        {
            var key = OrderKey(order);
            if (!evaluated.Contains(key) && queued.Add(key)) queue.Enqueue(order);
        }

        List<OrderLine> Move(int from, int to)
        {
            var order = source.ToList();
            var line = order[from];
            order.RemoveAt(from);
            order.Insert(to, line);
            return order;
        }

        // First try SKUs that can provide four real support columns, then search the full one-move/swap neighborhood.
        for (var i = 1; i < source.Count; i++)
            if (supportSkus.Contains(source[i].Sku)) Add(Move(i, 0));

        for (var i = 0; i < source.Count; i++)
        for (var j = 0; j < source.Count; j++)
            if (i != j) Add(Move(i, j));

        for (var i = 0; i < source.Count; i++)
        for (var j = i + 1; j < source.Count; j++)
        {
            var order = source.ToList();
            (order[i], order[j]) = (order[j], order[i]);
            Add(order);
        }
    }

    private static string OrderKey(IEnumerable<OrderLine> order) =>
        string.Join("\u001f", order.Select(line => line.Sku));

    private static int Compare(CandidatePlan x, CandidatePlan y)
    {
        var cmp = CompareCost(x,y);
        if (cmp != 0) return cmp;
        cmp = x.Stacks.Sum(s => s.Layers.Count(l => l.Kind == LayerKind.IntermediatePallet))
            .CompareTo(y.Stacks.Sum(s => s.Layers.Count(l => l.Kind == LayerKind.IntermediatePallet)));
        if (cmp != 0) return cmp;
        cmp = -OverallUtilization(x).CompareTo(OverallUtilization(y));
        if (cmp != 0) return cmp;
        cmp = FixedRetention.Measure(x.Stacks).CompareTo(FixedRetention.Measure(y.Stacks));
        if (cmp != 0) return cmp;
        return string.CompareOrdinal(string.Join("|", x.Order.Select(o => o.Sku)), string.Join("|", y.Order.Select(o => o.Sku)));
    }

    private static double OverallUtilization(CandidatePlan candidate)
    {
        var totalHeight = candidate.Stacks.Sum(s => (double)s.TotalHeight);
        return totalHeight == 0 ? 0 : candidate.Stacks.Sum(s => s.VolumeUtilization * s.TotalHeight) / totalHeight;
    }

    private static int CandidatePhysicalPallets(CandidatePlan candidate) => candidate.Stacks.Count +
        candidate.Stacks.Sum(stack => stack.Layers.Count(layer => layer.Kind == LayerKind.IntermediatePallet));

    private static int FactorialBound(int n, int cap)
    {
        var value = 1;
        for (var i = 2; i <= n; i++)
        {
            if (value > cap / i) return cap;
            value *= i;
        }
        return value;
    }

    private static bool FitsPallet(OrderLine line, PalletSpecification pallet) =>
        line.Length <= pallet.Length && line.Width <= pallet.Width ||
        line.Width <= pallet.Length && line.Length <= pallet.Width;

    private static bool SameMaster(OrderLine a, OrderLine b) =>
        a.Length == b.Length && a.Width == b.Width && a.Height == b.Height && a.Weight == b.Weight &&
        a.UnitsPerTier == b.UnitsPerTier && a.CanSupportIntermediatePallet == b.CanSupportIntermediatePallet;

    private static bool SameLayerGeometry(OrderLine a, OrderLine b) =>
        a.Length == b.Length && a.Width == b.Width && a.Height == b.Height &&
        a.UnitsPerTier == b.UnitsPerTier;

    private static OrderLine CloneLine(OrderLine l) => new OrderLine
    {
        Sku = l.Sku, Quantity = l.Quantity, Length = l.Length, Width = l.Width, Height = l.Height,
        Weight = l.Weight, UnitsPerTier = l.UnitsPerTier,
        CanSupportIntermediatePallet = l.CanSupportIntermediatePallet
    };

    private static void AddError(OrderPlanResult result, string code, string message, string? sku = null) =>
        result.Errors.Add(new PlanIssue { Code = code, Message = message, Sku = sku });

    private static void SetTimeLimit(OrderPlanResult result, bool hasPlan)
    {
        result.Status = PlanStatus.TimeLimitReached;
        result.Search.TimeLimitReached = true;
        result.Search.Truncated = true;
        var issue = new PlanIssue
        {
            Code = "TimeLimitReached",
            Message = hasPlan ? "达到规划时间上限，已保留当前最优方案" : "达到规划时间上限，尚未找到可执行方案"
        };
        if (hasPlan) result.Warnings.Add(issue);
        else result.Errors.Add(issue);
    }

    private OrderPlanResult Finish(OrderPlanResult result, PlanningClock clock)
    {
        result.Search.Strategy = options.SearchStrategy;
        if (options.QualityPolicy == QualityPolicy.LowFirst)
            result.Search.Objective = "executable paths, stacks, retained fixed layers DESC, fixed cartons DESC, physical pallets, Hmin+allowance within same objective group, material mean height, material RMS, slab void, isolation, stack level, support, height, stable order";
        if (options.CancellationToken.IsCancellationRequested)
        {
            result.Status = PlanStatus.Cancelled;
            result.Search.Cancelled = true;
            result.Search.TimeLimitReached = false;
            foreach (var issue in result.Errors.Concat(result.Warnings).Where(i => i.Code == "TimeLimitReached"))
            { issue.Code = "Cancelled"; issue.Message = result.IsExecutable ? "规划已取消，保留此前已独立验证的方案" : "规划已取消，尚未找到完整可执行方案"; }
        }
        result.Search.MaxPlanningTimeMilliseconds = clock.LimitMilliseconds;
        if (result.Search.MaxStates == 0) result.Search.MaxStates = options.MaxSearchStates;
        result.Search.TotalPlanningMilliseconds = clock.ElapsedMilliseconds;
        if (result.Search.TimeLimitReached || result.Search.Cancelled || result.Search.Truncated)
            result.Search.StrategyFlowCompleted = false;
        return result;
    }

    private static int CompareCost(CandidatePlan a, CandidatePlan b)
    {
        return CompareBound(a.Stacks.Count, FixedRetention.Measure(a.Stacks), CandidatePhysicalPallets(a), b);
    }

    private static SearchEvaluation EvaluateExecutable(SearchWorkItem work, PlannerOptions options,
        IReadOnlyDictionary<string, int> quantities, ISet<string> fallbacks, PlanningClock clock,
        ApproachCollisionMemo collisionMemo, int incumbentStacks, int incumbentPhysical, FixedRetention incumbentRetention,
        int lowerBoundStacks, Action<long> countIncumbentPruned)
    {
        var evaluation = new SearchEvaluation(null, null);
        var blocks = FixedPatternPolicy.Reservations(FixedPatternPolicy.Tokens(work.Order,quantities),fallbacks,()=>clock.IsExpired)
            .Where(b=>work.FixedSkus.Contains(b.Tokens[0].Line.Sku)).ToList();
        var requestedRetention = new FixedRetention(blocks.Count,blocks.Sum(b=>b.Count));
        var buildPhysicalCutoff = requestedRetention.CompareTo(incumbentRetention) >= 0 &&
            incumbentStacks == lowerBoundStacks && incumbentPhysical < int.MaxValue
            ? incumbentPhysical + incumbentStacks
            : int.MaxValue;
        var mixedAvailable = SupportPillars.HasMixedOpportunity(work.Order, quantities);
        var baseCandidate = BuildArhatCandidate(options.Pallet, options.ArhatCartonGap, work.Order, quantities,
            fallbacks, work.FixedSkus, buildPhysicalCutoff, clock);
        var baseIsMixed = baseCandidate == null;
        if (baseCandidate == null && mixedAvailable && !clock.IsExpired)
            baseCandidate = BuildArhatCandidate(options.Pallet, options.ArhatCartonGap, work.Order, quantities,
                fallbacks, work.FixedSkus, buildPhysicalCutoff, clock, mixedPillars: true);
        if (baseCandidate == null) return evaluation;
        var baselineCost = CandidatePhysicalPallets(baseCandidate);
        // Capacity never splits a protected fixed block. Capacities above the largest
        // free layer produce identical geometry, so do not rebuild those duplicates.
        // Mixed pillars may retain a longer prefix than the single-SKU baseline's
        // backtracking. Preserve the original capacity range for that extra family.
        var maxLayer = LayerCapacityCeiling(baseCandidate, mixedAvailable);
        var seen = new HashSet<string>(StringComparer.Ordinal);
        CandidatePlan? best = null;
        var baseExecutable = false;
        for (var cap = maxLayer; cap >= 1 && !clock.IsExpired; cap--)
        foreach (var mixed in mixedAvailable ? new[] { false, true } : new[] { false })
        {
            var geometry = cap == maxLayer && mixed == baseIsMixed ? baseCandidate : BuildArhatCandidate(options.Pallet,
                options.ArhatCartonGap, work.Order, quantities, fallbacks, work.FixedSkus,
                buildPhysicalCutoff, clock, cap, mixed);
            if (geometry == null) continue;
            // Preserve all original candidates; only certify the extra variant when it really uses mixed pillars.
            if (mixed && !geometry.Stacks.SelectMany(s=>s.Layers).Any(l=>l.Boxes.Where(b=>b.SupportColumn)
                .Select(b=>b.Sku).Distinct().Count()>1)) continue;
            // Boundary alternatives must be generated BEFORE pruning the old stack count.
            // A two-stack parent can yield a better one-stack plan after replacing its boundary pair.
            foreach (var seed in BoundarySeeds(geometry, options, () => clock.IsExpired))
            {
                var count = seed.Parent.Stacks.Count;
                var pallets = CandidatePhysicalPallets(seed.Parent) - 1;
                if (!WorseThanIncumbent(count, FixedRetention.Measure(seed.Parent.Stacks), pallets))
                    evaluation.Boundaries.Add(seed);
            }
            var possibleSavings = options.TopLayerMergeEnabled ? geometry.Stacks.Count(FixedPatternPolicy.CanMergeTop) : 0;
            var physicalAfterMaximumSavings = CandidatePhysicalPallets(geometry) - possibleSavings;
            if (WorseThanIncumbent(geometry.Stacks.Count, FixedRetention.Measure(geometry.Stacks), physicalAfterMaximumSavings))
            {
                countIncumbentPruned(1);
                continue;
            }
            if (best != null && CompareBound(geometry.Stacks.Count,FixedRetention.Measure(geometry.Stacks),
                CandidatePhysicalPallets(geometry)-possibleSavings,best)>0) continue;
            // 四种镜像保留角柱约束；固定层不改坐标。箱序由路径依赖重新确定。
            for (var mirror = 0; mirror < 8 && !clock.IsExpired; mirror++)
            {
                var trial = new CandidatePlan { Order = work.Order, Stacks = geometry.Stacks.Select(TopLayerMerger.CloneStack).ToList() };
                if (mirror >= 4)
                {
                    foreach (var layer in trial.Stacks.SelectMany(s => s.Layers).Where(l => l.Kind == LayerKind.Cartons &&
                        !l.IsFixedPattern && !l.HasIntermediatePalletAbove && l.Boxes.Count >= 4))
                    {
                        var lastSku = work.Order.Last(l => layer.Boxes.Any(b => b.Sku == l.Sku));
                        if (layer.Boxes.Count(b => b.Sku == lastSku.Sku) < 4) continue;
                        var sourceBoxes = layer.Boxes.ToList();
                        var tokens = sourceBoxes.Select((b, i) => new BoxToken(work.Order.Single(l => l.Sku == b.Sku), i)).ToList();
                        var spread = TryPackWithPillars(options.Pallet, options.ArhatCartonGap, tokens, lastSku.Sku);
                        if (spread == null) continue;
                        foreach (var packed in spread.Placed)
                        {
                            var b = sourceBoxes[packed.Token.TokenIndex];
                            b.X = packed.Rect.X + packed.Rect.Width / 2; b.Y = packed.Rect.Y + packed.Rect.Height / 2;
                            b.Length = packed.Rect.Width; b.Width = packed.Rect.Height; b.Orientation = packed.Orientation + 1;
                        }
                    }
                }
                foreach (var layer in trial.Stacks.SelectMany(s => s.Layers).Where(l => !l.IsFixedPattern))
                foreach (var box in layer.Boxes)
                {
                    var r = TopLayerMerger.Footprint(box);
                    if ((mirror & 1) != 0) box.X = options.Pallet.Length - r.Right + box.Length / 2;
                    if ((mirror & 2) != 0) box.Y = options.Pallet.Width - r.Top + box.Width / 2;
                }
                var key = string.Join("|", trial.Stacks.Select(s => LayoutScoring.Key(s.Layers.SelectMany(l => l.Boxes))));
                if (!seen.Add(key)) continue;
                trial.Approach = ApproachPlanner.Plan(trial.Stacks, work.Order.Select(l => l.Sku).ToList(), options,
                    () => clock.IsExpired, collisionMemo: collisionMemo);
                if (trial.Approach.Status != ApproachStatus.Passed) { evaluation.RejectedApproach = trial.Approach; continue; }
                var executableBaseCost = CandidatePhysicalPallets(trial);
                if (cap == maxLayer && executableBaseCost == baselineCost) baseExecutable = true;
                trial.AddedPallets = baseExecutable ? 0 : Math.Max(0, executableBaseCost - baselineCost);
                if (trial.AddedPallets > 0)
                    trial.Approach.PalletChanges.Add(new PlanIssue { Code = "PathRequiresAdditionalPallets",
                        Message = $"本型号顺序的较密布局未通过进入路径；改用每层至多{cap}箱的已验证方案，较该顺序几何基线增加{trial.AddedPallets}张托盘。不是全局最少托盘证明。" });
                var watch = Stopwatch.StartNew();
                ReindexPathIds(trial.Stacks);
                var baselineReplay = ApproachPlanner.Plan(trial.Stacks, work.Order.Select(l => l.Sku).ToList(), options,
                    () => clock.IsExpired, true, collisionMemo: collisionMemo);
                if (baselineReplay.Status != ApproachStatus.Passed) continue;
                trial.ValidationMilliseconds = watch.ElapsedMilliseconds;
                trial.Collision = new CollisionReport { Enabled = true, Valid = true };
                trial.Quality = LayoutScoring.Measure(trial.Stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes));
                Store(trial);
                if (best == null || CompareCost(trial, best) < 0) best = trial;
                if (options.TopLayerMergeEnabled && trial.Stacks.Any(FixedPatternPolicy.CanMergeTop))
                    evaluation.Deferred.Add(trial); // Scheduler treats parent geometry as immutable.
            }
            // 不用较多托盘保底解剪掉其它层容量：减少单层箱数也可能改变承托关系而减少总垛。
        }
        return evaluation;

        bool WorseThanIncumbent(int stacks,FixedRetention retention,int pallets)
        {
            var c=stacks.CompareTo(incumbentStacks); if(c!=0)return c>0;
            c=retention.CompareTo(incumbentRetention); return c!=0?c>0:pallets>incumbentPhysical;
        }

        void Store(CandidatePlan candidate)
        {
            if (evaluation.Candidates.Count > 0)
            {
                var cost = CompareCost(candidate, evaluation.Candidates[0]);
                if (cost > 0) return;
                if (cost < 0) evaluation.Candidates.Clear();
            }
            evaluation.Candidates.Add(candidate);
            var minimum = evaluation.Candidates.Min(c => c.Quality.Height);
            evaluation.Candidates.RemoveAll(c => !LayoutScoring.EligibleHeight(c.Quality.Height, minimum,
                options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0, options.Pallet.MaxStackHeight));
            foreach (var group in evaluation.Candidates.GroupBy(c => c.Quality.Height).ToList())
            {
                var winner = group.OrderBy(c => c.Quality, Comparer<LayoutQuality>.Create((a,b) => LayoutScoring.Compare(a,b,options.QualityPolicy))).First();
                evaluation.Candidates.RemoveAll(c => c != winner && c.Quality.Height == group.Key);
            }
        }
    }

    internal static int LayerCapacityCeiling(CandidatePlan baseline, bool mixedAvailable) =>
        Math.Max(1, baseline.Stacks.SelectMany(s => s.Layers).Where(l => mixedAvailable || !l.IsFixedPattern)
            .Select(l => l.Boxes.Count).DefaultIfEmpty(0).Max());

    private static bool MergeExecutableTops(CandidatePlan candidate, PlannerOptions options, PlanningClock clock,
        ApproachCollisionMemo collisionMemo, Action<CandidatePlan> record, bool refine = true, bool exhaustive = true)
    {
        var mergeWatch = Stopwatch.StartNew();
        var needsExhaustive = false;
        var order = candidate.Order.Select(l => l.Sku).ToList();
        var ranks = order.Select((sku, i) => (sku, i)).ToDictionary(x => x.sku, x => x.i);
        for (var index = 0; index < candidate.Stacks.Count && !clock.IsExpired; index++)
        {
            var stack = candidate.Stacks[index];
            if (!FixedPatternPolicy.CanMergeTop(stack)) continue;
            var lower = stack.Layers[stack.Layers.Count - 3];
            var candidates = new List<CandidatePlan>();
            var signatures = new HashSet<string>(StringComparer.Ordinal);
            bool Accept(List<BoxPlacement> boxes)
            {
                if (clock.IsExpired) return false;
                var key = LayoutScoring.Key(boxes);
                if (!signatures.Add(key)) return candidates.Any(c =>
                    LayoutScoring.Key(c.Stacks[index].Layers.Last().Boxes) == key);
                var stacks = candidate.Stacks.Select(TopLayerMerger.CloneStack).ToList();
                var trial = stacks[index];
                trial.Layers.RemoveRange(trial.Layers.Count - 3, 3);
                trial.Layers.Add(new LayerPlan { Kind = LayerKind.Cartons, BaseZ = lower.BaseZ,
                    LayerIndex = lower.LayerIndex, Height = boxes.Max(b => b.Z) - lower.BaseZ, IsTopMerged = true,
                    Boxes = boxes.Select(TopLayerMerger.CloneBox).ToList() });
                trial.TotalHeight = boxes.Max(b => b.Z);
                trial.VolumeUtilization = trial.Layers.SelectMany(l => l.Boxes).Sum(b => (double)b.Length * b.Width * b.Height) /
                    ((double)options.Pallet.Length * options.Pallet.Width * trial.TotalHeight);
                var path = ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired,
                    exhaustiveSearch: exhaustive, collisionMemo: collisionMemo);
                if (path.Status != ApproachStatus.Passed) return false;
                ReindexPathIds(stacks);
                var watch = Stopwatch.StartNew();
                var replay = ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired, true,
                    collisionMemo: collisionMemo);
                if (replay.Status != ApproachStatus.Passed) return false;
                path.PalletChanges = candidate.Approach.PalletChanges;
                var accepted = new CandidatePlan { Order = candidate.Order, Stacks = stacks, Approach = path,
                    MergeMilliseconds = mergeWatch.ElapsedMilliseconds,
                    ValidationMilliseconds = watch.ElapsedMilliseconds,
                    Quality = LayoutScoring.Measure(stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)) };
                candidates.Add(accepted);
                record(accepted);
                return true;
            }
            var status = TopLayerMerger.TryMerge(TopLayerMerger.CloneStack(stack), options.Pallet, options.ArhatCartonGap,
                options.TopMergeMinSupportRatio, ranks, () => clock.IsExpired, options, Accept, refine, exhaustive);
            if (candidates.Count > 0)
            {
                var hmin = candidates.Min(c => c.Stacks[index].TotalHeight);
                var best = candidates.Where(c => LayoutScoring.EligibleHeight(c.Stacks[index].TotalHeight, hmin,
                        options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0, options.Pallet.MaxStackHeight))
                    .OrderBy(c => c.Quality, Comparer<LayoutQuality>.Create((a,b) => LayoutScoring.Compare(a,b,options.QualityPolicy)))
                    .ThenBy(c => LayoutScoring.Key(c.Stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)), StringComparer.Ordinal).First();
                candidate.Stacks = best.Stacks; candidate.Approach = best.Approach;
                candidate.ValidationMilliseconds += best.ValidationMilliseconds;
            }
            if (status == TopMergeStatus.TimeLimitReached || clock.IsExpired || candidates.Count == 0)
            {
                needsExhaustive |= !exhaustive && status == TopMergeStatus.NotFeasible;
                candidate.Warnings.Add(new PlanIssue { Code = clock.IsExpired ? "TopMergeTimeLimitReached" : "TopMergeNotFeasible",
                    Location = stack.StackId, Message = candidates.Count > 0
                        ? stack.StackId + "质量搜索中止，保留已独立重放通过的节托快照"
                        : stack.StackId + "未找到通过完整进入路径的顶部合并，保留已验证基线" });
            }
        }
        return needsExhaustive;
    }

    private static void ReindexPathIds(IReadOnlyList<ArhatStackPlan> stacks)
    {
        var boxes = stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).OrderBy(b => b.Sequence).ToList();
        var map = boxes.Select((b, i) => (b.PlacementId, NewId: $"AP-{i + 1:00000}"))
            .ToDictionary(x => x.PlacementId, x => x.NewId, StringComparer.Ordinal);
        for (var i = 0; i < boxes.Count; i++)
        {
            var b = boxes[i]; b.Sequence = i + 1;
            b.PlacementId = map[b.PlacementId];
            b.SupportedByPlacementIds = b.SupportedByPlacementIds.Select(id => map[id]).OrderBy(id => id, StringComparer.Ordinal).ToList();
        }
    }

    private static bool ValidateTaskReplay(OrderPlanResult result)
    {
        var boxes = result.ArhatStacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).ToList();
        if (boxes.Select(b => b.PlacementId).Distinct().Count() != boxes.Count || boxes.Any(b => b.ApproachPoint == null)) return false;
        if (result.Allocations.Any(a => a.ArhatQuantity != boxes.Count(b => b.Sku == a.Sku) ||
            a.HalfPalletQuantity != result.HalfPallets.Where(h => h.Sku == a.Sku).Sum(h => h.Layers.Sum(l => l.Boxes.Count)))) return false;
        var placed = new HashSet<string>();
        var plates = new HashSet<string>();
        var closed = new HashSet<string>();
        string? active = null;
        foreach (var task in result.TaskSteps)
        {
            if (task.Type == TaskStepType.RequestSku)
            {
                if (active != null || task.Sku == null || closed.Contains(task.Sku)) return false;
                active = task.Sku;
            }
            if (task.Type == TaskStepType.CompleteSku)
            {
                if (active != task.Sku) return false;
                closed.Add(active!); active = null;
            }
            if (task.Type == TaskStepType.PlaceIntermediatePallet)
            {
                if (boxes.Any(b => b.PalletId == task.PalletId && b.LayerIndex < task.LayerIndex && !placed.Contains(b.PlacementId))) return false;
                plates.Add(task.PalletId + ":" + task.LayerIndex);
            }
            if (task.Type != TaskStepType.PlaceCarton) continue;
            var b = boxes.SingleOrDefault(b => b.PlacementId == task.PlacementId);
            if (b == null || active != b.Sku || b.SupportedByPlacementIds.Any(id => !placed.Contains(id)) || !placed.Add(b.PlacementId)) return false;
            if (result.ArhatStacks.Single(s => s.StackId == b.PalletId).Layers.Any(l => l.Kind == LayerKind.IntermediatePallet &&
                l.LayerIndex < b.LayerIndex && !plates.Contains(b.PalletId + ":" + l.LayerIndex))) return false;
        }
        return placed.Count == boxes.Count && active == null;
    }

    internal sealed class CandidatePlan
    {
        public List<OrderLine> Order { get; set; } = new List<OrderLine>();
        public List<ArhatStackPlan> Stacks { get; set; } = new List<ArhatStackPlan>();
        public CollisionReport Collision { get; set; } = new CollisionReport();
        public int FixedLayerCount { get; set; }
        public HashSet<LayerPlan> FixedLayers { get; set; } = new HashSet<LayerPlan>();
        public ApproachReport Approach { get; set; } = new ApproachReport();
        public LayoutQuality Quality { get; set; } = new LayoutQuality();
        public int AddedPallets { get; set; }
        public int SavedPallets { get; set; }
        public long MergeMilliseconds { get; set; }
        public long ValidationMilliseconds { get; set; }
        public List<PlanIssue> Warnings { get; set; } = new List<PlanIssue>();
    }

    private sealed class SearchOutcome
    {
        public SearchDiagnostics Diagnostics { get; set; } = new SearchDiagnostics();
        public CandidatePlan? Best { get; set; }
        public CollisionReport Collision { get; set; } = new CollisionReport();
        public ApproachReport Approach { get; set; } = new ApproachReport();
    }

    private sealed class SearchWorkItem
    {
        public List<OrderLine> Order { get; }
        public ISet<string> FixedSkus { get; }

        public SearchWorkItem(List<OrderLine> order, ISet<string> fixedSkus)
        {
            Order = order;
            FixedSkus = fixedSkus;
        }
    }

    private sealed class SearchEvaluation
    {
        public CandidatePlan? Candidate { get; }
        public CollisionReport? RejectedCollision { get; }
        public List<CandidatePlan> Candidates { get; set; } = new List<CandidatePlan>();
        public ApproachReport? RejectedApproach { get; set; }
        public List<CandidatePlan> Deferred { get; set; } = new List<CandidatePlan>();
        public List<BoundarySeed> Boundaries { get; } = new List<BoundarySeed>();

        public SearchEvaluation(CandidatePlan? candidate, CollisionReport? rejectedCollision)
        {
            Candidate = candidate;
            RejectedCollision = rejectedCollision;
        }
    }

    private sealed class LowerBounds
    {
        public int ArhatStacks { get; set; }
        public int CartonLayers { get; set; }
    }

    private sealed class DpOrderPrefix : IComparable<DpOrderPrefix>
    {
        public int[] Indexes { get; }
        public long Cost { get; }

        public DpOrderPrefix(int[] indexes, long cost)
        {
            Indexes = indexes;
            Cost = cost;
        }

        public int CompareTo(DpOrderPrefix? other)
        {
            if (other == null) return -1;
            var comparison = Cost.CompareTo(other.Cost);
            if (comparison != 0) return comparison;
            for (var index = 0; index < Math.Min(Indexes.Length, other.Indexes.Length); index++)
            {
                comparison = Indexes[index].CompareTo(other.Indexes[index]);
                if (comparison != 0) return comparison;
            }
            return Indexes.Length.CompareTo(other.Indexes.Length);
        }
    }

    private readonly struct SurrogateOrderScore : IComparable<SurrogateOrderScore>
    {
        private readonly int stacks;
        private readonly int physicalPallets;
        private readonly int height;
        private readonly int fixedLayerPenalty;
        private readonly int fixedCartonPenalty;
        private readonly string key;

        public SurrogateOrderScore(int stacks, int physicalPallets, int height, int fixedLayerPenalty, string key, int fixedCartonPenalty=0)
        {
            this.stacks = stacks;
            this.physicalPallets = physicalPallets;
            this.height = height;
            this.fixedLayerPenalty = fixedLayerPenalty;
            this.fixedCartonPenalty = fixedCartonPenalty;
            this.key = key;
        }

        public static SurrogateOrderScore Worst(string key) =>
            new SurrogateOrderScore(int.MaxValue, int.MaxValue, int.MaxValue, int.MaxValue, key);

        public int CompareTo(SurrogateOrderScore other)
        {
            var comparison = stacks.CompareTo(other.stacks);
            if (comparison != 0) return comparison;
            comparison = fixedLayerPenalty.CompareTo(other.fixedLayerPenalty);
            if (comparison != 0) return comparison;
            comparison = fixedCartonPenalty.CompareTo(other.fixedCartonPenalty);
            if (comparison != 0) return comparison;
            comparison = physicalPallets.CompareTo(other.physicalPallets);
            if (comparison != 0) return comparison;
            comparison = height.CompareTo(other.height);
            if (comparison != 0) return comparison;
            comparison = fixedLayerPenalty.CompareTo(other.fixedLayerPenalty);
            return comparison != 0 ? comparison : string.CompareOrdinal(key, other.key);
        }
    }

    internal sealed class PlanningClock
    {
        private readonly Stopwatch stopwatch = Stopwatch.StartNew();
        private readonly long limitMilliseconds;
        private readonly System.Threading.CancellationToken cancellation;
        private readonly long deadline;

        public PlanningClock(TimeSpan limit, System.Threading.CancellationToken cancellation = default)
        {
            this.cancellation = cancellation;
            limitMilliseconds = limit == TimeSpan.Zero ? 0 : Math.Max(1, (long)Math.Ceiling(limit.TotalMilliseconds));
            deadline = limitMilliseconds == 0 ? long.MaxValue :
                Stopwatch.GetTimestamp() + (long)(limitMilliseconds * (Stopwatch.Frequency / 1000.0));
        }

        public bool IsExpired => cancellation.IsCancellationRequested || Stopwatch.GetTimestamp() >= deadline;
        public long LimitMilliseconds => limitMilliseconds;
        public long ElapsedMilliseconds => stopwatch.ElapsedMilliseconds;
    }
}
