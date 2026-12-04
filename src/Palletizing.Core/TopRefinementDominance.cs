using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Necessary usefulness check for XY-only refinement of already certified local alternatives.</summary>
internal static class TopRefinementDominance
{
    // All alternatives replace the SAME original top pair, with the same carton multiset,
    // same pallet saving and a certified path in its required context. XY refinement cannot
    // change their height, volume, first/second material moments or maximum stack level.
    // A no-taller certified alternative with strictly smaller order-wide mean wins BEFORE
    // every XY-dependent score. Baselines and raw certified alternatives are never removed.
    internal static List<List<BoxPlacement>> Select(IReadOnlyList<List<BoxPlacement>> certified,
        double orderVolume, int heightLimit, Func<bool> stop)
    {
        // Under this guard, twice-first-moment terms AND their sums are exact integers
        // in binary64. Outside it we keep every seed, rather than assume rounding monotonicity.
        if (orderVolume <= 0 || heightLimit <= 0 || double.IsNaN(orderVolume) ||
            orderVolume * heightLimit * 2 >= 1125899906842624d) return certified.ToList(); // 2^50
        var values = new List<(List<BoxPlacement> Boxes, int Height, double TwiceMoment)>();
        double expectedVolume = -1;
        foreach (var boxes in certified)
        {
            if (stop()) return new List<List<BoxPlacement>>();
            double moment = 0, volume = 0; var height = 0;
            foreach (var box in boxes)
            {
                if (stop()) return new List<List<BoxPlacement>>();
                // Only certified nonnegative geometry belongs here; fail open if reused otherwise.
                if (box.Height <= 0 || box.Length <= 0 || box.Width <= 0 || box.Z < box.Height || box.Z > heightLimit)
                    return certified.ToList();
                var v = (double)box.Length * box.Width * box.Height;
                volume += v;
                moment += v * (2d * box.Z - box.Height);
                height = Math.Max(height, box.Z);
            }
            if (volume <= 0 || volume > orderVolume || expectedVolume >= 0 && volume != expectedVolume)
                return certified.ToList();
            expectedVolume = volume;
            values.Add((boxes, height, moment));
        }
        var retained = new HashSet<List<BoxPlacement>>();
        // LayoutScoring uses a 1e-10 comparison tolerance. Also cover both complete means'
        // divisions and subtraction rounding at the largest physically allowed height.
        var requiredDifference = 2 * orderVolume * (1e-10 + 32 * 2.2204460492503131e-16 * heightLimit);
        double bestMoment = double.PositiveInfinity;
        foreach (var value in values.OrderBy(v => v.Height).ThenBy(v => v.TwiceMoment))
        {
            if (stop()) return new List<List<BoxPlacement>>();
            if (value.TwiceMoment - bestMoment <= requiredDifference) retained.Add(value.Boxes);
            bestMoment = Math.Min(bestMoment, value.TwiceMoment);
        }
        // Stable original order matters for exact ties and reproducible geometry subscriptions.
        return certified.Where(retained.Contains).ToList();
    }
}
