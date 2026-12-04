using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Per-order geometry identities; only the joint block phase ignores the original layer split.</summary>
internal static class TopGeometryKey
{
    internal static string Create(int phase, int baseZ, IEnumerable<BoxPlacement> lower, IEnumerable<BoxPlacement> upper,
        bool normalizeJointRectangles = false)
    {
        string Contents(IEnumerable<BoxPlacement> boxes, bool coordinates) => string.Join(";", boxes.OrderBy(b => b.Sequence)
            .ThenBy(b => b.PlacementId, StringComparer.Ordinal)
            .Select(b => $"{b.PlacementId.Length}:{b.PlacementId},{b.Sku.Length}:{b.Sku},{b.Sequence},{b.Length},{b.Width},{b.Height},{b.Orientation}" +
                (coordinates ? $",{b.X},{b.Y},{b.Z}" : "")));
        // Phase 1 starts from Ordered(lower.Concat(upper)), then creates a fresh block and greedy continuation.
        // Neither the original split nor XY/Z is read. Do not apply this identity to fixed-lower or compact-two-level work.
        if (phase == 1 && !normalizeJointRectangles) return phase + "|" + baseZ + "|joint|" + Contents(lower.Concat(upper), false);
        if (phase == 1) return phase + "|" + baseZ + "|joint-normalized|" + string.Join(";", lower.Concat(upper)
            .OrderBy(b => b.Sequence).ThenBy(b => b.PlacementId, StringComparer.Ordinal)
            .Select(b => $"{b.PlacementId.Length}:{b.PlacementId},{b.Sku.Length}:{b.Sku},{b.Sequence}," +
                $"{(b.Orientation == 2 ? b.Width : b.Length)},{(b.Orientation == 2 ? b.Length : b.Width)},{b.Height}," +
                // Fresh columns/block reset orientation. Greedy continuation considers both
                // rectangular poses and compares ABSOLUTE Orientation, so its minimum is the
                // same regardless of the starting pose. Squares have only one scan pose:
                // retain their Orientation (the nonsquare tool may rotate with them).
                $"{(b.Length == b.Width ? b.Orientation : 1)}"));
        return phase + "|" + baseZ + "|" + Contents(lower, phase == 2 || phase == 3) + "|" + Contents(upper, false);
    }
}
