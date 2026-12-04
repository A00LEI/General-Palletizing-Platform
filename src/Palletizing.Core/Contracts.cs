using System;
using System.Collections.Generic;
using System.Threading;

namespace Palletizing.Core;

public enum PlanStatus
{
    Success,
    ValidationFailed,
    NoFeasiblePlan,
    SearchLimitReached,
    TimeLimitReached,
    Cancelled,
    CandidateSearchExhausted
}

public enum StationKind
{
    System,
    HalfPallet,
    Arhat
}

public enum TaskStepType
{
    RequestSku,
    BuildHalfPallet,
    TransferToArhat,
    PlaceCarton,
    PlaceIntermediatePallet,
    CompleteSku,
    CompleteOrder
}

public enum LayerKind
{
    Cartons,
    IntermediatePallet
}

/// <summary>一张已扣除整托数量的订单。</summary>
public sealed class OrderPlanRequest
{
    public string OrderId { get; set; } = string.Empty;
    public List<OrderLine> Lines { get; set; } = new List<OrderLine>();
}

public sealed class PalletSpecification
{
    public int Length { get; set; } = 1100;
    public int Width { get; set; } = 1100;
    public int MaxStackHeight { get; set; } = 1600;
    public int IntermediatePalletHeight { get; set; } = 145;
}

public sealed class OrderLine
{
    public string Sku { get; set; } = string.Empty;
    public int Quantity { get; set; }
    public int Length { get; set; }
    public int Width { get; set; }
    public int Height { get; set; }
    public int Weight { get; set; }
    public int UnitsPerTier { get; set; }
    public bool CanSupportIntermediatePallet { get; set; } = true;
}

public sealed class PlannerOptions
{
    public PlannerOptions() { }
    // Only the non-delivered friend test assembly can select historical policies.
    // No process-global mode or public configuration can enable this bypass.
    internal PlannerOptions(bool historicalComparison)
    {
        HistoricalComparison = historicalComparison;
        if (!historicalComparison) return;
        SearchStrategy = PlannerSearchStrategy.LegacyExplore;
        QualityPolicy = QualityPolicy.Legacy;
        TopPlacementPolicy = TopPlacementPolicy.OriginFirst;
    }
    internal bool HistoricalComparison { get; set; }
    /// <summary>兼容旧配置字段。5.4生产规划固定Structured，其他旧值会被归一化并报告。</summary>
    public PlannerSearchStrategy SearchStrategy { get; set; } = PlannerSearchStrategy.Structured;
    /// <summary>兼容旧配置字段。5.4生产规划固定LowFirst。</summary>
    public QualityPolicy QualityPolicy { get; set; } = QualityPolicy.LowFirst;
    /// <summary>兼容旧配置字段。5.4生产规划固定SpaceCompact。</summary>
    public TopPlacementPolicy TopPlacementPolicy { get; set; } = TopPlacementPolicy.SpaceCompact;
    public PalletSpecification Pallet { get; set; } = new PalletSpecification();
    /// <summary>最多评估的候选状态数；0表示不设状态上限。</summary>
    public int MaxSearchStates { get; set; } = 100000;
    /// <summary>整单规划时间上限；默认15分钟，TimeSpan.Zero表示不限制。</summary>
    public TimeSpan MaxPlanningTime { get; set; } = TimeSpan.FromMinutes(15);
    /// <summary>叠罗汉通用排样的纸箱边缘间隙，单位mm；固定垛型和半托不使用。</summary>
    public int ArhatCartonGap { get; set; } = 5;
    /// <summary>5.4生产规划始终开启；setter仅保留旧调用二进制兼容。</summary>
    public bool ApproachEnabled { get; set; } = true;
    public double ApproachHorizontalFactor { get; set; } = 0.4;
    public double ApproachHeightFactor { get; set; } = 0.6;
    public double ApproachSqueezeClearance { get; set; } = 30;
    /// <summary>5.4生产规划始终开启；旧配置false会被归一化并报告。</summary>
    public bool TopQualityEnabled { get; set; } = true;
    public int TopQualityHeightAllowance { get; set; } = 25;
    public CancellationToken CancellationToken { get; set; }
    /// <summary>5.4生产规划始终尝试合并合格顶部两层；旧配置false会被归一化并报告。</summary>
    public bool TopLayerMergeEnabled { get; set; } = true;
    /// <summary>上层纸箱底面积被同高下层纸箱支撑的最小比例，合法范围(0,1]。</summary>
    public double TopMergeMinSupportRatio { get; set; } = 0.90;
    public bool CollisionEnabled { get; set; }
    public GripperSpecification? Gripper { get; set; } = new GripperSpecification();
    /// <summary>可选搜索进度回调：已评估状态数、预计评估状态数。</summary>
    public Action<int, int>? SearchProgress { get; set; }
    /// <summary>可选分阶段进度：阶段名称、已完成、该阶段总数。</summary>
    public Action<string, int, int>? PlanningProgress { get; set; }
    // Internal read-only diagnostic seam. Null in normal operation; observers must not mutate snapshots.
    internal Action<IReadOnlyList<ArhatStackPlan>, IReadOnlyList<string>>? ValidatedTopObserver { get; set; }
    // Test-only provenance, null in production. Read-only and potentially called by outer workers.
    internal Action<string, string>? SearchAudit { get; set; }
    internal Action<OrderPlanner.CandidatePlan>? DeferredAudit { get; set; }
    internal bool DiscoveryDiversityEnabled { get; set; } = true;
}

