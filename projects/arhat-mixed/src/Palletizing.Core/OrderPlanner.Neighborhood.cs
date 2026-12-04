using System.Collections.Generic;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    internal static bool QueueIncumbentNeighborhood(IReadOnlyList<OrderLine> order, ISet<string> supportSkus,
        Queue<List<OrderLine>> queue, ISet<string> queued, ISet<string> evaluated, ISet<string> expanded)
    {
        if (!expanded.Add(OrderKey(order))) return false;
        // Every generated neighbor is either queued, evaluated, or skipped as an exact duplicate.
        // No candidate cap or score pruning; the original fallback permutation stream remains intact.
        EnqueueLocalOrders(order, supportSkus, queue, queued, evaluated);
        return true;
    }
}
