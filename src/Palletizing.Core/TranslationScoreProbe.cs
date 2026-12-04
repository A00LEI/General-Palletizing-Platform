using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Necessary score improvement for a rigid XY move in an already validated single-stack layout.</summary>
internal sealed class TranslationScoreProbe
{
    private sealed class Band
    {
        internal Rect2[] Moving = null!, Still = null!;
        internal Rect2 MovingFrame, StillFrame;
        internal double[] MovingNearest = null!, StillNearest = null!, MovingWork = null!, StillWork = null!;
        internal double Area;
        internal int Height;
    }
    private readonly List<Band> bands = new List<Band>();
    internal TranslationScoreProbe(IReadOnlyList<BoxPlacement> boxes, ISet<string> moving)
    {
        var zs = boxes.SelectMany(b => new[] { b.Z - b.Height, b.Z }).Distinct().OrderBy(z => z).ToArray();
        for (var z = 0; z + 1 < zs.Length; z++)
        {
            var active = boxes.Where(b => b.Z > zs[z] && b.Z - b.Height < zs[z + 1]).ToList();
            if (active.Count == 0) continue;
            var move = active.Where(b => moving.Contains(b.PlacementId)).ToList();
            var rest = active.Where(b => !moving.Contains(b.PlacementId)).ToList();
            var band = new Band { Moving = move.Select(TopLayerMerger.Footprint).ToArray(),
                Still = rest.Select(TopLayerMerger.Footprint).ToArray(),
                MovingFrame = move.Count == 0 ? default : LayoutScoring.Frame(move),
                StillFrame = rest.Count == 0 ? default : LayoutScoring.Frame(rest),
                Height = zs[z + 1] - zs[z], Area = active.Sum(b => (double)b.Length * b.Width) };
            band.MovingNearest = Nearest(band.Moving); band.StillNearest = Nearest(band.Still);
            band.MovingWork = new double[band.Moving.Length]; band.StillWork = new double[band.Still.Length];
            bands.Add(band);
        }
    }
    private static double Squared(Rect2 a, Rect2 b, int dx = 0, int dy = 0)
    {
        var x = Math.Max(0, Math.Max(a.X + dx - b.Right, b.X - a.Right - dx));
        var y = Math.Max(0, Math.Max(a.Y + dy - b.Top, b.Y - a.Top - dy));
        return (double)x * x + (double)y * y;
    }
    private static double[] Nearest(Rect2[] rectangles)
    {
        var values = Enumerable.Repeat(double.PositiveInfinity, rectangles.Length).ToArray();
        for (var i = 0; i < values.Length; i++) for (var j = i + 1; j < values.Length; j++)
        { var d = Squared(rectangles[i], rectangles[j]); values[i] = Math.Min(values[i], d); values[j] = Math.Min(values[j], d); }
        return values;
    }
    // Call ONLY after verifying the translated solids are disjoint. Same-height slice
    // area then equals the sum of real footprints; no bounding-box holes count as material.
    internal bool MayImprove(int dx, int dy, LayoutQuality current)
    {
        double empty = 0, height = 0;
        foreach (var band in bands)
        {
            var a = band.MovingFrame; var b = band.StillFrame;
            var area = band.Moving.Length == 0 ? b.Area : band.Still.Length == 0 ? a.Area :
                (long)(Math.Max(a.Right + dx, b.Right) - Math.Min(a.X + dx, b.X)) *
                (Math.Max(a.Top + dy, b.Top) - Math.Min(a.Y + dy, b.Y));
            empty += (1 - band.Area / area) * band.Height; height += band.Height;
        }
        var difference = (height == 0 ? 0 : empty / height) - current.SlabVoidRatio;
        if (difference > 1e-10) return false;
        if (difference < -1e-10) return true;
        var isolationSquared = 0.0;
        foreach (var band in bands)
        {
            if (band.Moving.Length + band.Still.Length < 2) continue;
            Array.Copy(band.MovingNearest, band.MovingWork, band.Moving.Length);
            Array.Copy(band.StillNearest, band.StillWork, band.Still.Length);
            for (var i = 0; i < band.Moving.Length; i++) for (var j = 0; j < band.Still.Length; j++)
            {
                var d = Squared(band.Moving[i], band.Still[j], dx, dy);
                band.MovingWork[i] = Math.Min(band.MovingWork[i], d); band.StillWork[j] = Math.Min(band.StillWork[j], d);
            }
            foreach (var d in band.MovingWork) isolationSquared = Math.Max(isolationSquared, d);
            foreach (var d in band.StillWork) isolationSquared = Math.Max(isolationSquared, d);
        }
        return Math.Sqrt(isolationSquared) - current.MaximumIsolation <= 1e-10;
    }
}
