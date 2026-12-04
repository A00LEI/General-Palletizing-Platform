using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    // A construction problem, NEVER an executable parent. Its last pair may exceed
    // the height limit; only replacing that pair and certifying the whole order can emit it.
    internal sealed class BoundarySeed
    {
        internal CandidatePlan Parent = null!;
        internal int Target;
    }

    internal static IEnumerable<BoundarySeed> BoundarySeeds(CandidatePlan source, PlannerOptions options,
        Func<bool> stop)
    {
        if (!options.ApproachEnabled || !options.TopLayerMergeEnabled) yield break;
        for (var i = 0; i + 1 < source.Stacks.Count && !stop(); i++)
        {
            var left = source.Stacks[i]; var right = source.Stacks[i + 1];
            var tail = left.Layers.LastOrDefault(); var n = right.Layers.Count;
            if (tail == null || tail.Kind != LayerKind.Cartons || tail.IsTopMerged || n == 0) continue;
            // A: merge exactly the two original panels on opposite sides of a boundary.
            // B: join the supported prefix first, then merge the upper stack's original top pair.
            var across = n == 1 && right.Layers[0].Kind == LayerKind.Cartons &&
                !tail.IsFixedPattern && !right.Layers[0].IsFixedPattern && !right.Layers[0].IsTopMerged;
            var upperPair = FixedPatternPolicy.CanMergeTop(right);
            if (!across && !upperPair) continue;
            var baseZ = across ? tail.BaseZ : left.TotalHeight + options.Pallet.IntermediatePalletHeight + right.Layers[n - 3].BaseZ;
            var pair = across ? tail.Boxes.Concat(right.Layers[0].Boxes) :
                right.Layers[n - 3].Boxes.Concat(right.Layers[n - 1].Boxes);
            var boxes = pair.ToList();
            if (boxes.Count == 0 || (long)baseZ + boxes.Max(b => b.Height) > options.Pallet.MaxStackHeight ||
                boxes.Sum(b => (double)b.Length * b.Width * b.Height) >
                (double)options.Pallet.Length * options.Pallet.Width * (options.Pallet.MaxStackHeight - baseZ)) continue;
            var stacks = source.Stacks.Select(TopLayerMerger.CloneStack).ToList();
            if (!across && !TryPrepareTopForPallet(options.Pallet, options.ArhatCartonGap, stacks[i], source.Order, stop: stop)) continue;
            JoinBoundaryStacks(stacks, i, options.Pallet.IntermediatePalletHeight);
            yield return new BoundarySeed { Target = i, Parent = new CandidatePlan {
                Order = source.Order, Stacks = stacks, AddedPallets = source.AddedPallets,
                SavedPallets = source.SavedPallets } };
        }
    }

    private static void JoinBoundaryStacks(List<ArhatStackPlan> stacks, int index, int plateHeight)
    {
        var lower = stacks[index]; var upper = stacks[index + 1];
        lower.Layers[lower.Layers.Count - 1].HasIntermediatePalletAbove = true;
        lower.Layers.Add(new LayerPlan { Kind = LayerKind.IntermediatePallet, BaseZ = lower.TotalHeight, Height = plateHeight });
        var offset = lower.TotalHeight + plateHeight;
        foreach (var layer in upper.Layers)
        {
            layer.BaseZ += offset;
            foreach (var b in layer.Boxes) b.Z += offset;
            lower.Layers.Add(layer);
        }
        lower.TotalHeight = offset + upper.TotalHeight;
        stacks.RemoveAt(index + 1);
        for (var s = 0; s < stacks.Count; s++)
        {
            var stack = stacks[s]; stack.StackId = $"AR-{s + 1:000}";
            for (var l = 0; l < stack.Layers.Count; l++)
            {
                stack.Layers[l].LayerIndex = l;
                foreach (var b in stack.Layers[l].Boxes)
                { b.PalletId = stack.StackId; b.LayerIndex = l; b.ApproachPoint = null; }
            }
            stack.VolumeUtilization = 0; // Construction only; recomputed after certification.
        }
    }

    internal static bool BoundaryStructureValid(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<OrderLine> lines,
        PalletSpecification pallet, Func<bool> stop)
    {
        var canSupport = lines.ToDictionary(l => l.Sku, l => l.CanSupportIntermediatePallet);
        foreach (var stack in stacks)
        {
            var z = 0;
            for (var i = 0; i < stack.Layers.Count; i++)
            {
                if (stop()) return false;
                var layer = stack.Layers[i];
                if (layer.BaseZ != z || layer.LayerIndex != i || layer.Height <= 0) return false;
                if (i % 2 == 0)
                {
                    if (layer.Kind != LayerKind.Cartons || layer.Boxes.Count == 0 ||
                        layer.Boxes.Max(b => b.Z) != z + layer.Height ||
                        layer.Boxes.Any(b => b.PalletId != stack.StackId || b.LayerIndex != i)) return false;
                }
                else
                {
                    if (layer.Kind != LayerKind.IntermediatePallet || layer.Height != pallet.IntermediatePalletHeight) return false;
                    var support = stack.Layers[i - 1];
                    if (!support.HasIntermediatePalletAbove || support.IsTopMerged) return false;
                    if (!SupportPillars.Valid(support, pallet, canSupport)) return false;
                }
                z += layer.Height;
            }
            if (stack.Layers.Count % 2 == 0 || z != stack.TotalHeight || z > pallet.MaxStackHeight ||
                stack.Layers.Last().HasIntermediatePalletAbove) return false;
        }
        return !stop();
    }

    internal sealed partial class TopWorkScheduler
    {
        private readonly Queue<BoundarySeed> boundarySeeds = new Queue<BoundarySeed>();
        private readonly ExactPrefixSet boundaryRegistered = new ExactPrefixSet();
        private readonly ExactPrefixSet consolidationRegistered = new ExactPrefixSet();
        private IEnumerator<bool>? boundaryStream;
        private TopColumnMemo? boundaryColumns;
        private PlannerOptions? boundaryOptions;
        private long boundaryTicks;
        private int BoundaryPending => boundarySeeds.Count + (boundaryStream == null ? 0 : 1);

        internal void AddBoundary(BoundarySeed seed)
        {
            if (clock.IsExpired || !options.ApproachEnabled || !options.TopLayerMergeEnabled || BoundaryDominated(seed)) return;
            var key = seed.Target + "|" + ExactPlanKey(seed.Parent);
            if (!boundaryRegistered.Add(key)) return;
            boundarySeeds.Enqueue(seed);
            diagnostics.StackBoundaryCandidates++;
        }

        private bool BoundaryDominated(BoundarySeed seed)
        {
            var best = incumbent();
            if (best == null) return false;
            var count = seed.Parent.Stacks.Count;
            var pallets = CandidatePhysicalPallets(seed.Parent) - 1;
            return CompareBound(count,FixedRetention.Measure(seed.Parent.Stacks),pallets,best)>0;
        }

        private bool PumpBoundary()
        {
            if (boundaryStream == null)
            {
                if (boundarySeeds.Count == 0) return false;
                boundaryStream = SearchBoundary(boundarySeeds.Dequeue()).GetEnumerator();
            }
            var started = Stopwatch.GetTimestamp();
            try
            {
                if (!boundaryStream.MoveNext()) { boundaryStream.Dispose(); boundaryStream = null; }
            }
            finally
            {
                boundaryTicks += Stopwatch.GetTimestamp() - started;
                diagnostics.StackBoundaryMilliseconds = boundaryTicks * 1000 / Stopwatch.Frequency;
            }
            options.PlanningProgress?.Invoke("分垛边界协调", (int)Math.Min(int.MaxValue, diagnostics.StackBoundaryLayouts), -1);
            return true;
        }

        private IEnumerable<bool> SearchBoundary(BoundarySeed seed)
        {
            if (BoundaryDominated(seed) || clock.IsExpired) yield break;
            // This extra candidate family is finite in BOTH strategies; it never enters legacy DFS.
            if (boundaryOptions == null)
            {
                boundaryOptions = new OrderPlanner(options).options;
                boundaryOptions.SearchStrategy = PlannerSearchStrategy.Structured;
                boundaryColumns = new TopColumnMemo(boundaryOptions, () => clock.IsExpired, workMetrics);
            }
            var parent = seed.Parent; var target = parent.Stacks[seed.Target];
            var lower = target.Layers[target.Layers.Count - 3]; var upper = target.Layers[target.Layers.Count - 1];
            var ranks = parent.Order.Select((line, i) => (line.Sku, i)).ToDictionary(x => x.Sku, x => x.i);
            var source = lower.Boxes.Concat(upper.Boxes).OrderBy(b => ranks[b.Sku]).ThenBy(b => b.Sequence).ToList();
            var ids = source.Select((b, i) => (b.PlacementId, Id: "BT-" + i)).ToDictionary(x => x.PlacementId, x => x.Id);
            BoxPlacement Canonical(BoxPlacement original)
            {
                var b = TopLayerMerger.CloneBox(original); b.PlacementId = ids[original.PlacementId];
                b.Sequence = source.IndexOf(original) + 1; b.PalletId = "TOP"; b.LayerIndex = 0;
                b.SupportColumn = false; b.SupportedByPlacementIds.Clear(); b.ApproachPoint = null;
                return b;
            }
            var lowerBoxes = lower.Boxes.Select(Canonical).ToList(); var upperBoxes = upper.Boxes.Select(Canonical).ToList();
            var seen = new HashSet<string>(StringComparer.Ordinal);
            // Existing compact/finite-column candidates first; then fixed-bottom and block/greedy variants.
            // Stop at the first FULLY certified layout per boundary, not at a merely geometric placement.
            foreach (var phase in new[] { 0, 3, 1 })
            foreach (var raw in TopLayerMerger.LayoutSteps(lowerBoxes, upperBoxes, lower.BaseZ, boundaryOptions, ranks,
                phase, () => clock.IsExpired, () => false,
                (material, level, exhaustive, crossSku) => boundaryColumns!.Steps(material, lower.BaseZ, ranks, level, false, crossSku), workMetrics))
            {
                yield return false;
                if (clock.IsExpired || BoundaryDominated(seed)) yield break;
                if (raw == null || !seen.Add(RawKey(raw))) continue;
                diagnostics.StackBoundaryLayouts++;
                var stacks = parent.Stacks.Select(TopLayerMerger.CloneStack).ToList();
                var trial = stacks[seed.Target];
                trial.Layers.RemoveRange(trial.Layers.Count - 3, 3);
                var placed = raw.Select(TopLayerMerger.CloneBox).ToList();
                var prefix = trial.StackId + "-BOUNDARY-";
                foreach (var b in placed)
                {
                    b.PlacementId = prefix + b.PlacementId; b.PalletId = trial.StackId; b.LayerIndex = trial.Layers.Count;
                    b.SupportedByPlacementIds = b.SupportedByPlacementIds.Select(id => prefix + id).ToList();
                    b.SupportColumn = false; b.ApproachPoint = null;
                }
                trial.Layers.Add(new LayerPlan { Kind = LayerKind.Cartons, BaseZ = lower.BaseZ,
                    LayerIndex = trial.Layers.Count, Height = placed.Max(b => b.Z) - lower.BaseZ, IsTopMerged = true, Boxes = placed });
                trial.TotalHeight = placed.Max(b => b.Z);
                var candidate = CertifyBoundary(parent, stacks, parent.SavedPallets + 1, "StackBoundaryTopMerged");
                if (candidate == null) continue;
                diagnostics.StackBoundaryExecutable++;
                record(candidate);
                OfferConsolidation(candidate);
                // Untouched ORIGINAL top pairs may still save pallets. The boundary top is marked merged.
                Add(candidate);
                yield break;
            }
        }

        private CandidatePlan? CertifyBoundary(CandidatePlan source, List<ArhatStackPlan> stacks, int saved, string code)
        {
            if (clock.IsExpired) return null;
            var order = source.Order.Select(l => l.Sku).ToList();
            var before = source.Stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).GroupBy(b => b.Sku).ToDictionary(g => g.Key, g => g.Count());
            var after = stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).ToList();
            if (after.Count != before.Values.Sum() || before.Any(p => after.Count(b => b.Sku == p.Key) != p.Value) ||
                after.Select(b => b.PlacementId).Distinct().Count() != after.Count ||
                !BoundaryStructureValid(stacks, source.Order, options.Pallet, () => clock.IsExpired) ||
                !ApproachPlanner.ValidateGeometryReference(stacks, order, options, () => clock.IsExpired, out _)) return null;
            var path = ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired, collisionMemo: collision);
            if (clock.IsExpired || path.Status != ApproachStatus.Passed) return null;
            ReindexPathIds(stacks);
            if (ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired, replayOnly: true).Status != ApproachStatus.Passed || clock.IsExpired) return null;
            foreach (var s in stacks) s.VolumeUtilization = s.Layers.SelectMany(l => l.Boxes).Sum(b => (double)b.Length * b.Width * b.Height) /
                ((double)options.Pallet.Length * options.Pallet.Width * s.TotalHeight);
            var candidate = new CandidatePlan { Order = source.Order, Stacks = stacks, Approach = path,
                Collision = new CollisionReport { Enabled = true, Valid = true }, AddedPallets = source.AddedPallets,
                SavedPallets = saved, Quality = LayoutScoring.Measure(after),
                Warnings = source.Warnings.Concat(new[] { new PlanIssue { Code = code,
                    Message = "已重新协调相邻总垛边界，并重新通过整单几何、支撑与完整过渡路径重放；少垛优先，物理托盘不一定少于其他多垛方案。" } }).ToList() };
            options.ValidatedTopObserver?.Invoke(stacks, order);
            return candidate;
        }

        private void OfferConsolidation(CandidatePlan source)
        {
            if (!options.ApproachEnabled || !options.TopLayerMergeEnabled || source.Stacks.Count < 2 || clock.IsExpired) return;
            if (!consolidationRegistered.Add(ExactPlanKey(source))) return;
            // One pass over the original adjacent boundaries. No recursive top merging or arbitrary permutations.
            for (var i = 0; i + 1 < source.Stacks.Count && !clock.IsExpired; i++)
            {
                var lower = source.Stacks[i]; var upper = source.Stacks[i + 1];
                if (!upper.Layers.Any(l => l.IsTopMerged) || lower.Layers.Last().IsTopMerged ||
                    (long)lower.TotalHeight + options.Pallet.IntermediatePalletHeight + upper.TotalHeight > options.Pallet.MaxStackHeight) continue;
                var stacks = source.Stacks.Select(TopLayerMerger.CloneStack).ToList();
                if (!TryPrepareTopForPallet(options.Pallet, options.ArhatCartonGap, stacks[i], source.Order, stop: () => clock.IsExpired)) continue;
                JoinBoundaryStacks(stacks, i, options.Pallet.IntermediatePalletHeight);
                var candidate = CertifyBoundary(source, stacks, source.SavedPallets, "StacksConsolidatedAfterTopMerge");
                if (candidate == null) continue;
                diagnostics.StackBoundaryConsolidations++;
                record(candidate);
            }
        }
    }
}
