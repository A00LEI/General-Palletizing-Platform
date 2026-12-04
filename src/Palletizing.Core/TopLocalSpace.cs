using System;
using System.Collections.Generic;

namespace Palletizing.Core;

// Incremental local proxy, NOT a support certificate or an exact free-space partition.
// Only cartons whose solid heights overlap the candidate band participate. A group
// translated inside the pallet has the same spatial score; the origin is irrelevant.
internal readonly struct TopLocalSpaceScore : IComparable<TopLocalSpaceScore>
{
    internal readonly long EnvelopeGrowth, NarrowGapArea, AlignedEdge, NearestSquared;
    internal TopLocalSpaceScore(long growth, long gaps, long edge, long nearest)
    { EnvelopeGrowth = growth; NarrowGapArea = gaps; AlignedEdge = edge; NearestSquared = nearest; }
    public int CompareTo(TopLocalSpaceScore other)
    {
        int c;
        if ((c = EnvelopeGrowth.CompareTo(other.EnvelopeGrowth)) != 0 ||
            (c = NarrowGapArea.CompareTo(other.NarrowGapArea)) != 0 ||
            (c = other.AlignedEdge.CompareTo(AlignedEdge)) != 0) return c;
        return NearestSquared.CompareTo(other.NearestSquared);
    }
}

internal sealed class TopLocalSpace
{
    private readonly List<Rect2> neighbors = new List<Rect2>();
    private readonly int gap;
    private readonly long minX, minY, maxX, maxY, area;
    internal TopLocalSpace(IReadOnlyList<BoxPlacement> placed, int bottom, int height, int gap)
    {
        this.gap = gap;
        long x0 = long.MaxValue, y0 = long.MaxValue, x1 = long.MinValue, y1 = long.MinValue;
        foreach (var b in placed)
        {
            if (b.Z <= bottom || (long)b.Z - b.Height >= (long)bottom + height) continue;
            var r = TopLayerMerger.Footprint(b); neighbors.Add(r);
            x0 = Math.Min(x0, r.X); y0 = Math.Min(y0, r.Y);
            x1 = Math.Max(x1, r.Right); y1 = Math.Max(y1, r.Top);
        }
        if (neighbors.Count == 0) return;
        minX = x0; minY = y0; maxX = x1; maxY = y1; area = (x1 - x0) * (y1 - y0);
    }

    internal long Growth(int x, int y, int l, int w) => neighbors.Count == 0 ? 0 :
        (Math.Max(maxX, (long)x + l) - Math.Min(minX, x)) *
        (Math.Max(maxY, (long)y + w) - Math.Min(minY, y)) - area;

    // Optimistic minimum over all X at this row. No monotonic assumption across Y:
    // rows before the existing frame can become BETTER as Y increases.
    internal long RowGrowthBound(int y, int l, int w) => neighbors.Count == 0 ? 0 :
        Math.Max(maxX - minX, l) * (Math.Max(maxY, (long)y + w) - Math.Min(minY, y)) - area;

    internal TopLocalSpaceScore Measure(Rect2 r)
    {
        long gaps = 0, aligned = 0, nearest = long.MaxValue;
        var shortSide = Math.Min(r.Width, r.Height);
        foreach (var n in neighbors)
        {
            long dx = Math.Max(0, Math.Max((long)n.X - r.Right, (long)r.X - n.Right));
            long dy = Math.Max(0, Math.Max((long)n.Y - r.Top, (long)r.Y - n.Top));
            nearest = Math.Min(nearest, dx * dx + dy * dy);
            long overlapY = Math.Max(0, Math.Min(r.Top, n.Top) - Math.Max(r.Y, n.Y));
            long overlapX = Math.Max(0, Math.Min(r.Right, n.Right) - Math.Max(r.X, n.X));
            // Penalize narrow residual face gaps beyond intentional carton spacing.
            // Pairwise areas may overlap: this is a cheap proxy, never a claim that
            // these gaps cannot fit a later (possibly smaller) SKU.
            if (overlapY > 0)
            {
                if (dx > gap && dx - gap < shortSide) gaps += (dx - gap) * overlapY;
                if (dx == gap) aligned += overlapY;
            }
            if (overlapX > 0)
            {
                if (dy > gap && dy - gap < shortSide) gaps += (dy - gap) * overlapX;
                if (dy == gap) aligned += overlapX;
            }
        }
        return new TopLocalSpaceScore(Growth(r.X, r.Y, r.Width, r.Height), gaps, aligned,
            nearest == long.MaxValue ? 0 : nearest);
    }
}