public sealed class GripperSpecification
{
    public GripperAnchor Anchor { get; set; } = GripperAnchor.Center;
    public int Length { get; set; } = 300;
    public int Width { get; set; } = 250;
    public int Height { get; set; } = 150;
    public int ClearanceXY { get; set; }
    public int ClearanceZ { get; set; }
    /// <summary>纸箱顶面至夹具本体底面距离，mm；须按实际吸盘/夹爪标定。</summary>
    public double ContactHeight { get; set; }
    public bool RotateWithCarton { get; set; } = true;
}

public sealed class OrderPlanResult
{
    public PlanningContext? PlanningContext { get; set; }
    public string OrderId { get; set; } = string.Empty;
    public PlanStatus Status { get; set; }
    public bool Success => Status == PlanStatus.Success;
    public List<PlanIssue> Errors { get; set; } = new List<PlanIssue>();
    public List<PlanIssue> Warnings { get; set; } = new List<PlanIssue>();
    public OrderSummary Summary { get; set; } = new OrderSummary();
    public List<SkuAllocation> Allocations { get; set; } = new List<SkuAllocation>();
    public List<string> SkuCallSequence { get; set; } = new List<string>();
    public List<HalfPalletPlan> HalfPallets { get; set; } = new List<HalfPalletPlan>();
    public List<ArhatStackPlan> ArhatStacks { get; set; } = new List<ArhatStackPlan>();
    public List<TaskStep> TaskSteps { get; set; } = new List<TaskStep>();
    public CollisionReport Collision { get; set; } = new CollisionReport();
    public SearchDiagnostics Search { get; set; } = new SearchDiagnostics();
    public ApproachReport Approach { get; set; } = new ApproachReport();
    public LayoutQuality Quality { get; set; } = new LayoutQuality();
    /// <summary>完整任务已独立重放且所有叠罗汉进场路径通过；不等于机器人关节轨迹认证。</summary>
    public bool IsExecutable { get; set; }
}

public sealed class PlanIssue
{
    public string Code { get; set; } = string.Empty;
    public string Message { get; set; } = string.Empty;
    public string? Sku { get; set; }
    public string? Location { get; set; }
}

public sealed class OrderSummary
{
    public int InputCartons { get; set; }
    public int HalfPalletCartons { get; set; }
    public int ArhatCartons { get; set; }
    public int PlannedCartons { get; set; }
    public int HalfPalletCount { get; set; }
    public int ArhatStackCount { get; set; }
    public int IntermediatePalletCount { get; set; }
    /// <summary>半托底托、叠罗汉底托和中间托盘的总数。</summary>
    public int PhysicalPalletCount { get; set; }
    /// <summary>相对关闭顶部合并时的基线所节省的托盘数。</summary>
    public int SavedPalletCount { get; set; }
    public bool ConservationOk { get; set; }
    public int PathAddedPalletCount { get; set; }
}

public sealed class SkuAllocation
{
    public string Sku { get; set; } = string.Empty;
    public int InputQuantity { get; set; }
    public int HalfPalletLayers { get; set; }
    public int HalfPalletQuantity { get; set; }
    public int ArhatQuantity { get; set; }
}

