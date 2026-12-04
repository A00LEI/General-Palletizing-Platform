using Palletizing.Core;

namespace Palletizing.Testing;

public sealed record HeightOccupancySlice(int Bottom, int Top, double Ratio)
{
    public string Label => $"{Bottom}–{Top}mm  {Ratio:P1}";
}

/// <summary>Viewer inspection only. Real carton footprint union / full pallet area, not local bounding-box fill.</summary>
public static class PalletOccupancy
{
    public static IReadOnlyList<HeightOccupancySlice> Measure(IEnumerable<BoxPlacement> source, PalletSpecification pallet)
    {
        if (pallet.Length <= 0 || pallet.Width <= 0) return Array.Empty<HeightOccupancySlice>();
        var boxes = source.Where(b => b.Length > 0 && b.Width > 0 && b.Height > 0).ToArray();
        var zs = boxes.SelectMany(b => new[] { Math.Max(0, b.Z - b.Height), Math.Max(0, b.Z) })
            .Append(0).Distinct().OrderBy(z => z).ToArray();
        var result = new List<HeightOccupancySlice>();
        for (var z = 0; z + 1 < zs.Length; z++)
        {
            // Match the core integer footprint convention. Clip to the pallet for imported diagnostic results.
            var rects = boxes.Where(b => b.Z > zs[z] && b.Z - b.Height < zs[z + 1]).Select(b => {
                var x = (long)b.X - b.Length / 2; var y = (long)b.Y - b.Width / 2;
                return (X: Math.Max(0, x), Y: Math.Max(0, y), R: Math.Min(pallet.Length, x + b.Length), T: Math.Min(pallet.Width, y + b.Width));
            }).Where(r => r.R > r.X && r.T > r.Y).ToArray();
            var xs = rects.SelectMany(r => new[] { r.X, r.R }).Distinct().OrderBy(x => x).ToArray();
            double area = 0;
            for (var x = 0; x + 1 < xs.Length; x++)
            {
                var intervals = rects.Where(r => r.X < xs[x + 1] && r.R > xs[x]).OrderBy(r => r.Y).ToArray();
                long start = 0, end = 0, covered = 0;
                foreach (var r in intervals)
                    if (r.Y > end) { covered += end - start; start = r.Y; end = r.T; }
                    else end = Math.Max(end, r.T);
                covered += end - start;
                area += (double)(xs[x + 1] - xs[x]) * covered;
            }
            result.Add(new(zs[z], zs[z + 1], area / ((double)pallet.Length * pallet.Width)));
        }
        return result;
    }
}
