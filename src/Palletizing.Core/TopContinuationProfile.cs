using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>
/// Conservative continuation dominance, within one parent/target-stack context only.
/// Preserve the actual ordered summands, not a ratio averaged across mutable stacks.
/// </summary>
internal sealed class TopContinuationProfile
{
    private int[] bands = null!;
    private double[] voidTerms = null!, volumes = null!, materialTerms = null!;
    private double[] squaredMaterialTerms = null!;
    private double isolation, support;
    private int level;
    internal long Bytes => 128L + bands.Length * 4L + (voidTerms.Length + volumes.Length + materialTerms.Length + squaredMaterialTerms.Length) * 8L;
    internal string CompatibilityKey => string.Join(",", bands) + "|" +
        string.Join(",", volumes.Select(BitConverter.DoubleToInt64Bits));

    internal static TopContinuationProfile? Create(IReadOnlyList<BoxPlacement> boxes, Func<bool>? stop = null)
    {
        if (stop?.Invoke() == true) return null;
        var zs = boxes.SelectMany(b => new[] { b.Z - b.Height, b.Z }).Distinct().OrderBy(z => z).ToArray();
        var endpoints = new List<int>(); var terms = new List<double>();
        var result = new TopContinuationProfile { isolation = 0, support = 1, level = boxes.Max(b => b.StackLevel) };
        for (var i = 0; i + 1 < zs.Length; i++)
        {
            if (stop?.Invoke() == true) return null;
            var slice = boxes.Where(b => b.Z > zs[i] && b.Z - b.Height < zs[i + 1]).ToList();
            if (slice.Count == 0) continue;
            endpoints.Add(zs[i]); endpoints.Add(zs[i + 1]);
            terms.Add((1 - TopLayerMerger.CoverageRatio(LayoutScoring.Frame(slice), slice)) * (zs[i + 1] - zs[i]));
            if (slice.Count > 1)
                foreach (var a in slice)
                {
                    if (stop?.Invoke() == true) return null;
                    result.isolation = Math.Max(result.isolation, slice.Where(b => b != a).Min(b => LayoutScoring.Distance(a, b)));
                }
        }
        foreach (var b in boxes.Where(b => b.StackLevel > 1))
        {
            if (stop?.Invoke() == true) return null;
            result.support = Math.Min(result.support, TopLayerMerger.CoverageRatio(TopLayerMerger.Footprint(b),
                boxes.Where(s => s.Z == b.Z - b.Height)));
        }
        result.bands = endpoints.ToArray(); result.voidTerms = terms.ToArray();
        result.volumes = boxes.Select(b => (double)b.Length * b.Width * b.Height).ToArray();
        result.materialTerms = boxes.Select(b => (double)b.Length * b.Width * b.Height * (b.Z - b.Height / 2.0)).ToArray();
        result.squaredMaterialTerms = boxes.Select(b => {
            var lo = (double)b.Z - b.Height; var hi = (double)b.Z;
            return (double)b.Length * b.Width * b.Height * (lo * lo + lo * hi + hi * hi) / 3;
        }).ToArray();
        return stop?.Invoke() == true ? null : result;
    }

    internal bool Dominates(TopContinuationProfile other, QualityPolicy policy = QualityPolicy.Legacy)
    {
        // Identical occupied-band endpoints imply the same denominator AND global height after any common continuation.
        // Compare each ordered summand so IEEE addition stays monotone even when an unchanged prefix was accumulated first.
        // Different denominators, mass order or a max/min tradeoff are incomparable: keep both.
        if (!bands.SequenceEqual(other.bands) || !volumes.SequenceEqual(other.volumes) ||
            level > other.level || isolation > other.isolation || support < other.support) return false;
        for (var i = 0; i < voidTerms.Length; i++) if (voidTerms[i] > other.voidTerms[i]) return false;
        for (var i = 0; i < materialTerms.Length; i++) if (materialTerms[i] > other.materialTerms[i]) return false;
        if (policy == QualityPolicy.LowFirst)
            for (var i = 0; i < squaredMaterialTerms.Length; i++) if (squaredMaterialTerms[i] > other.squaredMaterialTerms[i]) return false;
        return true;
    }
}