public sealed class HalfPalletPlan
{
    public string PalletId { get; set; } = string.Empty;
    public string Sku { get; set; } = string.Empty;
    public int LayerCount { get; set; }
    public int CartonCount { get; set; }
    public int TotalHeight { get; set; }
    public List<LayerPlan> Layers { get; set; } = new List<LayerPlan>();
}

public sealed class ArhatStackPlan
{
    public string StackId { get; set; } = string.Empty;
    public int TotalHeight { get; set; }
    public double VolumeUtilization { get; set; }
    public List<LayerPlan> Layers { get; set; } = new List<LayerPlan>();
}

public sealed class LayerPlan
{
    /// <summary>受保护固定整层的规划内身份；普通层为null。整体换垛/重编号时保留，不是纸箱或机器人ID。</summary>
    public string? FixedPatternBlockId { get; set; }
    public int LayerIndex { get; set; }
    public LayerKind Kind { get; set; }
    public int BaseZ { get; set; }
    public int Height { get; set; }
    public bool HasIntermediatePalletAbove { get; set; }
    /// <summary>该纸箱层是否使用预设固定垛型；上位机可据此选择无间隙层的放置过渡点策略。</summary>
    public bool IsFixedPattern { get; set; }
    /// <summary>完整固定垛型通过整面托盘底板承托上层，无需四角支撑柱。</summary>
    public bool FullLayerSupport { get; set; }
    /// <summary>该层是否是由原顶部两个纸箱层合成的直接叠箱单元；级数不设业务上限，仍须满足限高、支撑和路径。</summary>
    public bool IsTopMerged { get; set; }
    public List<BoxPlacement> Boxes { get; set; } = new List<BoxPlacement>();
}

public sealed class BoxPlacement
{
    public string PlacementId { get; set; } = string.Empty;
    public int Sequence { get; set; }
    public string Sku { get; set; } = string.Empty;
    public string PalletId { get; set; } = string.Empty;
    public StationKind Station { get; set; }
    public int LayerIndex { get; set; }
    public int X { get; set; }
    public int Y { get; set; }
    /// <summary>纸箱上表面中心高度；X/Y/Z共同表示纸箱上表面中心点。</summary>
    public int Z { get; set; }
    public int Length { get; set; }
    public int Width { get; set; }
    public int Height { get; set; }
    /// <summary>1表示输入长度方向沿X，2表示平面旋转90°。</summary>
    public int Orientation { get; set; }
    public int Weight { get; set; }
    public bool SupportColumn { get; set; }
    /// <summary>顶部合并单元内从1开始的直接叠箱级别，不设三级硬上限；普通层为1。</summary>
    public int StackLevel { get; set; } = 1;
    /// <summary>与本箱底面实际接触并直接支撑本箱的纸箱放置ID。</summary>
    public List<string> SupportedByPlacementIds { get; set; } = new List<string>();
    /// <summary>与最终X/Y/Z同为纸箱顶面中心，浮点毫米；移动时Orientation保持不变。</summary>
    public ApproachPoint? ApproachPoint { get; set; }
}

public sealed class ApproachPoint
{
    public double X { get; set; }
    public double Y { get; set; }
    public double Z { get; set; }
}

public enum ApproachStatus { NotChecked, Passed, CandidateSearchExhausted, TimeLimitReached, Cancelled }

public sealed class ApproachReport
{
    public ApproachStatus Status { get; set; }
    public int CheckedCartons { get; set; }
    public long PairChecks { get; set; }
    public long CacheHits { get; set; }
    public int DirectionCandidates { get; set; }
    public int DirectionCandidatesEliminated { get; set; }
    public int SearchGroups { get; set; }
    public long SearchStates { get; set; }
    public List<CollisionConflict> Conflicts { get; set; } = new List<CollisionConflict>();
    public List<PlanIssue> PalletChanges { get; set; } = new List<PlanIssue>();
}

public sealed class LayoutQuality
{
    /// <summary>按箱体几何体积积分的高度均方根，mm；不使用重量。</summary>
    public double MaterialHeightRms { get; set; }
    public double SlabVoidRatio { get; set; }
    public double MaximumIsolation { get; set; }
    public int MaximumStackLevel { get; set; }
    public double MinimumSupportRatio { get; set; } = 1;
    public double VerticalMaterialCenter { get; set; }
    public int Height { get; set; }
    public int MinimumFeasibleHeight { get; set; }
}

