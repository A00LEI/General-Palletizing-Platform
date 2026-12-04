using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>Necessary final-height bound for this scheduler's original-top-pair-only continuation.</summary>
internal static class TopHeightBound
{
    // Exact scalar form of Exceeds for an immutable original parent. Computing it
    // once avoids scanning all its cartons at every cooperative null pulse.
    internal static long MinimumPossibleHeight(IReadOnlyList<ArhatStackPlan> stacks)
    {
        long minimum = 0;
        foreach (var stack in stacks)
        {
            var layers = stack.Layers; var n = layers.Count;
            var eligible = FixedPatternPolicy.CanMergeTop(stack);
            for (var i = 0; i < n; i++)
                foreach (var b in layers[i].Boxes)
                {
                    var height = eligible && i >= n - 3 ? (long)layers[n - 3].BaseZ + b.Height : b.Z;
                    if (height > minimum) minimum = height;
                }
        }
        return minimum;
    }
    internal static bool Exceeds(IReadOnlyList<ArhatStackPlan> stacks, int knownMinimum, int allowance)
    {
        // No certified minimum means no height pruning (including test-only incumbents).
        if (knownMinimum <= 0) return false;
        var limit = (long)knownMinimum + allowance;
        foreach (var stack in stacks)
        {
            var layers = stack.Layers; var n = layers.Count;
            var eligible = FixedPatternPolicy.CanMergeTop(stack);
            var immutable = eligible ? n - 3 : n;
            for (var i = 0; i < immutable; i++)
                foreach (var b in layers[i].Boxes) if (b.Z > limit) return true;
            if (eligible)
            {
                // Every carton in the removed pair remains above this base. Ignore all additional
                // support/packing restrictions: this intentionally underestimates achievable height.
                var baseZ = layers[n - 3].BaseZ;
                foreach (var b in layers[n - 3].Boxes) if ((long)baseZ + b.Height > limit) return true;
                foreach (var b in layers[n - 1].Boxes) if ((long)baseZ + b.Height > limit) return true;
            }
        }
        return false;
    }
}
