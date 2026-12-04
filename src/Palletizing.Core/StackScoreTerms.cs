using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Immutable raw slab contributions of one stack, in the original Measure iteration order.</summary>
internal sealed class StackScoreTerms
{
    private readonly double[] voidTerms;
    private readonly int[] bandHeights;
    private readonly double isolation, support;
    private StackScoreTerms(double[] terms, int[] heights, double isolation, double support)
    { voidTerms = terms; bandHeights = heights; this.isolation = isolation; this.support = support; }
    internal long Bytes => 96L + voidTerms.Length * 8L + bandHeights.Length * 4L;

    internal static StackScoreTerms? Create(IReadOnlyList<BoxPlacement> boxes, Func<bool> stop)
    {
        if (stop()) return null;
        var zs = boxes.SelectMany(b => new[] { b.Z - b.Height, b.Z }).Distinct().OrderBy(z => z).ToList();
        var terms = new List<double>(); var heights = new List<int>();
        var isolation = 0.0; var support = 1.0;
        for (var i = 0; i + 1 < zs.Count; i++)
        {
            if (stop()) return null;
            var slice = boxes.Where(b => b.Z > zs[i] && b.Z - b.Height < zs[i + 1]).ToList();
            if (slice.Count == 0) continue;
            var height = zs[i + 1] - zs[i];
            terms.Add((1 - TopLayerMerger.CoverageRatio(LayoutScoring.Frame(slice), slice)) * height);
            heights.Add(height);
            if (slice.Count > 1)
            {
                var nearest = new double[slice.Count];
                for (var a = 0; a < nearest.Length; a++) nearest[a] = double.PositiveInfinity;
                for (var a = 0; a < slice.Count; a++)
                {
                    if (stop()) return null;
                    for (var b = a + 1; b < slice.Count; b++)
                    {
                        if (ReferenceEquals(slice[a], slice[b])) continue;
                        var distance = LayoutScoring.Distance(slice[a], slice[b]);
                        nearest[a] = Math.Min(nearest[a], distance);
                        nearest[b] = Math.Min(nearest[b], distance);
                    }
                }
                for (var a = 0; a < nearest.Length; a++)
                {
                    if (double.IsPositiveInfinity(nearest[a])) throw new InvalidOperationException("Sequence contains no elements");
                    isolation = Math.Max(isolation, nearest[a]);
                }
            }
        }
        foreach (var b in boxes.Where(b => b.StackLevel > 1))
        {
            if (stop()) return null;
            support = Math.Min(support, TopLayerMerger.CoverageRatio(TopLayerMerger.Footprint(b),
                boxes.Where(s => s.Z == b.Z - b.Height)));
        }
        return stop() ? null : new StackScoreTerms(terms.ToArray(), heights.ToArray(), isolation, support);
    }

    internal bool Accumulate(ref double voidSum, ref double bandHeight, ref double maximumIsolation,
        ref double minimumSupport, Func<bool> stop)
    {
        // Never pre-sum per stack: (a+b)+c need not equal a+(b+c) in IEEE floating point.
        for (var i = 0; i < voidTerms.Length; i++)
        {
            if (stop()) return false;
            voidSum += voidTerms[i]; bandHeight += bandHeights[i];
        }
        maximumIsolation = Math.Max(maximumIsolation, isolation);
        minimumSupport = Math.Min(minimumSupport, support);
        return !stop();
    }
}