public sealed class TaskStep
{
    public int Sequence { get; set; }
    public TaskStepType Type { get; set; }
    public StationKind Station { get; set; }
    public string? Sku { get; set; }
    public int Quantity { get; set; }
    public string? PalletId { get; set; }
    public int? LayerIndex { get; set; }
    public string? PlacementId { get; set; }
    public string? Details { get; set; }
}

public sealed class CollisionReport
{
    public bool Enabled { get; set; }
    public bool Valid { get; set; } = true;
    public List<CollisionConflict> Conflicts { get; set; } = new List<CollisionConflict>();
}

public sealed class CollisionConflict
{
    public PathConflictReason Reason { get; set; }
    public string PlacementId { get; set; } = string.Empty;
    public string ObstaclePlacementId { get; set; } = string.Empty;
    public string PalletId { get; set; } = string.Empty;
    public int LayerIndex { get; set; }
    public string Message { get; set; } = string.Empty;
}

/// <summary>Completed executable candidates delivered to final selection; not a global lower-bound proof.</summary>
public sealed class FeasibleHeightGroup
{
    public int FixedLayerCount { get; set; }
    public int FixedCartonCount { get; set; }
    public int ArhatStackCount { get; set; }
    public int ArhatPhysicalPalletCount { get; set; }
    public int MinimumHeight { get; set; }
    public long MinimumFoundMilliseconds { get; set; }
    public long Candidates { get; set; }
}

public sealed class FixedBlockDecision
{
    public string BlockId { get; set; } = "";
    public List<string> Skus { get; set; } = new List<string>();
    public int Cartons { get; set; }
    public bool Retained { get; set; }
    /// <summary>Retained / NotRetainedInSelectedPlan / SearchInterrupted，不把有限失败或未获选称为数学无解。</summary>
    public string Reason { get; set; } = "";
}

