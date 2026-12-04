using System;
using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>Exact row-local projection of the existing 3D overlap/gap predicate; no coordinate pruning.</summary>
internal sealed class TopScanObstacles
{
    private readonly Rect2[] rects;
    private readonly int[] bottoms, tops;
    private readonly int[] lowX, highX;
    private int count;
    internal TopScanObstacles(IReadOnlyList<BoxPlacement> placed)
    {
        rects = new Rect2[placed.Count]; bottoms = new int[placed.Count]; tops = new int[placed.Count];
        lowX = new int[placed.Count]; highX = new int[placed.Count];
        for (var i = 0; i < placed.Count; i++)
        { rects[i] = TopLayerMerger.Footprint(placed[i]); bottoms[i] = placed[i].Z - placed[i].Height; tops[i] = placed[i].Z; }
    }
    internal void SetRow(int y, int length, int width, int bottom, int height, int gap)
    {
        count = 0; gap = Math.Max(0, gap);
        for (var i = 0; i < rects.Length; i++)
        {
            if (bottom >= tops[i] || bottom + height <= bottoms[i]) continue;
            var r = rects[i];
            if (y + width + gap <= r.Y || r.Top + gap <= y) continue;
            // Both interval endpoints are open: exact touching / exact requested gap is allowed.
            lowX[count] = r.X - length - gap; highX[count++] = r.Right + gap;
        }
    }
    internal bool Blocked(int x)
    {
        for (var i = 0; i < count; i++) if (x > lowX[i] && x < highX[i]) return true;
        return false;
    }
}
