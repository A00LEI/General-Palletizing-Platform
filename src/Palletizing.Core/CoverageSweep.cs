using System;
using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>Same integer rectangle union as the reference: sort Y once, stream each X strip without temporary intervals.</summary>
internal static class CoverageSweep
{
    private static readonly Comparison<Rect2> ByY = (a, b) => a.Y.CompareTo(b.Y);
    internal static double Ratio(Rect2 target, IEnumerable<BoxPlacement> supports)
    {
        var clips = new List<Rect2>(); var xs = new List<int>();
        foreach (var box in supports)
        {
            var r = TopLayerMerger.Footprint(box);
            var x = Math.Max(target.X, r.X); var y = Math.Max(target.Y, r.Y);
            var width = Math.Max(0, Math.Min(target.Right, r.Right) - x);
            var height = Math.Max(0, Math.Min(target.Top, r.Top) - y);
            if (width == 0 || height == 0) continue;
            var clip = new Rect2(x, y, width, height);
            clips.Add(clip); xs.Add(clip.X); xs.Add(clip.Right);
        }
        clips.Sort(ByY); xs.Sort();
        long area = 0;
        for (var i = 0; i + 1 < xs.Count; i++)
        {
            var x1 = xs[i]; var x2 = xs[i + 1];
            if (x1 == x2) continue;
            var active = false; var start = 0; var end = 0; long covered = 0;
            foreach (var clip in clips)
            {
                if (clip.X >= x2 || clip.Right <= x1) continue;
                if (!active) { start = clip.Y; end = clip.Top; active = true; }
                else if (clip.Y > end) { covered += end - start; start = clip.Y; end = clip.Top; }
                else end = Math.Max(end, clip.Top);
            }
            if (active) covered += end - start;
            area += (long)(x2 - x1) * covered;
        }
        return target.Area == 0 ? 0 : (double)area / target.Area;
    }
}
