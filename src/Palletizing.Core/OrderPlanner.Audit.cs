using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    private static void AuditCandidate(PlannerOptions options, string stage, CandidatePlan candidate)
    {
        if (options.SearchAudit == null) return;
        options.SearchAudit(stage, string.Join(",", candidate.Order.Select(l => l.Sku)) +
            $"|stacks={candidate.Stacks.Count}|pallets={CandidatePhysicalPallets(candidate)}|height={candidate.Quality.Height}" +
            "|bases=" + string.Join(",", candidate.Stacks.Select(s => s.Layers.Last().BaseZ)));
    }

    // Local-test seam: original fixed choices, geometry, path and replay. Does NOT seed production search.
    internal static List<CandidatePlan> AuditFixedOrder(PlannerOptions options, List<OrderLine> order, PlanningClock clock)
    {
        var quantities = order.ToDictionary(l => l.Sku, l => l.Quantity);
        var fallbacks = FindFixedPatternFallbacks(options.Pallet, order);
        var result = new List<CandidatePlan>(); var memo = new ApproachCollisionMemo();
        foreach (var fixedSkus in FixedLayerChoices(order, quantities, fallbacks))
        {
            var evaluation = EvaluateExecutable(new SearchWorkItem(order, fixedSkus), options, quantities,
                fallbacks, clock, memo, int.MaxValue, int.MaxValue, new FixedRetention(0,0), 1, _ => { });
            result.AddRange(evaluation.Deferred);
        }
        return result;
    }
}
