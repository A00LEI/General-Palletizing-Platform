using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    // At most 3*N*max(1,N-1) complete seeds. Greedy prefix construction uses real 2D building,
    // not pairwise height/area alone. This is a heuristic, never a pruning proof.
    internal static List<List<OrderLine>> StructuredPrefixSeeds(PlannerOptions options, List<OrderLine> lines,
        IReadOnlyDictionary<string, int> quantities, ISet<string> fixedFallbacks, PlanningClock clock)
    {
        var result = new List<List<OrderLine>>(); var seen = new HashSet<string>(StringComparer.Ordinal);
        var scores = new Dictionary<string, (long Stacks, long Fixed, long FixedCartons, long Pallets, long Potential, long Height, long TailEmpty)>(StringComparer.Ordinal);
        (long, long, long, long, long, long, long) Score(List<OrderLine> order)
        {
            var key = OrderKey(order);
            if (scores.TryGetValue(key, out var score)) return score;
            score = (int.MaxValue, int.MaxValue, int.MaxValue, int.MaxValue, int.MaxValue, int.MaxValue, long.MaxValue);
            foreach (var fixedSkus in FixedLayerChoices(order, quantities, fixedFallbacks))
            {
                if (clock.IsExpired) return score;
                var c = BuildArhatCandidate(options.Pallet, options.ArhatCartonGap, order, quantities,
                    fixedFallbacks, fixedSkus, int.MaxValue, clock);
                if (c == null || c.Stacks.Count == 0) continue;
                var saving = options.TopLayerMergeEnabled ? c.Stacks.Count(FixedPatternPolicy.CanMergeTop) : 0;
                var last = c.Stacks[c.Stacks.Count - 1].Layers.Last(l => l.Kind == LayerKind.Cartons);
                var empty = (long)options.Pallet.Length * options.Pallet.Width - last.Boxes.Sum(b => (long)b.Length * b.Width);
                var fixedRetention=FixedRetention.Measure(c.Stacks);
                var candidate = ((long)c.Stacks.Count, -(long)fixedRetention.Layers, -(long)fixedRetention.Cartons, (long)CandidatePhysicalPallets(c),
                    (long)CandidatePhysicalPallets(c) - saving, c.Stacks.Sum(s => (long)s.TotalHeight), empty);
                if (candidate.CompareTo(score) < 0) score = candidate;
            }
            if (!clock.IsExpired) scores[key] = score;
            return score;
        }
        var starts = lines.Count < 2 ? lines.Select(l => new[] { l }) :
            lines.SelectMany(first => lines.Where(second => second != first).Select(second => new[] { first, second }));
        foreach (var start in starts)
        for (var mode = 0; mode < 3; mode++)
        {
            if (clock.IsExpired) return result;
            var prefix = start.ToList();
            while (prefix.Count < lines.Count)
            {
                List<OrderLine>? best = null; (long, long, long, long, long, long, long) bestScore = default;
                foreach (var next in lines.Where(l => !prefix.Contains(l)))
                {
                    if (clock.IsExpired) return result;
                    var trial = prefix.Concat(new[] { next }).ToList();
                    var s = Score(trial);
                    var ranked = mode == 0 ? (s.Item1, s.Item2, s.Item3, s.Item4, s.Item6, s.Item7, s.Item5) :
                        mode == 1 ? (s.Item1, s.Item2, s.Item3, s.Item7, s.Item4, s.Item6, s.Item5) :
                        (s.Item1, s.Item2, s.Item3, s.Item5, s.Item6, s.Item4, s.Item7);
                    if (best == null || ranked.CompareTo(bestScore) < 0 || ranked.CompareTo(bestScore) == 0 &&
                        StringComparer.Ordinal.Compare(OrderKey(trial), OrderKey(best)) < 0)
                    { best = trial; bestScore = ranked; }
                }
                if (best == null) break;
                prefix = best;
            }
            if (prefix.Count == lines.Count && seen.Add(OrderKey(prefix))) result.Add(prefix);
        }
        return result;
    }
}
