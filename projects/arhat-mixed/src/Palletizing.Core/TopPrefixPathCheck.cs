using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;

namespace Palletizing.Core;

internal static class TopPrefixPathCheck
{
    // A valid fixed prefix with no nine-direction executable ordering cannot be repaired by adding
    // more obstacles/dependencies. Only used inside DeepSteps, whose placed boxes never move afterward.
    internal static bool Impossible(IReadOnlyList<BoxPlacement> placed, int baseZ, PlannerOptions options,
        IReadOnlyDictionary<string, int> ranks, Func<bool> stop, TopWorkMetrics? metrics)
    {
        if (!options.ApproachEnabled || placed.Count < 2 || stop()) return false;
        var started = Stopwatch.GetTimestamp();
        try
        {
            if (metrics != null) metrics.PrefixChecks++;
            var boxes = placed.Select(TopLayerMerger.CloneBox).ToList();
            foreach (var b in boxes) { b.PalletId = "PREFIX"; b.LayerIndex = 0; }
            var stacks = new[] { new ArhatStackPlan { StackId = "PREFIX", Layers = new List<LayerPlan> {
                new LayerPlan { Kind = LayerKind.Cartons, BaseZ = baseZ, Boxes = boxes } } } };
            var order = ranks.OrderBy(p => p.Value).Select(p => p.Key).ToList();
            // Invalid/incomplete support data is not a path impossibility certificate.
            if (!ApproachPlanner.ValidateGeometry(stacks, order, options, stop, out _) || stop()) return false;
            var status = ApproachPlanner.Plan(stacks, order, options, stop).Status;
            var impossible = !stop() && status == ApproachStatus.CandidateSearchExhausted;
            if (impossible && metrics != null) metrics.PrefixPrunes++;
            return impossible;
        }
        finally { if (metrics != null) metrics.PrefixTicks += Stopwatch.GetTimestamp() - started; }
    }
}
