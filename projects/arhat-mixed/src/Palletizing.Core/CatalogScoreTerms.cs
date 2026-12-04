using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Immutable per-stack contributions; do not average per-stack ratios or round partial sums.</summary>
internal sealed class CatalogScoreTerms
{
    private readonly StackScoreTerms slabs;
    private readonly double[] volumes, centers, moments;
    private readonly int height, level;
    private CatalogScoreTerms(StackScoreTerms slabs, IReadOnlyList<BoxPlacement> boxes)
    {
        this.slabs = slabs;
        volumes = new double[boxes.Count]; centers = new double[boxes.Count]; moments = new double[boxes.Count];
        for (var i = 0; i < boxes.Count; i++)
        {
            var b = boxes[i]; var lo = (double)b.Z - b.Height; var hi = (double)b.Z;
            volumes[i] = (double)b.Length * b.Width * b.Height;
            centers[i] = volumes[i] * (b.Z - b.Height / 2.0);
            moments[i] = volumes[i] * (lo * lo + lo * hi + hi * hi) / 3;
            height = Math.Max(height, b.Z); level = Math.Max(level, b.StackLevel);
        }
    }
    internal static CatalogScoreTerms? Create(ArhatStackPlan stack, Func<bool> stop)
    {
        var boxes = stack.Layers.SelectMany(l => l.Boxes).ToList();
        var terms = StackScoreTerms.Create(boxes, stop);
        return terms == null || stop() ? null : new CatalogScoreTerms(terms, boxes);
    }
    internal static LayoutQuality? Combine(IReadOnlyList<CatalogScoreTerms> selected, Func<bool> stop)
    {
        double voids = 0, bands = 0, isolation = 0, support = 1, volume = 0, center = 0, moment = 0;
        var height = 0; var level = 0;
        foreach (var s in selected)
        {
            if (stop() || !s.slabs.Accumulate(ref voids, ref bands, ref isolation, ref support, stop)) return null;
            // Keep individual box summands and the original stack/box order, including
            // IEEE floating-point evaluation order. A sum of pre-summed stacks is not equivalent.
            for (var i = 0; i < s.volumes.Length; i++)
            { volume += s.volumes[i]; center += s.centers[i]; moment += s.moments[i]; }
            height = Math.Max(height, s.height); level = Math.Max(level, s.level);
        }
        return stop() ? null : new LayoutQuality { SlabVoidRatio = bands == 0 ? 0 : voids / bands,
            MaximumIsolation = isolation, MinimumSupportRatio = support, Height = height, MaximumStackLevel = level,
            VerticalMaterialCenter = volume == 0 ? 0 : center / volume, MaterialHeightRms = volume == 0 ? 0 : Math.Sqrt(moment / volume) };
    }
}
