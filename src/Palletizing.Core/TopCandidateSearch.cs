using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal readonly struct TopPlacementCandidate : IComparable<TopPlacementCandidate>
{
    internal readonly int X, Y, Z, Length, Width, Orientation, Level, Ordinal;
    internal readonly double Coverage;
    internal readonly long Alignment;
    internal readonly TopPlacementPolicy Policy;
    internal readonly TopLocalSpaceScore Space;
    internal readonly bool IsPulse;
    internal TopPlacementCandidate(int x, int y, int z, int l, int w, int o, int level, double coverage, long alignment, int ordinal,
        TopPlacementPolicy policy = TopPlacementPolicy.OriginFirst, TopLocalSpaceScore space = default)
    { X = x; Y = y; Z = z; Length = l; Width = w; Orientation = o; Level = level; Coverage = coverage; Alignment = alignment; Ordinal = ordinal; IsPulse = false; Policy = policy; Space = space; }
    private TopPlacementCandidate(bool pulse)
    { this = default; IsPulse = pulse; }
    internal static TopPlacementCandidate Pulse => new TopPlacementCandidate(true);
    public int CompareTo(TopPlacementCandidate b)
    {
        int c;
        // Avoid Enum.CompareTo(object) boxing in this hot comparer. Normally one policy per stream.
        if (Policy != b.Policy) return ((int)Policy).CompareTo((int)b.Policy);
        if ((c = Level.CompareTo(b.Level)) != 0 || (c = Z.CompareTo(b.Z)) != 0 ||
            (c = b.Coverage.CompareTo(Coverage)) != 0 || (c = Alignment.CompareTo(b.Alignment)) != 0) return c;
        c = Policy == TopPlacementPolicy.SpaceCompact ? Space.CompareTo(b.Space) :
            ((long)X * X + (long)Y * Y).CompareTo((long)b.X * b.X + (long)b.Y * b.Y);
        if (c != 0) return c;
        if ((c = Y.CompareTo(b.Y)) != 0 || (c = X.CompareTo(b.X)) != 0 ||
            (c = Orientation.CompareTo(b.Orientation)) != 0) return c;
        return Ordinal.CompareTo(b.Ordinal);
    }
    internal BoxPlacement Materialize(BoxPlacement source, IReadOnlyList<BoxPlacement> placed, int baseZ,
        IReadOnlyDictionary<string, int> ranks)
    {
        var b = TopLayerMerger.CloneBox(source);
        b.X = X; b.Y = Y; b.Z = Z; b.Length = Length; b.Width = Width;
        b.Orientation = Orientation; b.StackLevel = Level; b.SupportColumn = false;
        b.SupportedByPlacementIds.Clear();
        if (Z - source.Height != baseZ)
        {
            var rect = TopLayerMerger.Footprint(b);
            var rank = ranks.TryGetValue(source.Sku, out var r) ? r : int.MaxValue;
            foreach (var s in placed)
                if (s.Z == Z - source.Height &&
                    (!ranks.TryGetValue(s.Sku, out var sr) || sr <= rank) && TopLayerMerger.Footprint(s).Intersects(rect))
                    b.SupportedByPlacementIds.Add(s.PlacementId);
            b.SupportedByPlacementIds.Sort(StringComparer.Ordinal);
        }
        return b;
    }
}

internal static class TopCandidateSearch
{
    // Call only for validated, non-overlapping support solids at the same top Z.
    internal static double CoverageOfValidatedDisjointSupports(Rect2 target, IReadOnlyList<BoxPlacement> supports)
    {
        long area = 0;
        for (var i = 0; i < supports.Count; i++)
        {
            var r = TopLayerMerger.Footprint(supports[i]);
            area += (long)Math.Max(0, Math.Min(target.Right, r.Right) - Math.Max(target.X, r.X)) *
                Math.Max(0, Math.Min(target.Top, r.Top) - Math.Max(target.Y, r.Y));
        }
        return area / ((double)target.Width * target.Height);
    }