public sealed class SearchDiagnostics
{
    public int RetainedFixedLayerCount { get; set; }
    public int RetainedFixedCartonCount { get; set; }
    /// <summary>忽略SKU相邻性与路径的固定整层数上界，不是保证可以达到。</summary>
    public int FixedLayerUpperBound { get; set; }
    public int FixedCartonUpperBound { get; set; }
    public bool FixedRetentionOptimalityProven { get; set; }
    public List<FixedBlockDecision> FixedBlockDecisions { get; set; } = new List<FixedBlockDecision>();
    /// <summary>最终选中方案由不同SKU同尺寸四箱承托中间托盘的纸箱层数。</summary>
    public int MixedSkuSupportLayers { get; set; }
    public long CrossSkuColumnJobs { get; set; }
    public long CrossSkuColumnLayouts { get; set; }
    public long CrossSkuBlockAttempts { get; set; }
    /// <summary>新增有限分垛边界候选，不计入SKU顺序状态数。</summary>
    public long StackBoundaryCandidates { get; set; }
    public long StackBoundaryLayouts { get; set; }
    public long StackBoundaryExecutable { get; set; }
    public long StackBoundaryConsolidations { get; set; }
    public long StackBoundaryMilliseconds { get; set; }
    public PlannerSearchStrategy Strategy { get; set; }
    public string CandidateScope { get; set; } = "";
    public bool StrategyFlowCompleted { get; set; }
    public bool StateLimitReached { get; set; }
    public int InitialOrdersEvaluated { get; set; }
    public int FrozenOrderRepresentatives { get; set; }
    public int NeighborhoodOrdersEvaluated { get; set; }
    public long TopCatalogParents { get; set; }
    public long TopCatalogLayouts { get; set; }
    public long TopCombinationsEvaluated { get; set; }
    public long TopCombinationScorePrunes { get; set; }
    public long TopCatalogDominancePrunes { get; set; }
    public long TopCompactionSeedsPruned { get; set; }
    public long TopCatalogMaterialPrunes { get; set; }
    public long TopCombinationMilliseconds { get; set; }
    public long FootprintAuditRequests { get; set; }
    public long FootprintAuditRepeated { get; set; }
    public long FootprintPackingJobs { get; set; }
    public long FootprintPackingHits { get; set; }
    public long FootprintPackingCacheBytes { get; set; }
    public List<FeasibleHeightGroup> FeasibleHeightGroups { get; set; } = new List<FeasibleHeightGroup>();
    public long FirstExecutableMilliseconds { get; set; }
    public long FirstTopSavingMilliseconds { get; set; }
    public long LastImprovementMilliseconds { get; set; }
    public long PathMatricesBuilt { get; set; }
    public long PathActualPairChecks { get; set; }
    public long PathCacheEvictions { get; set; }
    public long PathCacheBytes { get; set; }
    public int PendingTopJobs { get; set; }
    public long TopWorkSlices { get; set; }
    public long UniqueTopGeometryJobs { get; set; }
    public long TopGeometryCacheHits { get; set; }
    public long TopLocalPathCacheHits { get; set; }
    public long TopSchedulingMilliseconds { get; set; }
    public long TopGeometryMilliseconds { get; set; }
    public long TopCloneMilliseconds { get; set; }
    public long TopParentCartonsDeferred { get; set; }
    public long TopParentCartonsCopied { get; set; }
    public long TopDiscardedCartonsNotCopied { get; set; }
    public long TopScoringMilliseconds { get; set; }
    public long TopPathMilliseconds { get; set; }
    public long TopReplayMilliseconds { get; set; }
    public long TopRegistrationMilliseconds { get; set; }
    public long TopLayoutAttempts { get; set; }
    public long TopLayoutsScored { get; set; }
    public long TopFullReplays { get; set; }
    public long TopReplayCacheHits { get; set; }
    public long TopReplayCacheMisses { get; set; }
    public long TopReplayCacheBytes { get; set; }
    public long TopReplayCacheEvictions { get; set; }
    public long TopReplayKeyMilliseconds { get; set; }
    public long FinalOutputReplayMilliseconds { get; set; }
    public long TopActiveContexts { get; set; }
    public long TopHeightBoundPrunes { get; set; }
    public long TopLayoutHeightPrunes { get; set; }
    public long TopPrefixPathChecks { get; set; }
    public long TopPrefixPathPrunes { get; set; }
    public long TopPrefixPathMilliseconds { get; set; }
    public long TopPrefixPairChecks { get; set; }
    public long TopPrefixPairChecksAvoided { get; set; }
    public long TopPrefixLiveBytes { get; set; }
    public long TopPrefixPeakBytes { get; set; }
    public long TopSpaceBoundChecks { get; set; }
    public long TopSpaceBoundPrunes { get; set; }
    public long TopSpaceBoundMilliseconds { get; set; }
    public int TopSpaceBoundPeakCuboids { get; set; }
    public long TopRegisteredKeyBytes { get; set; }
    public long TopRegisteredLogicalKeyBytes { get; set; }
    public long TopSnapshotLayerHits { get; set; }
    public long TopSnapshotLayerMisses { get; set; }
    public long TopSnapshotCacheBytes { get; set; }
    public long TopProgressKeyBytes { get; set; }
    public long TopMemorySampleAtMilliseconds { get; set; }
    public long TopMemorySamplesAborted { get; set; }
    public long TopMemorySamplingMilliseconds { get; set; }
    public long TopSampledParentPlans { get; set; }
    public long TopSampledParentBytes { get; set; }
    public long TopSampledGeometryBytes { get; set; }
    public long TopSampledRawKeyBytes { get; set; }
    public long TopTestedKeyReferences { get; set; }
    public long TopTestedLogicalKeyBytes { get; set; }
    public long TopTestedDistinctKeyBytes { get; set; }
    public long TopSampledContinuationBytes { get; set; }
    public long TopSampledSubscriptions { get; set; }
    public long TopPinnedUnsubscribedGeometry { get; set; }
    public long TopSampledRetainedBytes { get; set; }
    public long TopSampledRetainedPeakBytes { get; set; }
    public long TopDeepStateVisits { get; set; }
    public long TopDeepDuplicateStates { get; set; }
    public long TopDeepNewStates { get; set; }
    public long TopDeepLiveKeyBytes { get; set; }
    public long TopDeepPeakKeyBytes { get; set; }
    public long TopColumnStateVisits { get; set; }
    public long TopColumnDuplicateStates { get; set; }
    public long TopColumnNewStates { get; set; }
    public long TopColumnLiveKeyBytes { get; set; }
    public long TopColumnPeakKeyBytes { get; set; }
    public long TopColumnClonesCreated { get; set; }
    public long TopColumnClonesAvoided { get; set; }
    public long TopColumnAreaChecks { get; set; }
    public long TopColumnAreaPrunes { get; set; }
    public long TopColumnAreaMilliseconds { get; set; }
    public long TopLocalPathCacheBytes { get; set; }
    public long TopLocalPathCacheEvictions { get; set; }
    public long TopFastGeometryMilliseconds { get; set; }
    public long TopBlockGeometryMilliseconds { get; set; }
    public long TopDeepGeometryMilliseconds { get; set; }
    public long TopFixedGeometryMilliseconds { get; set; }
    public long TopCompactionGeometryMilliseconds { get; set; }
    public long TopScanPositions { get; set; }
    public long TopScanGeometryChecks { get; set; }
    public long TopScanSpatialScores { get; set; }
    public long TopScanSpatialBoundPrunes { get; set; }
    public long TopIdleGeometryCacheBytes { get; set; }
    public long TopIdleGeometryCacheEvictions { get; set; }
    public int TopRetainedGeometryJobs { get; set; }
    public long TopSourceCacheBytes { get; set; }
    public long TopSourceCacheEvictions { get; set; }
    public long TopQualityCacheHits { get; set; }
    public long TopQualityCacheMisses { get; set; }
    public long TopQualityCacheBytes { get; set; }
    public long TopStackScoreCacheHits { get; set; }
    public long TopStackScoreCacheMisses { get; set; }
    public long TopStackScoreCacheBytes { get; set; }
    public long TopStackScoreCacheEvictions { get; set; }
    public long TopColumnJobsCreated { get; set; }
    public long TopColumnCacheHits { get; set; }
    public int TopColumnActiveJobs { get; set; }
    public long TopColumnCacheBytes { get; set; }
    public long TopContinuationMilliseconds { get; set; }
    public long TopContinuationCacheHits { get; set; }
    public long TopContinuationCacheMisses { get; set; }
    public long TopContinuationCacheBytes { get; set; }
    public long TopContinuationProfilesKept { get; set; }
    public long TopContinuationProfilesPruned { get; set; }
    public int StatesEvaluated { get; set; }
    public int MaxStates { get; set; }
    public bool Truncated { get; set; }
    public bool TimeLimitReached { get; set; }
    public long MaxPlanningTimeMilliseconds { get; set; }
    public int LowerBoundArhatStackCount { get; set; }
    public int BestArhatStackCount { get; set; }
    public bool ArhatStackOptimalityProven { get; set; }
    public int LowerBoundPhysicalPalletCount { get; set; }
    public int BestPhysicalPalletCount { get; set; }
    public int PhysicalPalletOptimalityGap { get; set; }
    public bool PrimaryObjectivesProven { get; set; }
    public long OrderGenerationMilliseconds { get; set; }
    public long CandidateEvaluationMilliseconds { get; set; }
    public long TopLayerMergeMilliseconds { get; set; }
    public long TotalPlanningMilliseconds { get; set; }
    public long ApproachPlanningMilliseconds { get; set; }
    public long ExecutionValidationMilliseconds { get; set; }
    public long GeometryCacheHits { get; set; }
    public long PathCollisionCacheHits { get; set; }
    public long PathCollisionCacheMisses { get; set; }
    public long PathCollisionCacheResets { get; set; }
    public long CandidatesPrunedByIncumbent { get; set; }
    /// <summary>SKU子集DP生成并送入快速二维预评分的完整调用顺序数。</summary>
    public int SubsetDpOrdersGenerated { get; set; }
    /// <summary>在执行夹具路径搜索前完成二维代理评分的调用顺序数。</summary>
    public int SurrogateOrdersScored { get; set; }
    /// <summary>子集DP中被同终点、更优代理代价支配而未保留的前缀数；不影响后备完整枚举。</summary>
    public int SubsetDpDominatedPrefixes { get; set; }
    /// <summary>围绕已验证可执行顺序展开的确定性邻域中心数。</summary>
    public int SkuNeighborhoodsExpanded { get; set; }
    public int TopMergeCandidates { get; set; }
    public int TopMergeCandidatesEvaluated { get; set; }
    public bool Cancelled { get; set; }
    public int ParallelWorkers { get; set; } = 1;
    public string Objective { get; set; } = "executable paths, stacks, physical pallets, height window, slab void, isolation, stack level, support, material height, stable order";
}
