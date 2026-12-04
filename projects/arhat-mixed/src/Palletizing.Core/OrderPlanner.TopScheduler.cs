using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    /// <summary>Single-owner cooperative top work, interleaved with the existing bounded outer worker pool.</summary>
    internal sealed partial class TopWorkScheduler : IDisposable
    {
        private sealed class SharedLayout
        {
            internal readonly List<BoxPlacement> Boxes;
            internal readonly string Key;
            internal readonly int Height;
            internal SharedLayout(List<BoxPlacement> boxes, string key)
            { Boxes = boxes; Key = key; Height = boxes.Count == 0 ? 0 : boxes.Max(b => b.Z); }
        }
        private sealed class SharedGeometry
        {
            internal IEnumerator<List<BoxPlacement>?> Stream = null!;
            internal string Key = "";
            internal int Subscribers;
            internal bool Reproducible = true;
            internal readonly List<SharedLayout> Layouts = new List<SharedLayout>();
            internal readonly HashSet<string> Seen = new HashSet<string>(StringComparer.Ordinal);
            internal bool Complete;
        }
        private sealed class Context
        {
            internal LocalCatalog? Catalog;
            internal CandidatePlan Parent = null!;
            internal int StackIndex, CompletedPhases, LiveSubscriptions, MinimumPallets;
            internal long MinimumHeight;
            internal LayerPlan Lower = null!;
            internal Dictionary<string, int> Ranks = null!;
            internal List<BoxPlacement> LowerBoxes = null!, UpperBoxes = null!;
            internal bool Accepted;
            internal bool Independent;
            internal bool HasOtherMerge;
            internal readonly List<TopContinuationProfile> Continuations = new List<TopContinuationProfile>();
            internal LocalProgress Progress = null!;
            internal readonly HashSet<string> Tested = new HashSet<string>(StringComparer.Ordinal);
            internal readonly List<List<BoxPlacement>> CatalogImprovementSeeds = new List<List<BoxPlacement>>();
            internal readonly Dictionary<int, (LayoutQuality Quality, List<BoxPlacement> Raw)> Frontier =
                new Dictionary<int, (LayoutQuality, List<BoxPlacement>)>();
        }
        private sealed class LocalProgress { internal bool Accepted; }
        private sealed class LocalPathResult
        {
            internal List<BoxPlacement>? Boxes;
        }
        private sealed class CanonicalSource
        {
            internal List<BoxPlacement> Lower = null!, Upper = null!;
        }
        private sealed class Subscription
        {
            internal SharedGeometry Geometry = null!;
            internal Context Context = null!;
            internal int Cursor, Phase;
        }
        private readonly Queue<Subscription>[] queues = Enumerable.Range(0, 5).Select(_ => new Queue<Subscription>()).ToArray();
        private readonly Dictionary<string, SharedGeometry> geometry = new Dictionary<string, SharedGeometry>(StringComparer.Ordinal);
        private readonly CompletedCache<SharedGeometry> idleGeometry = new CompletedCache<SharedGeometry>(32L * 1024 * 1024);
        private readonly ExactPrefixSet registered = new ExactPrefixSet();
        private readonly TopSnapshotPool snapshots = new TopSnapshotPool();
        internal bool ShareParentSnapshots { get; set; } = true;
        internal bool HeightBoundEnabled { get; set; } = true; // Exact exhaustive reference tests only.
        internal bool CompleteHeightBoundEnabled { get; set; } // Experimental: changes adaptive Accepted stopping; off in production.
        private readonly Dictionary<string, LocalProgress> localProgress = new Dictionary<string, LocalProgress>(StringComparer.Ordinal);
        private readonly CompletedCache<LocalPathResult> localPaths = new CompletedCache<LocalPathResult>(32L * 1024 * 1024);
        private readonly CompletedCache<CanonicalSource> localSources = new CompletedCache<CanonicalSource>(16L * 1024 * 1024);
        private readonly LayoutQualityMemo qualityMemo = new LayoutQualityMemo();
        private readonly TopReplayMemo replayMemo = new TopReplayMemo();
        // Test-only reference switch; never disables the final output's independent replay.
        internal bool ReplayMemoEnabled { get; set; } = true;
        // Tests compare complete candidate streams without wall-clock batching changing arrival order.
        internal bool SingleGeometryStepPerSlice { get; set; }
        internal int StructuredNullPulseBatch { get; set; } = 64;
        internal bool RefinementDominanceEnabled { get; set; } = true;
        internal bool ShareLayoutKeys { get; set; } = true; // Reference-mode switch for exact-stream tests.
        private readonly CompletedCache<TopContinuationProfile> continuationProfiles = new CompletedCache<TopContinuationProfile>(16L * 1024 * 1024);
        private readonly TopColumnMemo columnMemo;
        private readonly PlannerOptions options;
        private readonly PlanningClock clock;
        private readonly ApproachCollisionMemo collision;
        private readonly SearchDiagnostics diagnostics;
        private readonly Action<CandidatePlan> record;
        private readonly Func<CandidatePlan?> incumbent;
        // Internal deterministic geometry-source seam for exhaustive scheduler tests; null in production.
        internal Func<int, List<BoxPlacement>, List<BoxPlacement>, int, IReadOnlyDictionary<string, int>,
            IEnumerable<List<BoxPlacement>?>>? GeometrySource { get; set; }
        private readonly int[] wheel = { 0, 0, 0, 0, 1, 1, 3, 3, 2, 4 };
        private int turn, completed;
        internal int NextPhaseIndex()
        {
            var phase = wheel[turn];
            turn = turn == wheel.Length - 1 ? 0 : turn + 1;
            return phase;
        }
        private long lastProgress;
        private readonly bool[] phaseCompletionReported = new bool[5];
        private long geometryTicks, cloneTicks, scoringTicks, pathTicks, replayTicks, registrationTicks;
        private long continuationTicks;
        private readonly long[] geometryPhaseTicks = new long[5];
        internal int Pending => BoundaryPending + queues.Sum(q => q.Count) + catalogs.Count + pendingCatalogParents.Count + (combinationStream == null ? 0 : 1);
        internal TopWorkScheduler(PlannerOptions options, PlanningClock clock, ApproachCollisionMemo collision,
            SearchDiagnostics diagnostics, Action<CandidatePlan> record, Func<CandidatePlan?> incumbent)
        { this.options = options; this.clock = clock; this.collision = collision; this.diagnostics = diagnostics; this.record = record; this.incumbent = incumbent;
            columnMemo = new TopColumnMemo(options, () => clock.IsExpired, workMetrics);
            SingleGeometryStepPerSlice = options.SearchStrategy == PlannerSearchStrategy.Structured; }

        private bool Dominated(CandidatePlan candidate)
        {
            var best = incumbent();
            if (best == null) return false;
            var saving = candidate.Stacks.Count(FixedPatternPolicy.CanMergeTop);
            var minimumPallets = CandidatePhysicalPallets(candidate) - saving;
            if (CompareBound(candidate.Stacks.Count,FixedRetention.Measure(candidate.Stacks),minimumPallets,best)>0) return true;
            // A height window can only reject branches unable to improve either primary cost.
            if (candidate.Stacks.Count != best.Stacks.Count || !SameRetention(candidate,best) || minimumPallets != CandidatePhysicalPallets(best)) return false;
            if (HeightBoundEnabled && TopHeightBound.Exceeds(candidate.Stacks, best.Quality.MinimumFeasibleHeight,
                    options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0))
            { diagnostics.TopHeightBoundPrunes++; return true; }
            return false;
        }
        internal bool DominatedForTest(CandidatePlan candidate) => Dominated(candidate);
        private bool ContextDominated(Context c)
        {
            if (c.Catalog == null) return Dominated(c.Parent);
            var best = incumbent();
            if (best == null) return false;
            var stacks = c.Parent.Stacks.Count; var bestStacks = best.Stacks.Count;
            if (stacks != bestStacks) return stacks > bestStacks;
            var retained=FixedRetention.Measure(c.Parent.Stacks).CompareTo(FixedRetention.Measure(best.Stacks));
            if(retained!=0)return retained>0;
            var pallets = CandidatePhysicalPallets(best);
            if (c.MinimumPallets != pallets) return c.MinimumPallets > pallets;
            if (HeightBoundEnabled && best.Quality.MinimumFeasibleHeight > 0 && c.MinimumHeight >
                (long)best.Quality.MinimumFeasibleHeight + (options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0))
            { diagnostics.TopHeightBoundPrunes++; return true; }
            return false;
        }
        private static int MinimumTopPallets(CandidatePlan parent) => CandidatePhysicalPallets(parent) - parent.Stacks.Count(FixedPatternPolicy.CanMergeTop);
        private bool CompleteHeightDominated(CandidatePlan parent, int minimumPallets, int height)
        {
            if (!HeightBoundEnabled) return false;
            var best = incumbent();
            if (best == null || best.Quality.MinimumFeasibleHeight <= 0 || parent.Stacks.Count != best.Stacks.Count || !SameRetention(parent,best) ||
                minimumPallets != CandidatePhysicalPallets(best)) return false;
            return height > (long)best.Quality.MinimumFeasibleHeight + (options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0);
        }
        internal bool CompleteHeightDominatedForTest(CandidatePlan parent, int height) =>
            CompleteHeightDominated(parent, MinimumTopPallets(parent), height);
        internal void Add(CandidatePlan parent)
        {
            var started = Stopwatch.GetTimestamp();
            try { Register(parent); }
            finally { registrationTicks += Stopwatch.GetTimestamp() - started; }
        }
        private void Register(CandidatePlan parent)
        {
            if (!options.ApproachEnabled || !options.TopLayerMergeEnabled) return;
            if (Dominated(parent)) { AuditCandidate(options, "register-dominated", parent); return; }
            // No eligible top means no follow-up work; avoid retaining terminal full-plan strings.
            if (!parent.Stacks.Any(FixedPatternPolicy.CanMergeTop)) return;
            var parentKey = ExactPlanKey(parent);
            if (!registered.Add(parentKey)) return;
            AuditCandidate(options, "registered", parent);
            registeredKeyBytes += StringBytes(parentKey);
            if (ShareParentSnapshots) parent = snapshots.Snapshot(parent);
            if (options.SearchStrategy == PlannerSearchStrategy.Structured && StreamCatalogParents)
            {
                // Queue immutable parents, NOT every parent's expanded layouts/subscriptions.
                // All parents are still visited; only proven incumbent bounds may reject one.
                pendingCatalogParents.Enqueue(parent);
                return;
            }
            ActivateParent(parent, parentKey);
        }
        private void ActivateParent(CandidatePlan parent, string parentKey)
        {
            LocalCatalog? catalog = null;
            if (options.SearchStrategy == PlannerSearchStrategy.Structured)
            {
                catalog = new LocalCatalog(parent);
                catalogs.Enqueue(catalog);
                diagnostics.TopCatalogParents++;
            }
            var minimumPallets = MinimumTopPallets(parent);
            var minimumHeight = catalog == null ? 0 : TopHeightBound.MinimumPossibleHeight(parent.Stacks);
            var ranks = parent.Order.Select((l, i) => (l.Sku, i)).ToDictionary(x => x.Sku, x => x.i);
            for (var index = 0; index < parent.Stacks.Count; index++)
            {
                var layers = parent.Stacks[index].Layers;
                if (!FixedPatternPolicy.CanMergeTop(parent.Stacks[index])) continue;
                var lower = layers[layers.Count - 3]; var upper = layers[layers.Count - 1];
                var c = new Context { Parent = parent, StackIndex = index, Lower = lower, MinimumPallets = minimumPallets,
                    MinimumHeight = minimumHeight, Catalog = catalog };
                c.HasOtherMerge = parent.Stacks.Where((s, i) => i != index).Any(FixedPatternPolicy.CanMergeTop);
                var source = lower.Boxes.Concat(upper.Boxes).OrderBy(b => ranks[b.Sku])
                    .ThenBy(b => b.Sequence).ThenBy(b => b.PlacementId, StringComparer.Ordinal).ToList();
                var map = source.Select((b, i) => (b, Id: "T" + i.ToString("D5"))).ToDictionary(x => x.b.PlacementId, x => x.Id);
                c.Ranks = source.Select(b => b.Sku).Distinct().ToDictionary(sku => sku, sku => ranks[sku]);
                BoxPlacement Canonical(BoxPlacement original)
                {
                    var b = TopLayerMerger.CloneBox(original);
                    b.PlacementId = map[original.PlacementId]; b.Sequence = int.Parse(b.PlacementId.Substring(1)) + 1;
                    b.PalletId = "TOP"; b.LayerIndex = 0; b.StackLevel = 1; b.SupportColumn = false;
                    b.SupportedByPlacementIds.Clear(); b.ApproachPoint = null;
                    return b;
                }
                c.LowerBoxes = lower.Boxes.Select(Canonical).ToList();
                c.UpperBoxes = upper.Boxes.Select(Canonical).ToList();
                // All swept bodies stay above the lower base plane: earlier layers cannot affect this local problem.
                // Otherwise include the full external context; never assume this for a gripper extending below that plane.
                var independent = source.All(b => b.Height + options.Gripper!.ContactHeight - options.Gripper.ClearanceZ >= 0);
                c.Independent = independent;
                var progressKey = LocalKey(c, 0) + (independent ? "" : "|" + parentKey + "|" + index);
                if (!localProgress.TryGetValue(progressKey, out var progress))
                { localProgress[progressKey] = progress = new LocalProgress(); progressKeyBytes += StringBytes(progressKey); }
                c.Progress = progress;
                var sourceKey = LocalKey(c, 3);
                if (localSources.TryGet(sourceKey, out var sharedSource))
                { c.LowerBoxes = sharedSource.Lower; c.UpperBoxes = sharedSource.Upper; }
                else localSources.Put(sourceKey, new CanonicalSource { Lower = c.LowerBoxes, Upper = c.UpperBoxes },
                    EstimateBoxes(c.LowerBoxes) + EstimateBoxes(c.UpperBoxes));
                for (var phase = 0; phase < 4; phase++)
                {
                    if (options.SearchStrategy == PlannerSearchStrategy.Structured && phase == 2) continue;
                    var p = phase;
                    var key = LocalKey(c, phase);
                    if (phase == 2 && !independent) key += "|" + parentKey + "|" + index;
                    if (!AcquireGeometry(key, out var g))
                    {
                        g = new SharedGeometry { Key = key, Reproducible = p != 2,
                            Stream = CreateGeometryStream(p, c.LowerBoxes, c.UpperBoxes, lower.BaseZ, c.Ranks, progress) };
                        geometry.Add(key, g);
                        diagnostics.UniqueTopGeometryJobs++;
                    }
                    else diagnostics.TopGeometryCacheHits++;
                    g.Subscribers++;
                    RetainContext(c);
                    queues[phase].Enqueue(new Subscription { Context = c, Geometry = g, Phase = phase });
                    diagnostics.TopMergeCandidates++;
                }
            }
        }
        internal void Pump(int milliseconds)
        {
            var watch = Stopwatch.StartNew();
            do
            {
                if (clock.IsExpired || Pending == 0) break;
                if (PumpBoundary()) continue;
                Subscription? job = null;
                for (var attempt = 0; attempt < wheel.Length; attempt++)
                {
                    var q = queues[NextPhaseIndex()];
                    if (q.Count > 0) { job = q.Dequeue(); break; }
                }
                if (job == null)
                {
                    if (!PumpCombination() && !ActivateNextCatalog()) break;
                    continue;
                }
                diagnostics.TopWorkSlices++;
                var g = job.Geometry; var c = job.Context;
                if (ContextDominated(c)) { completed++; ReleaseGeometry(g); ReleaseContext(c); continue; } // Immutable base and at most one saving per eligible stack.
                if (job.Cursor == g.Layouts.Count && !g.Complete)
                {
                    var geometryStarted = Stopwatch.GetTimestamp();
                    var slice = Stopwatch.StartNew();
                    var pulseCount = 0;
                    do
                    {
                        if (!g.Stream.MoveNext())
                        {
                            if (!clock.IsExpired) { g.Complete = true; g.Stream.Dispose(); g.Stream = null!; g.Seen.Clear(); }
                            break;
                        }
                        if (g.Stream.Current != null)
                        {
                            var raw = g.Stream.Current;
                            var rawKey = RawKey(raw);
                            if (g.Seen.Add(rawKey) && ValidLocal(raw, c))
                                g.Layouts.Add(new SharedLayout(raw.Select(TopLayerMerger.CloneBox).ToList(), rawKey));
                            if (job.Phase != 0 || c.Catalog != null) break;
                        }
                        pulseCount++;
                    } while (!clock.IsExpired && (c.Catalog != null
                        ? pulseCount < StructuredNullPulseBatch
                        : !SingleGeometryStepPerSlice && slice.ElapsedMilliseconds < 2));
                    var usedTicks = Stopwatch.GetTimestamp() - geometryStarted;
                    geometryTicks += usedTicks;
                    geometryPhaseTicks[job.Phase] += usedTicks;
                }
                if (job.Phase == 0)
                    while (!clock.IsExpired && job.Cursor < g.Layouts.Count) AcceptLayout(c, g.Layouts[job.Cursor++]);
                else if (job.Cursor < g.Layouts.Count) AcceptLayout(c, g.Layouts[job.Cursor++]);
                var phaseCompleted = g.Complete && job.Cursor == g.Layouts.Count;
                if (phaseCompleted)
                {
                    completed++; diagnostics.TopMergeCandidatesEvaluated++;
                    if (job.Phase < 4 && ++c.CompletedPhases == (options.SearchStrategy == PlannerSearchStrategy.Structured ? 3 : 4) && options.TopQualityEnabled)
                        AddCompaction(c);
                    ReleaseGeometry(g);
                    ReleaseContext(c);
                }
                else queues[job.Phase].Enqueue(job);
                var stage = job.Phase == 0 ? "顶部快速合并" : job.Phase == 2 ? "顶部深度回溯" : "顶部质量精排";
                if (clock.ElapsedMilliseconds - lastProgress >= 100 || Pending == 0 ||
                    phaseCompleted && !phaseCompletionReported[job.Phase])
                {
                    if (phaseCompleted) phaseCompletionReported[job.Phase] = true;
                    lastProgress = clock.ElapsedMilliseconds;
                    options.PlanningProgress?.Invoke(stage, completed, diagnostics.TopMergeCandidates);
                }
            } while (watch.ElapsedMilliseconds < milliseconds);
            diagnostics.TopSchedulingMilliseconds += watch.ElapsedMilliseconds;
            diagnostics.PendingTopJobs = Pending;
            diagnostics.TopGeometryMilliseconds = geometryTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopCloneMilliseconds = cloneTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopScoringMilliseconds = scoringTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopPathMilliseconds = pathTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopReplayMilliseconds = replayTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopRegistrationMilliseconds = registrationTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopLocalPathCacheBytes = localPaths.Bytes;
            diagnostics.TopLocalPathCacheEvictions = localPaths.Evictions;
            diagnostics.TopFastGeometryMilliseconds = geometryPhaseTicks[0] * 1000 / Stopwatch.Frequency;
            diagnostics.TopBlockGeometryMilliseconds = geometryPhaseTicks[1] * 1000 / Stopwatch.Frequency;
            diagnostics.TopDeepGeometryMilliseconds = geometryPhaseTicks[2] * 1000 / Stopwatch.Frequency;
            diagnostics.TopFixedGeometryMilliseconds = geometryPhaseTicks[3] * 1000 / Stopwatch.Frequency;
            diagnostics.TopCompactionGeometryMilliseconds = geometryPhaseTicks[4] * 1000 / Stopwatch.Frequency;
            diagnostics.TopScanPositions = workMetrics.ScanPositions;
            diagnostics.TopScanGeometryChecks = workMetrics.ScanGeometryChecks;
            diagnostics.TopScanSpatialScores = workMetrics.ScanSpatialScores;
            diagnostics.TopScanSpatialBoundPrunes = workMetrics.ScanSpatialBoundPrunes;
            diagnostics.TopIdleGeometryCacheBytes = idleGeometry.Bytes;
            diagnostics.TopIdleGeometryCacheEvictions = idleGeometry.Evictions;
            diagnostics.TopRetainedGeometryJobs = geometry.Count;
            diagnostics.TopSourceCacheBytes = localSources.Bytes;
            diagnostics.TopSourceCacheEvictions = localSources.Evictions;
            diagnostics.TopQualityCacheHits = qualityMemo.Hits;
            diagnostics.TopQualityCacheMisses = qualityMemo.Misses;
            diagnostics.TopQualityCacheBytes = qualityMemo.Bytes;
            diagnostics.TopStackScoreCacheHits = qualityMemo.StackHits;
            diagnostics.TopStackScoreCacheMisses = qualityMemo.StackMisses;
            diagnostics.TopStackScoreCacheBytes = qualityMemo.StackBytes;
            diagnostics.TopStackScoreCacheEvictions = qualityMemo.StackEvictions;
            diagnostics.TopReplayCacheHits = replayMemo.Hits;
            diagnostics.TopReplayCacheMisses = replayMemo.Misses;
            diagnostics.TopReplayCacheBytes = replayMemo.Bytes;
            diagnostics.TopReplayCacheEvictions = replayMemo.Evictions;
            diagnostics.TopReplayKeyMilliseconds = replayMemo.KeyTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopColumnJobsCreated = columnMemo.Created;
            diagnostics.TopColumnCacheHits = columnMemo.Hits;
            diagnostics.TopColumnActiveJobs = columnMemo.ActiveCount;
            diagnostics.TopColumnCacheBytes = columnMemo.CacheBytes;
            diagnostics.FootprintAuditRequests = columnMemo.Footprints.AuditRequests;
            diagnostics.FootprintAuditRepeated = columnMemo.Footprints.AuditRepeated;
            diagnostics.FootprintPackingJobs = columnMemo.Footprints.Created;
            diagnostics.FootprintPackingHits = columnMemo.Footprints.Hits;
            diagnostics.FootprintPackingCacheBytes = columnMemo.Footprints.CacheBytes;
            diagnostics.TopContinuationMilliseconds = continuationTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopContinuationCacheBytes = continuationProfiles.Bytes;
            SampleMemory();
        }
        // Separate factory scope is deliberate: suspended iterators must not capture Context or Parent.
        private IEnumerator<List<BoxPlacement>?> CreateGeometryStream(int phase, List<BoxPlacement> lower,
            List<BoxPlacement> upper, int baseZ, IReadOnlyDictionary<string, int> ranks, LocalProgress progress)
            => (GeometrySource != null ? GeometrySource(phase, lower, upper, baseZ, ranks) :
                TopLayerMerger.LayoutSteps(lower, upper, baseZ, options, ranks, phase, () => clock.IsExpired,
                    phase == 2 ? (Func<bool>)(() => progress.Accepted) : (() => false),
                    (material, level, exhaustive, crossSku) => columnMemo.Steps(material, baseZ, ranks, level, exhaustive, crossSku), workMetrics)).GetEnumerator();
        private bool ValidLocal(List<BoxPlacement> raw, Context c)
        {
            var stack = new ArhatStackPlan { StackId = "TOP", Layers = new List<LayerPlan> {
                new LayerPlan { Kind = LayerKind.Cartons, BaseZ = c.Lower.BaseZ, Boxes = raw } } };
            return ApproachPlanner.ValidateGeometry(new[] { stack }, c.Ranks.OrderBy(x => x.Value).Select(x => x.Key).ToList(),
                options, () => clock.IsExpired, out _);
        }
        private void AddCompaction(Context c)
        {
            var seeds = c.Catalog == null ? c.Frontier.Values.Select(v => v.Raw) : c.CatalogImprovementSeeds;
            if (c.Catalog != null && RefinementDominanceEnabled && options.QualityPolicy == QualityPolicy.LowFirst)
            {
                var volume = c.Parent.Stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
                    .Sum(b => (double)b.Length * b.Width * b.Height);
                var selected = TopRefinementDominance.Select(c.CatalogImprovementSeeds, volume,
                    options.Pallet.MaxStackHeight, () => clock.IsExpired);
                if (clock.IsExpired) return;
                diagnostics.TopCompactionSeedsPruned += c.CatalogImprovementSeeds.Count - selected.Count;
                seeds = selected;
            }
            foreach (var raw in seeds.ToArray())
            {
                if (clock.IsExpired) return;
                var key = "compact|" + RankKey(c) + "|" + RawKey(raw) + "|" + c.Lower.BaseZ;
                if (c.Catalog != null && !c.Independent) key += "|context:" + ExactPlanKey(c.Parent) + "|" + c.StackIndex;
                if (!AcquireGeometry(key, out var g))
                {
                    g = new SharedGeometry { Key = key, Reproducible = c.Catalog != null,
                        Stream = c.Catalog == null ? CreateCompactionStream(raw, c.Lower.BaseZ, c.Ranks)
                        : CreateCatalogCompactionStream(c, raw) };
                    geometry.Add(key, g);
                }
                g.Subscribers++;
                RetainContext(c);
                queues[4].Enqueue(new Subscription { Context = c, Geometry = g, Phase = 4 });
                diagnostics.TopMergeCandidates++;
            }
        }
        private IEnumerator<List<BoxPlacement>?> CreateCompactionStream(List<BoxPlacement> raw, int baseZ,
            IReadOnlyDictionary<string, int> ranks)
            => LayoutScoring.CompactSteps(raw, options.Pallet, boxes => ApproachPlanner.ValidateGeometry(
                new[] { new ArhatStackPlan { StackId = "TOP", Layers = new List<LayerPlan> {
                    new LayerPlan { Kind = LayerKind.Cartons, BaseZ = baseZ, Boxes = boxes } } } },
                ranks.OrderBy(p => p.Value).Select(p => p.Key).ToList(), options, () => clock.IsExpired, out _),
                () => clock.IsExpired, options.QualityPolicy).GetEnumerator();
        private void AcceptLayout(Context c, SharedLayout layout)
        {
            if (c.Catalog != null) { AcceptCatalogLayout(c, layout); return; }
            var raw = layout.Boxes;
            diagnostics.TopLayoutAttempts++;
            if (clock.IsExpired) return;
            // The merged target's Z is now final, even if other stacks still need their own merge.
            // Reject before cloning/scoring/path work; never use this window when primary costs can improve.
            if (CompleteHeightBoundEnabled && CompleteHeightDominated(c.Parent, c.MinimumPallets, layout.Height))
            { diagnostics.TopLayoutHeightPrunes++; return; }
            var rawKey = ShareLayoutKeys ? layout.Key : RawKey(raw);
            if (!c.Tested.Add(rawKey)) return;
            var cloneStarted = Stopwatch.GetTimestamp();
            var copy = new TopTrialCopy(c.Parent.Stacks, c.StackIndex);
            var stacks = copy.Stacks;
            var trial = copy.Target;
            diagnostics.TopParentCartonsDeferred += copy.SharedCartons;
            diagnostics.TopDiscardedCartonsNotCopied += copy.DiscardedCartons;
            var boxes = raw.Select(TopLayerMerger.CloneBox).ToList();
            var prefix = trial.StackId + "-TOP-";
            foreach (var b in boxes)
            {
                b.PlacementId = prefix + b.PlacementId; b.PalletId = trial.StackId; b.LayerIndex = c.Lower.LayerIndex;
                b.SupportedByPlacementIds = b.SupportedByPlacementIds.Select(id => prefix + id).ToList();
            }
            trial.Layers.Add(new LayerPlan { Kind = LayerKind.Cartons, BaseZ = c.Lower.BaseZ,
                LayerIndex = c.Lower.LayerIndex, Height = boxes.Max(b => b.Z) - c.Lower.BaseZ, IsTopMerged = true, Boxes = boxes });
            trial.TotalHeight = boxes.Max(b => b.Z);
            trial.VolumeUtilization = trial.Layers.SelectMany(l => l.Boxes).Sum(b => (double)b.Length * b.Width * b.Height) /
                ((double)options.Pallet.Length * options.Pallet.Width * trial.TotalHeight);
            cloneTicks += Stopwatch.GetTimestamp() - cloneStarted;
            var scoreStarted = Stopwatch.GetTimestamp();
            var quality = qualityMemo.TryMeasure(stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes), () => clock.IsExpired);
            scoringTicks += Stopwatch.GetTimestamp() - scoreStarted;
            diagnostics.TopLayoutsScored++;
            if (quality == null) return; // Interrupted scoring is not a complete candidate or cache entry.
            // Final-result scores are not continuation dominance: another stack can change the ratio denominator.
            TopContinuationProfile? continuation = null;
            if (c.HasOtherMerge)
            {
                var profileStarted = Stopwatch.GetTimestamp();
                try
                {
                var profileKey = rawKey;
                if (!continuationProfiles.TryGet(profileKey, out continuation!))
                {
                    diagnostics.TopContinuationCacheMisses++;
                    continuation = TopContinuationProfile.Create(raw, () => clock.IsExpired);
                    if (continuation == null) return;
                    continuationProfiles.Put(profileKey, continuation, continuation.Bytes);
                }
                else diagnostics.TopContinuationCacheHits++;
                if (c.Continuations.Any(p => p.Dominates(continuation, options.QualityPolicy)))
                { diagnostics.TopContinuationProfilesPruned++; return; }
                }
                finally { continuationTicks += Stopwatch.GetTimestamp() - profileStarted; }
            }
            else if (c.Frontier.TryGetValue(quality.Height, out var certified) &&
                LayoutScoring.Compare(quality, certified.Quality, options.QualityPolicy) >= 0) return;
            // Score/profile operations above are read-only. Both path branches below may rewrite any carton.
            var detachStarted = Stopwatch.GetTimestamp();
            copy.DetachForExecution();
            cloneTicks += Stopwatch.GetTimestamp() - detachStarted;
            diagnostics.TopParentCartonsCopied += copy.SharedCartons;
            var order = c.Parent.Order.Select(l => l.Sku).ToList();
            ApproachReport path;
            var pathStarted = Stopwatch.GetTimestamp();
            try
            {
            if (c.Independent)
            {
                var localKey = RankKey(c) + "|" + c.Lower.BaseZ + "|" + rawKey;
                List<BoxPlacement>? local;
                if (!localPaths.TryGet(localKey, out var cachedPath))
                {
                    local = raw.Select(TopLayerMerger.CloneBox).ToList();
                    var localStack = new ArhatStackPlan { StackId = "TOP", Layers = new List<LayerPlan> {
                        new LayerPlan { Kind = LayerKind.Cartons, BaseZ = c.Lower.BaseZ, Boxes = local } } };
                    var check = ApproachPlanner.Plan(new[] { localStack }, c.Ranks.OrderBy(x => x.Value).Select(x => x.Key).ToList(),
                        options, () => clock.IsExpired, collisionMemo: collision);
                    if (check.Status != ApproachStatus.Passed)
                    {
                        if (!clock.IsExpired && check.Status == ApproachStatus.CandidateSearchExhausted)
                            localPaths.Put(localKey, new LocalPathResult(), 32);
                        return;
                    }
                    localPaths.Put(localKey, new LocalPathResult { Boxes = local }, EstimateBoxes(local));
                }
                else { diagnostics.TopLocalPathCacheHits++; local = cachedPath.Boxes; }
                if (local == null) return;
                var pathById = local.ToDictionary(b => prefix + b.PlacementId);
                foreach (var b in boxes) { b.Sequence = pathById[b.PlacementId].Sequence; b.ApproachPoint = pathById[b.PlacementId].ApproachPoint; }
                var rank = order.Select((sku, i) => (sku, i)).ToDictionary(x => x.sku, x => x.i);
                var sorted = stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
                    .OrderBy(b => rank[b.Sku]).ThenBy(b => b.PalletId, StringComparer.Ordinal)
                    .ThenBy(b => b.LayerIndex).ThenBy(b => b.Sequence).ToList();
                for (var i = 0; i < sorted.Count; i++) sorted[i].Sequence = i + 1;
                path = new ApproachReport { Status = ApproachStatus.Passed, CheckedCartons = sorted.Count };
            }
            else path = ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired, collisionMemo: collision);
            }
            finally { pathTicks += Stopwatch.GetTimestamp() - pathStarted; }
            if (path.Status != ApproachStatus.Passed) return;
            ReindexPathIds(stacks);
            var replayWatch = Stopwatch.StartNew();
            var replayStarted = Stopwatch.GetTimestamp();
            var oldReplays = replayMemo.Replays;
            var replayStatus = ReplayMemoEnabled ? replayMemo.Check(stacks, order, options, () => clock.IsExpired)
                : ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired, replayOnly: true).Status;
            replayTicks += Stopwatch.GetTimestamp() - replayStarted;
            diagnostics.TopFullReplays += ReplayMemoEnabled ? replayMemo.Replays - oldReplays : 1;
            if (replayStatus != ApproachStatus.Passed) return;
            replayWatch.Stop();
            options.ValidatedTopObserver?.Invoke(stacks, order);
            path.PalletChanges = c.Parent.Approach.PalletChanges;
            var candidate = new CandidatePlan { Order = c.Parent.Order, Stacks = stacks, Approach = path,
                Collision = new CollisionReport { Enabled = options.CollisionEnabled, Valid = true },
                AddedPallets = c.Parent.AddedPallets, SavedPallets = c.Parent.SavedPallets + 1,
                Warnings = new List<PlanIssue>(c.Parent.Warnings),
                ValidationMilliseconds = c.Parent.ValidationMilliseconds + replayWatch.ElapsedMilliseconds,
                Quality = quality };
            c.Accepted = true;
            c.Progress.Accepted = true;
            AuditCandidate(options, "top-accepted", candidate);
            if (continuation != null)
            {
                c.Continuations.RemoveAll(p => continuation.Dominates(p, options.QualityPolicy));
                c.Continuations.Add(continuation); // Only a complete path + independent replay can certify dominance.
                diagnostics.TopContinuationProfilesKept++;
            }
            var height = candidate.Quality.Height;
            var improvesHeightFrontier = !c.Frontier.TryGetValue(height, out var old) || LayoutScoring.Compare(candidate.Quality, old.Quality, options.QualityPolicy) < 0;
            if (improvesHeightFrontier)
                c.Frontier[height] = (candidate.Quality, raw);
            var hmin = c.Frontier.Keys.Min();
            foreach (var h in c.Frontier.Keys.Where(h => h > hmin + (options.TopQualityEnabled ? options.TopQualityHeightAllowance : 0)).ToList())
                c.Frontier.Remove(h);
            record(candidate);
            OfferConsolidation(candidate);
            if (c.HasOtherMerge || improvesHeightFrontier && c.Frontier.ContainsKey(height))
                Add(candidate); // Retain incomparable continuation profiles even when the current final score is worse.
        }
        private static string RawKey(IEnumerable<BoxPlacement> boxes) => string.Join(";", boxes.OrderBy(b => b.PlacementId, StringComparer.Ordinal)
            .Select(b => $"{b.PlacementId}:{b.Sku},{b.X},{b.Y},{b.Z},{b.Length},{b.Width},{b.Height},{b.Orientation},{b.StackLevel}[{string.Join(",", b.SupportedByPlacementIds)}]"));
        private static string RankKey(Context c) => string.Join(";", c.Ranks.OrderBy(p => p.Value)
            .Select(p => p.Key.Length + ":" + p.Key));
        private static long EstimateBoxes(IReadOnlyList<BoxPlacement> boxes) => 64L + boxes.Sum(b =>
            256L + 2L * (b.PlacementId.Length + b.Sku.Length + b.PalletId.Length) +
            b.SupportedByPlacementIds.Sum(id => 24L + 2L * id.Length));
        private bool AcquireGeometry(string key, out SharedGeometry g)
        {
            if (geometry.TryGetValue(key, out g!)) return true;
            if (!idleGeometry.TryGet(key, out g!)) return false;
            idleGeometry.Remove(key);
            geometry.Add(key, g);
            return true;
        }
        private void ReleaseGeometry(SharedGeometry g)
        {
            if (--g.Subscribers != 0 || !g.Complete || !g.Reproducible) return;
            // Only completed, fully unsubscribed results can be evicted. A paused DFS retains
            // its cursor AND emitted layouts, even if its current subscribers were dominated.
            // Adaptive DFS results are pinned too: a later Accepted flag could change a rerun's output.
            geometry.Remove(g.Key);
            idleGeometry.Put(g.Key, g, 128L + g.Layouts.Sum(l => EstimateBoxes(l.Boxes) + StringBytes(l.Key) + 32));
        }
        private string LocalKey(Context c, int phase)
        {
            return TopGeometryKey.Create(phase, c.Lower.BaseZ, c.LowerBoxes, c.UpperBoxes,
                normalizeJointRectangles: options.SearchStrategy == PlannerSearchStrategy.Structured) +
                "|rank-gaps:" + ContinuousGeometryRuns.RankGaps(c.LowerBoxes.Concat(c.UpperBoxes),c.Ranks);
        }
        internal static string ExactPlanKey(CandidatePlan p) => OrderKey(p.Order) + "|" +
            string.Join("/", p.Stacks.Select(s => s.StackId + ":" + string.Join(";", s.Layers.Select(l =>
                $"{l.Kind},{l.BaseZ},{l.Height},{l.IsFixedPattern},{l.FixedPatternBlockId},{l.IsTopMerged}:" +
                string.Join(";", l.Boxes.OrderBy(b => b.Sku, StringComparer.Ordinal).ThenBy(b => b.Z).ThenBy(b => b.Y).ThenBy(b => b.X)
                    .Select(b => $"{b.Sku},{b.X},{b.Y},{b.Z},{b.Length},{b.Width},{b.Height},{b.Orientation},{b.StackLevel},{b.SupportColumn}"))))));
        public void Dispose()
        {
            boundaryStream?.Dispose();
            boundaryColumns?.Dispose();
            boundarySeeds.Clear();
            combinationStream?.Dispose();
            catalogs.Clear();
            pendingCatalogParents.Clear();
            foreach (var g in geometry.Values) g.Stream?.Dispose();
            columnMemo.Dispose();
            geometry.Clear();
            activeContexts.Clear();
            activeLayers.Clear();
            activeParents.Clear(); activeParentBytes = 0;
        }
    }
}