    // Pulses retain all iterator locals and allow scheduler resumption inside a large coordinate scan.
    internal static IEnumerable<TopPlacementCandidate> Scan(BoxPlacement source, IReadOnlyList<BoxPlacement> placed,
        int baseZ, PalletSpecification pallet, int gap, double ratio, IReadOnlyDictionary<string, int> ranks, Func<bool> stop,
        bool indexRows = true, bool bestOnly = false, bool exactRowBounds = true,
        TopPlacementPolicy policy = TopPlacementPolicy.OriginFirst, TopWorkMetrics? metrics = null)
    {
        var rank = ranks.TryGetValue(source.Sku, out var r) ? r : int.MaxValue;
        var planes = new Dictionary<int, List<BoxPlacement>>();
        var bottoms = new List<int> { baseZ };
        var seenBottoms = new HashSet<int> { baseZ };
        foreach (var box in placed)
        {
            if (ranks.TryGetValue(box.Sku, out var sr) && sr > rank) continue;
            if (!planes.TryGetValue(box.Z, out var plane)) planes[box.Z] = plane = new List<BoxPlacement>();
            plane.Add(box);
            if (seenBottoms.Add(box.Z)) bottoms.Add(box.Z);
        }
        var axes = new Dictionary<(bool X, int Size, int Gap), List<int>>();
        List<int> Axis(bool x, int size, int spacing)
        {
            var k = (x, size, spacing);
            if (!axes.TryGetValue(k, out var a))
                axes[k] = a = TopLayerMerger.CandidateAxes(placed, x, size, x ? pallet.Length : pallet.Width, spacing);
            return a;
        }
        var count = 0; var ordinal = 0;
        var obstacles = indexRows ? new TopScanObstacles(placed) : null;
        TopPlacementCandidate? incumbent = null;
        var spatial = policy == TopPlacementPolicy.SpaceCompact;
        foreach (var bottom in bottoms)
        {
        if (stop()) yield break;
        if (bestOnly && incumbent.HasValue)
        {
            // Used ONLY by callers selecting the single CompareTo-minimum, never DFS/All.
            // Any placement on a support plane has level >= 1 + its lowest support level.
            // Level and then Z precede coverage and all XY preferences in CompareTo.
            if (stop()) yield break;
            var minimumLevel = 1;
            if (bottom != baseZ)
            {
                if (!planes.TryGetValue(bottom, out var possibleSupports) || possibleSupports.Count == 0) continue;
                minimumLevel = possibleSupports.Min(b => b.StackLevel) + 1;
            }
            if (minimumLevel > incumbent.Value.Level || minimumLevel == incumbent.Value.Level &&
                (long)bottom + source.Height > incumbent.Value.Z) continue;
        }
        var localSpace = spatial ? new TopLocalSpace(placed, bottom, source.Height, bottom == baseZ ? gap : 0) : null;
        for (var rotation = 0; rotation < (source.Length == source.Width ? 1 : 2); rotation++)
        {
            var l = rotation == 0 ? source.Length : source.Width;
            var w = rotation == 0 ? source.Width : source.Length;
            if (l > pallet.Length || w > pallet.Width || bottom + source.Height > pallet.MaxStackHeight) continue;
            var spacing = bottom == baseZ ? gap : 0;
            var xs = Axis(true, l, spacing); var ys = Axis(false, w, spacing);
            planes.TryGetValue(bottom, out var supports);
            var supportRects = bestOnly && exactRowBounds && bottom != baseZ && supports != null
                ? supports.Select(TopLayerMerger.Footprint).ToArray() : null;
            var possibleColumns = supportRects == null ? null : new bool[xs.Count];
            if (possibleColumns != null)
                for (var xi = 0; xi < xs.Count; xi++)
                {
                    if ((xi & 255) == 0 && stop()) yield break;
                    long upperArea = 0;
                    foreach (var s in supportRects!) upperArea += (long)Math.Min(w, s.Height) *
                        Math.Max(0, Math.Min(xs[xi] + l, s.Right) - Math.Max(xs[xi], s.X));
                    possibleColumns[xi] = upperArea / ((double)l * w) + 1e-12 >= ratio;
                }
            foreach (var y in ys)
            {
            if (!spatial && bestOnly && exactRowBounds && bottom == baseZ && incumbent.HasValue && incumbent.Value.Level == 1 &&
                incumbent.Value.Z == (long)bottom + source.Height)
            {
                var minimumX = (long)l / 2; var cy = (long)y + w / 2; var near = incumbent.Value;
                // xs/ys are ascending and nonnegative; all later rows are farther away.
                if (minimumX * minimumX + cy * cy > (long)near.X * near.X + (long)near.Y * near.Y) break;
            }
            if (spatial && bestOnly && exactRowBounds && bottom == baseZ && incumbent.HasValue &&
                incumbent.Value.Level == 1 && incumbent.Value.Z == (long)bottom + source.Height &&
                localSpace!.RowGrowthBound(y, l, w) > incumbent.Value.Space.EnvelopeGrowth)
            { if (metrics != null) metrics.ScanSpatialBoundPrunes += xs.Count; continue; }
            if (supportRects != null)
            {
                if (stop()) yield break;
                long upperArea = 0;
                foreach (var s in supportRects) upperArea += (long)Math.Min(l, s.Width) *
                    Math.Max(0, Math.Min(y + w, s.Top) - Math.Max(y, s.Y));
                // Each support's X overlap can never exceed min(target L, support L).
                // This overestimates real contact area, so rejection is safe even for
                // separated supports. It never fills the holes between cartons.
                if (upperArea / ((double)l * w) + 1e-12 < ratio) continue;
            }
            obstacles?.SetRow(y, l, w, bottom, source.Height, spacing);
            for (var xi = 0; xi < xs.Count; xi++)
            {
                var x = xs[xi];
                if (metrics != null) metrics.ScanPositions++;
                if ((count++ & 255) == 0) { if (stop()) yield break; yield return TopPlacementCandidate.Pulse; }
                if (possibleColumns != null && !possibleColumns[xi]) continue;
                if (!spatial && bestOnly && bottom == baseZ && incumbent.HasValue && incumbent.Value.Level == 1 &&
                    incumbent.Value.Z == (long)bottom + source.Height)
                {
                    // On the pallet plane coverage=1 and alignment=0 for every candidate.
                    // Once Level/Z tie, a farther center cannot win the original comparer.
                    var cx = (long)x + l / 2; var cy = (long)y + w / 2;
                    var near = incumbent.Value;
                    if (cx * cx + cy * cy > (long)near.X * near.X + (long)near.Y * near.Y) continue;
                }
                if (spatial && bestOnly && exactRowBounds && bottom == baseZ && incumbent.HasValue &&
                    incumbent.Value.Level == 1 && incumbent.Value.Z == (long)bottom + source.Height &&
                    localSpace!.Growth(x, y, l, w) > incumbent.Value.Space.EnvelopeGrowth)
                { if (metrics != null) metrics.ScanSpatialBoundPrunes++; continue; }
                var rect = new Rect2(x, y, l, w);
                if (metrics != null) metrics.ScanGeometryChecks++;
                if (obstacles != null ? obstacles.Blocked(x) :
                    TopLayerMerger.IntersectsOrViolatesGap(rect, bottom, source.Height, placed, spacing)) continue;
                var level = 1; var coverage = 1.0; long alignment = 0;
                if (bottom != baseZ)
                {
                    if (supports == null) continue;
                    long area = 0; var maxLevel = 0; alignment = long.MaxValue;
                    foreach (var s in supports)
                    {
                        var footprint = TopLayerMerger.Footprint(s);
                        var dx = Math.Max(0, Math.Min(rect.Right, footprint.Right) - Math.Max(rect.X, footprint.X));
                        var dy = Math.Max(0, Math.Min(rect.Top, footprint.Top) - Math.Max(rect.Y, footprint.Y));
                        if (dx == 0 || dy == 0) continue;
                        area += (long)dx * dy; maxLevel = Math.Max(maxLevel, s.StackLevel);
                        alignment = Math.Min(alignment, Math.Abs((long)x + l / 2 - s.X) + Math.Abs((long)y + w / 2 - s.Y));
                    }
                    coverage = area / ((double)l * w);
                    if (maxLevel == 0 || coverage + 1e-12 < ratio) continue;
                    level = maxLevel + 1;
                }
                var spaceScore = localSpace?.Measure(rect) ?? default;
                if (spatial && metrics != null) metrics.ScanSpatialScores++;
                var candidate = new TopPlacementCandidate(x + l / 2, y + w / 2, bottom + source.Height, l, w,
                    rotation == 0 ? source.Orientation : source.Orientation == 1 ? 2 : 1, level, coverage, alignment, ordinal++, policy, spaceScore);
                if (bestOnly && (!incumbent.HasValue || candidate.CompareTo(incumbent.Value) < 0)) incumbent = candidate;
                yield return candidate;
                // All floor candidates in this row/pose tie on level, Z, coverage and
                // alignment. The first feasible (smallest X) beats every later one.
                if (!spatial && bestOnly && exactRowBounds && bottom == baseZ) break;
            }
            }
        }
        }
    }
    internal static BoxPlacement? Best(BoxPlacement source, IReadOnlyList<BoxPlacement> placed, int baseZ,
        PalletSpecification pallet, int gap, double ratio, IReadOnlyDictionary<string, int> ranks, Func<bool> stop)
    {
        TopPlacementCandidate? best = null;
        foreach (var c in Scan(source, placed, baseZ, pallet, gap, ratio, ranks, stop))
            if (!c.IsPulse && (!best.HasValue || c.CompareTo(best.Value) < 0)) best = c;
        return stop() || !best.HasValue ? null : best.Value.Materialize(source, placed, baseZ, ranks);
    }
    internal static IEnumerable<BoxPlacement> All(BoxPlacement source, IReadOnlyList<BoxPlacement> placed, int baseZ,
        PalletSpecification pallet, int gap, double ratio, IReadOnlyDictionary<string, int> ranks, Func<bool> stop)
    {
        var candidates = new List<TopPlacementCandidate>();
        foreach (var c in Scan(source, placed, baseZ, pallet, gap, ratio, ranks, stop)) if (!c.IsPulse) candidates.Add(c);
        if (stop()) yield break;
        candidates.Sort();
        foreach (var c in candidates) yield return c.Materialize(source, placed, baseZ, ranks);
    }
}
