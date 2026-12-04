using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;

namespace Palletizing.Core;

/// <summary>Memoize the existing complete score, without changing its formula or combining partial ratios.</summary>
internal sealed class LayoutQualityMemo
{
    private readonly CompletedCache<LayoutQuality> cache = new CompletedCache<LayoutQuality>(32L * 1024 * 1024);
    private readonly CompletedCache<StackScoreTerms> stackCache;
    internal LayoutQualityMemo(long stackBudget = 16L * 1024 * 1024) { stackCache = new CompletedCache<StackScoreTerms>(stackBudget); }
    internal long Hits { get; private set; }
    internal long Misses { get; private set; }
    internal long Bytes => cache.Bytes;
    internal long Evictions => cache.Evictions;
    internal long StackHits { get; private set; }
    internal long StackMisses { get; private set; }
    internal long StackBytes => stackCache.Bytes;
    internal long StackEvictions => stackCache.Evictions;
    internal LayoutQuality Measure(IEnumerable<BoxPlacement> source) => TryMeasure(source, () => false)!;
    internal LayoutQuality? TryMeasure(IEnumerable<BoxPlacement> source, Func<bool> stop)
    {
        if (stop()) return null;
        var boxes = source.ToList();
        if (boxes.Count == 0) return new LayoutQuality();
        // Preserve group AND box iteration order, including floating-point summation order.
        // IDs/SKU/orientation labels and path points do not enter Measure; actual geometry and level do.
        var key = GeometryKey(boxes, true);
        if (stop()) return null;
        if (cache.TryGet(key, out var saved)) { Hits++; return Copy(saved); }
        Misses++;
        var voidSum = 0.0; var bandHeight = 0.0; var isolation = 0.0; var support = 1.0;
        foreach (var group in boxes.GroupBy(b => b.PalletId))
        {
            if (stop()) return null;
            var local = group.ToList();
            var stackKey = GeometryKey(local, false);
            if (!stackCache.TryGet(stackKey, out var terms))
            {
                StackMisses++;
                terms = StackScoreTerms.Create(local, stop);
                if (terms == null) return null;
                stackCache.Put(stackKey, terms, terms.Bytes);
            }
            else StackHits++;
            if (!terms.Accumulate(ref voidSum, ref bandHeight, ref isolation, ref support, stop)) return null;
        }
        // Preserve the complete original box order, even when stack groups are interleaved.
        var volume = boxes.Sum(b => (double)b.Length * b.Width * b.Height);
        var score = new LayoutQuality { SlabVoidRatio = bandHeight == 0 ? 0 : voidSum / bandHeight,
            MaximumIsolation = isolation, MinimumSupportRatio = support,
            MaximumStackLevel = boxes.Max(b => b.StackLevel), Height = boxes.Max(b => b.Z),
            MaterialHeightRms = LayoutScoring.MaterialRms(boxes, volume),
            VerticalMaterialCenter = boxes.Sum(b => (double)b.Length * b.Width * b.Height * (b.Z - b.Height / 2.0)) / volume };
        if (stop()) return null;
        cache.Put(key, Copy(score), 128);
        return score;
    }
    // Fixed-width words preserve the exact former numeric tuple, including signs and input/group order.
    // No labels are removed beyond the original scoring key; this is not an execution identity.
    internal static string GeometryKey(IReadOnlyList<BoxPlacement> boxes, bool whole)
    {
        var key = new StringBuilder(boxes.Count * (whole ? 16 : 14));
        var groups = whole ? new Dictionary<string, int>(StringComparer.Ordinal) : null;
        void I(int v) { key.Append((char)v).Append((char)((uint)v >> 16)); }
        foreach (var b in boxes)
        {
            if (groups != null)
            {
                if (!groups.TryGetValue(b.PalletId, out var group)) { group = groups.Count; groups.Add(b.PalletId, group); }
                I(group);
            }
            I(b.X); I(b.Y); I(b.Z); I(b.Length); I(b.Width); I(b.Height); I(b.StackLevel);
        }
        return key.ToString();
    }
    private static LayoutQuality Copy(LayoutQuality q) => new LayoutQuality {
        SlabVoidRatio = q.SlabVoidRatio, MaximumIsolation = q.MaximumIsolation,
        MaximumStackLevel = q.MaximumStackLevel, MinimumSupportRatio = q.MinimumSupportRatio,
        VerticalMaterialCenter = q.VerticalMaterialCenter, Height = q.Height,
        MaterialHeightRms = q.MaterialHeightRms,
        MinimumFeasibleHeight = q.MinimumFeasibleHeight };
}
