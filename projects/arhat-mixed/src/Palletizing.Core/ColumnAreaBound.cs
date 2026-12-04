using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

// Necessary 2D area after conservative integer scaling. Does not assert packability.
// In an actual packing, extend each box to +X/+Y by gap, and the pallet by gap.
// For any positive q,r, mapping origins to floor(x/q),floor(y/r) and sizes to
// floor(w/q),floor(h/r) preserves boundaries and separation. Thus scaled box area
// cannot exceed scaled pallet area. Taking each box's minimum over BOTH rotations
// further relaxes the condition; it never rejects an allowed rotated packing.
internal static class ColumnAreaBound
{
    internal static bool MayFit(int length, int width, IReadOnlyList<BoxToken> tokens, int gap,
        Func<bool> stop, TopWorkMetrics? metrics = null)
    {
        if (length <= 0 || width <= 0 || gap < 0) return true; // Validation belongs to caller.
        var l = (long)length + gap; var w = (long)width + gap;
        var sizes = tokens.Select(t => ((long)t.Line.Length + gap, (long)t.Line.Width + gap)).ToArray();
        if (sizes.Any(s => s.Item1 <= 0 || s.Item2 <= 0)) return true;
        // These are proof probes, not packing-coordinate candidates or a search cap.
        var scales = sizes.SelectMany(s => new[] { s.Item1, s.Item2 }).Concat(new[] { 1L })
            .Distinct().OrderBy(x => x).ToArray();
        foreach (var q in scales)
        foreach (var r in scales)
        {
            if (stop()) return true; // Interrupted proof is unknown, never impossible.
            if (q > l || r > w || q == 1 && r == 1) continue;
            if (metrics != null) metrics.ColumnAreaChecks++;
            decimal used = 0, available = (decimal)(l / q) * (w / r);
            foreach (var s in sizes)
            {
                if (stop()) return true;
                used += Math.Min((decimal)(s.Item1 / q) * (s.Item2 / r),
                    (decimal)(s.Item2 / q) * (s.Item1 / r));
                if (used > available)
                {
                    if (metrics != null) metrics.ColumnAreaPrunes++;
                    return false;
                }
            }
        }
        return true;
    }
}
