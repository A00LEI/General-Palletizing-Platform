using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    internal sealed partial class TopWorkScheduler
    {
        // Exactly one catalog per ORIGINAL parent. Local acceptance never registers a
        // derived full order or merges an already merged top with a third original layer.
        private sealed class LocalCatalog
        {
            internal readonly CandidatePlan Parent;
            internal readonly List<ArhatStackPlan>[] Choices;
            internal LocalCatalog(CandidatePlan parent)
            {
                Parent = parent;
                Choices = parent.Stacks.Select(s => new List<ArhatStackPlan> { s }).ToArray();
            }
        }
        private readonly Queue<LocalCatalog> catalogs = new Queue<LocalCatalog>();
        private readonly Queue<CandidatePlan> pendingCatalogParents = new Queue<CandidatePlan>();
        internal bool StreamCatalogParents { get; set; } = true; // Eager reference is test-only.
        private bool ActivateNextCatalog()
        {
            if (pendingCatalogParents.Count == 0 || clock.IsExpired) return false;
            var parent = pendingCatalogParents.Dequeue();
            if (!Dominated(parent)) ActivateParent(parent, ExactPlanKey(parent));
            return true;
        }
        private IEnumerator<bool>? combinationStream;
        // Only independently replayed complete combinations can populate this frontier.
        // Preserve potential-height representatives too: they feed the frozen SKU discovery.
        private readonly Dictionary<string, LayoutQuality> certifiedCombinations = new Dictionary<string, LayoutQuality>(StringComparer.Ordinal);
        internal bool CatalogScorePruningEnabled { get; set; } = true;
        internal bool CatalogLocalDominanceEnabled { get; set; } = true;
        private long combinationTicks;

        private void AcceptCatalogLayout(Context c, SharedLayout layout)
        {
            diagnostics.TopLayoutAttempts++;
            if (clock.IsExpired || !c.Tested.Add(layout.Key)) return;
            var raw = layout.Boxes;
            List<BoxPlacement> local;
            var pathStarted = Stopwatch.GetTimestamp();
            try
            {
                local = raw.Select(TopLayerMerger.CloneBox).ToList();
                if (c.Independent)
                {
                    var key = RankKey(c) + "|" + c.Lower.BaseZ + "|" + layout.Key;
                    if (localPaths.TryGet(key, out var cached))
                    {
                        diagnostics.TopLocalPathCacheHits++;
                        if (cached.Boxes == null) return;
                        local = cached.Boxes;
                    }
                    else
                    {
                        var stack = new ArhatStackPlan { StackId = "TOP", Layers = new List<LayerPlan> {
                            new LayerPlan { Kind = LayerKind.Cartons, BaseZ = c.Lower.BaseZ, Boxes = local } } };
                        var report = ApproachPlanner.Plan(new[] { stack }, c.Ranks.OrderBy(p => p.Value).Select(p => p.Key).ToList(),
                            options, () => clock.IsExpired, collisionMemo: collision);
                        if (report.Status != ApproachStatus.Passed)
                        {
                            if (!clock.IsExpired && report.Status == ApproachStatus.CandidateSearchExhausted)
                                localPaths.Put(key, new LocalPathResult(), 32);
                            return;
                        }
                        localPaths.Put(key, new LocalPathResult { Boxes = local }, EstimateBoxes(local));
                    }
                }
            }
            finally { pathTicks += Stopwatch.GetTimestamp() - pathStarted; }
            if (clock.IsExpired) return;
            var trial = MaterializeLocal(c, local, !c.Independent);
            if (!c.Independent)
            {
                // No local certificate when the tool crosses the base plane. Include all
                // unchanged layers from this stack; complete combinations are checked again.
                pathStarted = Stopwatch.GetTimestamp();
                var check = ApproachPlanner.Plan(new[] { trial }, c.Parent.Order.Select(l => l.Sku).ToList(),
                    options, () => clock.IsExpired, collisionMemo: collision);
                pathTicks += Stopwatch.GetTimestamp() - pathStarted;
                if (check.Status != ApproachStatus.Passed) return;
            }
            var scoreStarted = Stopwatch.GetTimestamp();
            var quality = qualityMemo.TryMeasure(raw, () => clock.IsExpired);
            scoringTicks += Stopwatch.GetTimestamp() - scoreStarted;
            if (quality == null || clock.IsExpired) return;
            diagnostics.TopLayoutsScored++;
            c.Catalog!.Choices[c.StackIndex].Add(trial);
            diagnostics.TopCatalogLayouts++;
            c.CatalogImprovementSeeds.Add(raw);
            c.Accepted = c.Progress.Accepted = true;
            // This frontier seeds one improvement pass only; it NEVER filters the catalog
            // or decides the order-wide Hmin+25 window on an isolated stack.
            if (!c.Frontier.TryGetValue(quality.Height, out var previous) ||
                LayoutScoring.Compare(quality, previous.Quality, options.QualityPolicy) < 0)
                c.Frontier[quality.Height] = (quality, raw);
        }

        private ArhatStackPlan MaterializeLocal(Context c, IReadOnlyList<BoxPlacement> raw, bool detachPrefix = true)
        {
            var original = c.Parent.Stacks[c.StackIndex];
            var trial = new ArhatStackPlan { StackId = original.StackId,
                Layers = original.Layers.Take(original.Layers.Count - 3)
                    .Select(l => detachPrefix ? TopLayerMerger.CloneLayer(l) : l).ToList() };
            var boxes = raw.Select(TopLayerMerger.CloneBox).ToList();
            var prefix = original.StackId + "-TOP-";
            foreach (var box in boxes)
            {
                box.PlacementId = prefix + box.PlacementId;
                box.PalletId = original.StackId;
                box.LayerIndex = c.Lower.LayerIndex;
                box.SupportedByPlacementIds = box.SupportedByPlacementIds.Select(id => prefix + id).ToList();
            }
            trial.TotalHeight = boxes.Max(b => b.Z);
            trial.Layers.Add(new LayerPlan { Kind = LayerKind.Cartons, BaseZ = c.Lower.BaseZ,
                LayerIndex = c.Lower.LayerIndex, Height = trial.TotalHeight - c.Lower.BaseZ, IsTopMerged = true, Boxes = boxes });
            trial.VolumeUtilization = trial.Layers.SelectMany(l => l.Boxes).Sum(b => (double)b.Length * b.Width * b.Height) /
                ((double)options.Pallet.Length * options.Pallet.Width * trial.TotalHeight);
            return trial;
        }

        private IEnumerator<List<BoxPlacement>?> CreateCatalogCompactionStream(Context c, List<BoxPlacement> raw)
        {
            bool Valid(List<BoxPlacement> boxes)
            {
                if (clock.IsExpired) return false;
                var trial = c.Independent ? new ArhatStackPlan { StackId = "TOP", Layers = new List<LayerPlan> {
                    new LayerPlan { Kind = LayerKind.Cartons, BaseZ = c.Lower.BaseZ, Boxes = boxes.Select(TopLayerMerger.CloneBox).ToList() } } }
                    : MaterializeLocal(c, boxes);
                var order = c.Independent ? c.Ranks.OrderBy(p => p.Value).Select(p => p.Key).ToList() : c.Parent.Order.Select(l => l.Sku).ToList();
                return ApproachPlanner.Plan(new[] { trial }, order, options, () => clock.IsExpired,
                    collisionMemo: collision).Status == ApproachStatus.Passed && !clock.IsExpired;
            }
            return LayoutScoring.CompactSteps(raw, options.Pallet, Valid, () => clock.IsExpired, options.QualityPolicy,
                rejectSolidIntersections: true).GetEnumerator();
        }

        // Called only while no geometry/compaction subscription remains. An iterator of
        // references enumerates the product; no queue of cloned complete orders is retained.
        private bool PumpCombination()
        {
            if (combinationStream == null)
            {
                if (catalogs.Count == 0) return false;
                combinationStream = Combine(catalogs.Dequeue()).GetEnumerator();
            }
            var started = Stopwatch.GetTimestamp();
            try
            {
                if (!combinationStream.MoveNext()) { combinationStream.Dispose(); combinationStream = null; }
            }
            finally
            {
                combinationTicks += Stopwatch.GetTimestamp() - started;
                diagnostics.TopCombinationMilliseconds = combinationTicks * 1000 / Stopwatch.Frequency;
            }
            options.PlanningProgress?.Invoke("局部目录组合", (int)Math.Min(int.MaxValue, diagnostics.TopCombinationsEvaluated), -1);
            return true;
        }

        private IEnumerable<bool> Combine(LocalCatalog catalog)
        {
            var parent = catalog.Parent;
            // All improvement streams have FINISHED before this point. A geometrically
            // dominated seed might improve later, so it must never be discarded earlier.
            if (CatalogLocalDominanceEnabled)
            foreach (var choices in catalog.Choices)
            {
                if (options.QualityPolicy == QualityPolicy.LowFirst && choices.Count > 1)
                {
                    var volume = parent.Stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
                        .Sum(b => (double)b.Length * b.Width * b.Height);
                    var raw = choices.Skip(1).Select(s => s.Layers[s.Layers.Count - 1].Boxes).ToList();
                    var survivors = new HashSet<List<BoxPlacement>>(TopRefinementDominance.Select(raw, volume,
                        options.Pallet.MaxStackHeight, () => clock.IsExpired));
                    if (clock.IsExpired) yield break;
                    // Terminal local alternatives: a strict material-height improvement
                    // dominates in EVERY unchanged other-stack context, not only locally.
                    // The unmerged baseline remains available at index zero.
                    for (var i = choices.Count - 1; i > 0; i--)
                        if (!survivors.Contains(choices[i].Layers[choices[i].Layers.Count - 1].Boxes))
                        { choices.RemoveAt(i); diagnostics.TopCatalogMaterialPrunes++; }
                }
                var groups = new Dictionary<string, List<(ArhatStackPlan Stack, TopContinuationProfile Profile)>>(StringComparer.Ordinal);
                foreach (var choice in choices.Skip(1))
                {
                    if (clock.IsExpired) yield break;
                    var raw = choice.Layers[choice.Layers.Count - 1].Boxes;
                    var key = "catalog|" + LayoutQualityMemo.GeometryKey(raw, false);
                    if (!continuationProfiles.TryGet(key, out var profile))
                    {
                        profile = TopContinuationProfile.Create(raw, () => clock.IsExpired);
                        if (profile == null) yield break;
                        continuationProfiles.Put(key, profile, profile.Bytes);
                    }
                    var compatible = profile.CompatibilityKey;
                    if (!groups.TryGetValue(compatible, out var group))
                        groups.Add(compatible, group = new List<(ArhatStackPlan, TopContinuationProfile)>());
                    if (group.Any(p => p.Profile.Dominates(profile, options.QualityPolicy))) diagnostics.TopCatalogDominancePrunes++;
                    else
                    {
                        diagnostics.TopCatalogDominancePrunes += group.RemoveAll(p => profile.Dominates(p.Profile, options.QualityPolicy));
                        group.Add((choice, profile));
                    }
                    yield return false;
                }
                var keep = new HashSet<ArhatStackPlan>(groups.Values.SelectMany(g => g).Select(p => p.Stack));
                // Preserve generation order for exact ties; keep the unmerged baseline at index 0.
                for (var i = choices.Count - 1; i > 0; i--) if (!keep.Contains(choices[i])) choices.RemoveAt(i);
            }
            var selected = new ArhatStackPlan[catalog.Choices.Length];
            var selectedTerms = new CatalogScoreTerms[catalog.Choices.Length];
            var terms = new CatalogScoreTerms[catalog.Choices.Length][];
            for (var stack = 0; stack < catalog.Choices.Length; stack++)
            {
                terms[stack] = new CatalogScoreTerms[catalog.Choices[stack].Count];
                for (var variant = 0; variant < catalog.Choices[stack].Count; variant++)
                {
                    var value = CatalogScoreTerms.Create(catalog.Choices[stack][variant], () => clock.IsExpired);
                    if (value == null) yield break;
                    terms[stack][variant] = value;
                    yield return false;
                }
            }
            var order = parent.Order.Select(l => l.Sku).ToList();
            var ranks = order.Select((sku, index) => (sku, index)).ToDictionary(p => p.sku, p => p.index);
            var parentPallets = CandidatePhysicalPallets(parent);
            var remainingSavings = new int[catalog.Choices.Length + 1];
            for (var i = catalog.Choices.Length - 1; i >= 0; i--)
                remainingSavings[i] = remainingSavings[i + 1] + (catalog.Choices[i].Count > 1 ? 1 : 0);
            IEnumerable<bool> Visit(int index, int saved)
            {
                if (clock.IsExpired || Dominated(parent)) yield break;
                var bound = incumbent();
                if (bound != null && CompareBound(parent.Stacks.Count,FixedRetention.Measure(parent.Stacks),
                    parentPallets-saved-remainingSavings[index],bound)>0) yield break;
                if (index < selected.Length)
                {
                    // Saving variants first. Baseline is always available; no per-stack
                    // "single best" shortcut (global height/ratio/max/min are not separable).
                    var choices = catalog.Choices[index];
                    for (var n = 1; n <= choices.Count; n++)
                    {
                        if (clock.IsExpired) yield break;
                        var choice = n % choices.Count;
                        selected[index] = choices[choice];
                        selectedTerms[index] = terms[index][choice];
                        foreach (var pulse in Visit(index + 1, saved + (choice == 0 ? 0 : 1))) yield return pulse;
                    }
                    yield break;
                }
                if (saved == 0) yield break; // Original safe parent was already offered by outer evaluation.
                yield return false;
                if (clock.IsExpired) yield break;
                var best = incumbent();
                var pallets = parentPallets - saved;
                if (best != null && CompareBound(parent.Stacks.Count,FixedRetention.Measure(parent.Stacks),pallets,best)>0) yield break;
                diagnostics.TopCombinationsEvaluated++;
                var scoreStarted = Stopwatch.GetTimestamp();
                var quality = CatalogScoreTerms.Combine(selectedTerms, () => clock.IsExpired);
                scoringTicks += Stopwatch.GetTimestamp() - scoreStarted;
                if (quality == null || clock.IsExpired) yield break;
                if (CompleteHeightDominated(parent, pallets, quality.Height)) yield break;
                var potentialHeight = 0;
                foreach (var stack in selected)
                {
                    var n = stack.Layers.Count;
                    var eligible = FixedPatternPolicy.CanMergeTop(stack);
                    for (var i = 0; i < n; i++) foreach (var b in stack.Layers[i].Boxes)
                        potentialHeight = Math.Max(potentialHeight, eligible && i >= n - 3 ? stack.Layers[n - 3].BaseZ + b.Height : b.Z);
                }
                var certificateKey = OrderKey(parent.Order) + "|" + parent.Stacks.Count + "|" + FixedRetention.Measure(parent.Stacks) + "|" + pallets + "|" + quality.Height + "|" + potentialHeight;
                if (CatalogScorePruningEnabled && certifiedCombinations.TryGetValue(certificateKey, out var certified) &&
                    LayoutScoring.Compare(quality, certified, options.QualityPolicy) >= 0)
                {
                    diagnostics.TopCombinationScorePrunes++;
                    yield break;
                }
                // Materialize only at the complete-comparison boundary. Never mutate catalog certificates.
                var stacks = selected.Select(TopLayerMerger.CloneStack).ToList();
                // Each stack variant already has its own complete path certificate:
                // either local-with-proven-base-independence, or full-stack-context.
                // Interleave those certificates by SKU and layer without recomputing directions.
                var sorted = stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
                    .OrderBy(b => ranks[b.Sku]).ThenBy(b => b.PalletId, StringComparer.Ordinal)
                    .ThenBy(b => b.LayerIndex).ThenBy(b => b.Sequence).ToList();
                for (var i = 0; i < sorted.Count; i++) sorted[i].Sequence = i + 1;
                var path = new ApproachReport { Status = ApproachStatus.Passed, CheckedCartons = sorted.Count };
                ReindexPathIds(stacks);
                var replayStarted = Stopwatch.GetTimestamp();
                var status = ApproachPlanner.Plan(stacks, order, options, () => clock.IsExpired, replayOnly: true).Status;
                replayTicks += Stopwatch.GetTimestamp() - replayStarted;
                diagnostics.TopFullReplays++;
                if (status != ApproachStatus.Passed || clock.IsExpired) yield break;
                if (CatalogScorePruningEnabled) certifiedCombinations[certificateKey] = quality;
                options.ValidatedTopObserver?.Invoke(stacks, order);
                path.PalletChanges = parent.Approach.PalletChanges;
                var candidate = new CandidatePlan { Order = parent.Order, Stacks = stacks, Approach = path,
                    Collision = new CollisionReport { Enabled = options.CollisionEnabled, Valid = true },
                    AddedPallets = parent.AddedPallets, SavedPallets = parent.SavedPallets + saved, Quality = quality,
                    Warnings = new List<PlanIssue>(parent.Warnings) };
                AuditCandidate(options, "top-accepted", candidate);
                record(candidate); // Deliberately no Add(candidate).
                OfferConsolidation(candidate);
                yield return true;
            }
            foreach (var pulse in Visit(0, 0)) yield return pulse;
        }
    }
}
