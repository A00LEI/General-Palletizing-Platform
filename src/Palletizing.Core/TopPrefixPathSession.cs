using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;

namespace Palletizing.Core;

// Owned by ONE DeepSteps iterator. Its ancestor boxes and options are immutable until that iterator ends.
// Sibling rollback preserves only the reference-identical ancestor prefix; no hash or cross-layout cache.
internal sealed class TopPrefixPathSession
{
    private readonly int capacity;
    private readonly PlannerOptions options;
    private readonly IReadOnlyDictionary<string, int> ranks;
    private readonly List<string> order;
    private readonly BoxPlacement?[] prefix;
    private readonly ApproachPoint[][] points;
    private readonly ApproachPlanner.Solid[] solids;
    private readonly ushort[] blockers;
    private readonly bool[] remaining;
    private int retained;
    // Conservative managed-size estimate, including at most nine cached points per box.
    internal long EstimatedBytes => 256L + 2L * capacity * capacity + 600L * capacity;
    internal TopPrefixPathSession(int capacity, PlannerOptions options, IReadOnlyDictionary<string, int> ranks)
    {
        this.capacity = capacity; this.options = options; this.ranks = ranks;
        order = ranks.OrderBy(p => p.Value).Select(p => p.Key).ToList();
        prefix = new BoxPlacement?[capacity]; points = new ApproachPoint[capacity][];
        solids = new ApproachPlanner.Solid[capacity]; blockers = new ushort[checked(capacity * capacity)];
        remaining = new bool[capacity];
    }

    internal bool Impossible(List<BoxPlacement> placed, int baseZ, Func<bool> stop, TopWorkMetrics? metrics)
    {
        if (!options.ApproachEnabled || options.Gripper == null || placed.Count < 2 || stop()) return false;
        var started = Stopwatch.GetTimestamp();
        try
        {
            if (metrics != null) metrics.PrefixChecks++;
            // Keep full, read-only geometry validation: adding a new contact can invalidate an older
            // box's support-ID set. Do not assume valid child geometry merely from valid ancestors.
            var stack = new ArhatStackPlan { Layers = new List<LayerPlan> {
                new LayerPlan { Kind = LayerKind.Cartons, BaseZ = baseZ, Boxes = placed } } };
            if (!ApproachPlanner.ValidateGeometry(new[] { stack }, order, options, stop, out _) || stop()) return false;
            var ids = new HashSet<string>(StringComparer.Ordinal);
            foreach (var b in placed)
                if (string.IsNullOrEmpty(b.PlacementId) || !ids.Add(b.PlacementId)) return false;
            if (!Sync(placed, stop, metrics) || stop()) return false;
            foreach (var b in placed)
                if (b.Z + options.Gripper.ContactHeight - options.Gripper.ClearanceZ < -1e-8)
                    return Prune(metrics, stop);
            // The original monotone reverse elimination, but only feasibility is required here.
            // Tie order cannot change existence: deleting any removable sink only removes blockers.
            var n = placed.Count;
            for (var i = 0; i < n; i++) remaining[i] = true;
            for (var removed = 0; removed < n; removed++)
            {
                if (stop()) return false;
                var chosen = -1;
                for (var i = n - 1; i >= 0; i--)
                {
                    if (!remaining[i]) continue;
                    var dependent = false; var blocked = 0;
                    for (var j = 0; j < n; j++)
                    {
                        if (i == j || !remaining[j]) continue;
                        if (ranks[placed[i].Sku] < ranks[placed[j].Sku] ||
                            placed[j].SupportedByPlacementIds.Contains(placed[i].PlacementId))
                        { dependent = true; break; }
                        blocked |= blockers[i * capacity + j];
                    }
                    if (!dependent && blocked != 511) { chosen = i; break; }
                }
                if (chosen < 0) return Prune(metrics, stop);
                remaining[chosen] = false;
            }
            return false;
        }
        finally { if (metrics != null) metrics.PrefixTicks += Stopwatch.GetTimestamp() - started; }
    }
    private static bool Prune(TopWorkMetrics? metrics, Func<bool> stop)
    {
        if (stop()) return false;
        if (metrics != null) metrics.PrefixPrunes++;
        return true;
    }
    private bool Sync(List<BoxPlacement> placed, Func<bool> stop, TopWorkMetrics? metrics)
    {
        var common = 0;
        while (common < retained && common < placed.Count && ReferenceEquals(prefix[common], placed[common])) common++;
        // Drop references to discarded siblings, including on cancellation; only completed pairs survive.
        for (var i = common; i < retained; i++) { prefix[i] = null; points[i] = null!; }
        retained = common;
        if (metrics != null) metrics.PrefixPairChecksAvoided += (long)common * (common - 1) * 9;
        for (var i = common; i < placed.Count; i++)
        {
            if (stop()) return false;
            prefix[i] = placed[i]; points[i] = ApproachPlanner.Points(placed[i], options).ToArray();
            solids[i] = ApproachPlanner.Solid.Box(placed[i]);
            for (var j = 0; j < i; j++)
            {
                ushort forward = 0, reverse = 0;
                for (var d = 0; d < 9; d++)
                {
                    if (stop()) return false;
                    if (!ApproachPlanner.PathClear(placed[i], points[i][d], solids[j], options)) forward |= (ushort)(1 << d);
                    if (!ApproachPlanner.PathClear(placed[j], points[j][d], solids[i], options)) reverse |= (ushort)(1 << d);
                    if (metrics != null) metrics.PrefixPairChecks += 2;
                }
                blockers[i * capacity + j] = forward; blockers[j * capacity + i] = reverse;
            }
            retained = i + 1;
        }
        return true;
    }
}
