using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Read-only parent views during scoring; detach every retained parent object before execution mutations.</summary>
internal sealed class TopTrialCopy
{
    private readonly int targetIndex, retainedLayers;
    private bool detached;
    internal List<ArhatStackPlan> Stacks { get; }
    internal ArhatStackPlan Target => Stacks[targetIndex];
    internal int SharedCartons { get; }
    internal int DiscardedCartons { get; }

    internal TopTrialCopy(IReadOnlyList<ArhatStackPlan> parent, int index)
    {
        var original = parent[index];
        if (original.Layers.Count < 3) throw new ArgumentException("Top merge requires an original layer pair.", nameof(parent));
        targetIndex = index; retainedLayers = original.Layers.Count - 3;
        Stacks = parent.ToList();
        Stacks[index] = new ArhatStackPlan { StackId = original.StackId, TotalHeight = original.TotalHeight,
            VolumeUtilization = original.VolumeUtilization, Layers = original.Layers.Take(retainedLayers).ToList() };
        SharedCartons = Stacks.Sum(s => s.Layers.Sum(l => l.Boxes.Count));
        DiscardedCartons = original.Layers.Skip(retainedLayers).Sum(l => l.Boxes.Count);
    }

    internal void DetachForExecution()
    {
        if (detached) return;
        for (var i = 0; i < Stacks.Count; i++)
        {
            if (i != targetIndex) Stacks[i] = TopLayerMerger.CloneStack(Stacks[i]);
            else for (var layer = 0; layer < retainedLayers; layer++)
                Target.Layers[layer] = TopLayerMerger.CloneLayer(Target.Layers[layer]);
        }
        detached = true;
    }
}
