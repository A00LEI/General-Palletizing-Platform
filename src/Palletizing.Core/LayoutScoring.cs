using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal static partial class LayoutScoring
{
    internal static bool EligibleHeight(int height, int minimum, int allowance, int limit) =>
        height <= limit && (long)height <= (long)minimum + allowance;
    public static LayoutQuality Measure(IEnumerable<BoxPlacement> source)
    {
        var boxes = source.ToList();
        if (boxes.Count == 0) return new LayoutQuality();
        var voidSum = 0.0;
        var bandHeight = 0.0;
        var isolation = 0.0;
        var support = 1.0;
        foreach (var stack in boxes.GroupBy(b => b.PalletId))
        {
            var zs = stack.SelectMany(b => new[] { b.Z - b.Height, b.Z }).Distinct().OrderBy(z => z).ToList();
            for (var i = 0; i + 1 < zs.Count; i++)
            {
                var slice = stack.Where(b => b.Z > zs[i] && b.Z - b.Height < zs[i + 1]).ToList();
                if (slice.Count == 0) continue;
                var frame = Frame(slice);
                voidSum += (1 - TopLayerMerger.CoverageRatio(frame, slice)) * (zs[i + 1] - zs[i]);
                bandHeight += zs[i + 1] - zs[i];
                if (slice.Count > 1)
                    isolation = Math.Max(isolation, slice.Max(a => slice.Where(b => b != a).Min(b => Distance(a, b))));
            }
            foreach (var b in stack.Where(b => b.StackLevel > 1))
                support = Math.Min(support, TopLayerMerger.CoverageRatio(TopLayerMerger.Footprint(b),
                    stack.Where(s => s.Z == b.Z - b.Height)));
        }
        var volume = boxes.Sum(b => (double)b.Length * b.Width * b.Height);
        return new LayoutQuality
        {
            SlabVoidRatio = bandHeight == 0 ? 0 : voidSum / bandHeight,
            MaximumIsolation = isolation,
            MaximumStackLevel = boxes.Max(b => b.StackLevel), MinimumSupportRatio = support,
            VerticalMaterialCenter = boxes.Sum(b => (double)b.Length * b.Width * b.Height * (b.Z - b.Height / 2.0)) / volume,
            MaterialHeightRms = MaterialRms(boxes, volume),
            Height = boxes.Max(b => b.Z)
        };
    }

    internal static Rect2 Frame(IEnumerable<BoxPlacement> source)
    {
        var r = source.Select(TopLayerMerger.Footprint).ToList();
        var x = r.Min(b => b.X); var y = r.Min(b => b.Y);
        return new Rect2(x, y, r.Max(b => b.Right) - x, r.Max(b => b.Top) - y);
    }

    internal static double Distance(BoxPlacement a, BoxPlacement b)
    {
        var x = TopLayerMerger.Footprint(a); var y = TopLayerMerger.Footprint(b);
        var dx = Math.Max(0, Math.Max(x.X - y.Right, y.X - x.Right));
        var dy = Math.Max(0, Math.Max(x.Y - y.Top, y.Y - x.Top));
        return Math.Sqrt((double)dx * dx + (double)dy * dy);
    }

    internal static double MaterialRms(IReadOnlyList<BoxPlacement> boxes, double volume)
    {
        if (volume <= 0) return 0;
        return Math.Sqrt(boxes.Sum(b => {
            var bottom = (double)b.Z - b.Height; var top = (double)b.Z;
            return (double)b.Length * b.Width * b.Height * (bottom * bottom + bottom * top + top * top) / 3;
        }) / volume);
    }

    public static int Compare(LayoutQuality a, LayoutQuality b) => Compare(a, b, QualityPolicy.Legacy);
    public static int Compare(LayoutQuality a, LayoutQuality b, QualityPolicy policy)
    {
        if (policy == QualityPolicy.LowFirst)
        {
            if (Math.Abs(a.VerticalMaterialCenter - b.VerticalMaterialCenter) > 1e-10)
                return a.VerticalMaterialCenter.CompareTo(b.VerticalMaterialCenter);
            if (Math.Abs(a.MaterialHeightRms - b.MaterialHeightRms) > 1e-10)
                return a.MaterialHeightRms.CompareTo(b.MaterialHeightRms);
        }
        var pairs = new[] { (a.SlabVoidRatio, b.SlabVoidRatio), (a.MaximumIsolation, b.MaximumIsolation),
            ((double)a.MaximumStackLevel, b.MaximumStackLevel), (-a.MinimumSupportRatio, -b.MinimumSupportRatio),
            (a.VerticalMaterialCenter, b.VerticalMaterialCenter), ((double)a.Height, b.Height) };
        foreach (var p in pairs)
            if (Math.Abs(p.Item1 - p.Item2) > 1e-10) return p.Item1.CompareTo(p.Item2);
        return 0;
    }

    public static string Key(IEnumerable<BoxPlacement> boxes) => string.Join(";", boxes
        .OrderBy(b => b.Sku, StringComparer.Ordinal).ThenBy(b => b.Z).ThenBy(b => b.Y).ThenBy(b => b.X)
        .Select(b => $"{b.Sku}:{b.X},{b.Y},{b.Z},{b.Length},{b.Width},{b.StackLevel}"));

    public static List<BoxPlacement> CompactGroups(List<BoxPlacement> initial, PalletSpecification pallet,
        Func<List<BoxPlacement>, bool> validate, Func<bool> stop, QualityPolicy policy = QualityPolicy.Legacy)
    {
        var best = initial;
        var groups = new List<HashSet<string>>();
        foreach (var b in initial)
        {
            if (stop()) return best;
            var connected = groups.Where(g => g.Contains(b.PlacementId) || b.SupportedByPlacementIds.Any(g.Contains)).ToList();
            var merged = new HashSet<string>(b.SupportedByPlacementIds) { b.PlacementId };
            foreach (var g in connected) { merged.UnionWith(g); groups.Remove(g); }
            groups.Add(merged);
        }
        foreach (var group in groups)
        {
            if (stop()) break;
            var frame = Frame(best.Where(b => group.Contains(b.PlacementId)));
            var rest = best.Where(b => !group.Contains(b.PlacementId)).ToList();
            var dxs = new HashSet<int> { 0, -frame.X, pallet.Length - frame.Right };
            var dys = new HashSet<int> { 0, -frame.Y, pallet.Width - frame.Top };
            foreach (var other in rest)
            {
                var r = TopLayerMerger.Footprint(other);
                dxs.Add(r.X - frame.X); dxs.Add(r.Right - frame.Right);
                dxs.Add(r.Right - frame.X); dxs.Add(r.X - frame.Right);
                dys.Add(r.Y - frame.Y); dys.Add(r.Top - frame.Top);
                dys.Add(r.Top - frame.Y); dys.Add(r.Y - frame.Top);
            }
            var original = best;
            var score = Measure(best);
            foreach (var dx in dxs.OrderBy(x => x))
            foreach (var dy in dys.OrderBy(y => y))
            {
                if (stop()) return best;
                if (dx == 0 && dy == 0 || frame.X + dx < 0 || frame.Right + dx > pallet.Length ||
                    frame.Y + dy < 0 || frame.Top + dy > pallet.Width) continue;
                var trial = original.Select(TopLayerMerger.CloneBox).ToList();
                foreach (var b in trial.Where(b => group.Contains(b.PlacementId))) { b.X += dx; b.Y += dy; }
                var trialScore = Measure(trial);
                if (Compare(trialScore, score, policy) >= 0 || !validate(trial)) continue;
                best = trial; score = trialScore;
            }
        }
        return best;
    }
}
