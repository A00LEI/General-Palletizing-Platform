using System;
using System.Linq;
using System.Text;

namespace Palletizing.Core;

/// <summary>Private immutable scheduler snapshots; never return pooled objects as executable results.</summary>
internal sealed class TopSnapshotPool
{
    private readonly CompletedCache<LayerPlan> layers = new CompletedCache<LayerPlan>(32L * 1024 * 1024);
    internal long Hits { get; private set; }
    internal long Misses { get; private set; }
    internal long Bytes => layers.Bytes;
    internal OrderPlanner.CandidatePlan Snapshot(OrderPlanner.CandidatePlan source)
    {
        var stacks = source.Stacks.Select(s => new ArhatStackPlan { StackId = s.StackId, TotalHeight = s.TotalHeight,
            VolumeUtilization = s.VolumeUtilization, Layers = s.Layers.Select(Layer).ToList() }).ToList();
        // Only fields read by TopWorkScheduler. Mutable execution/quality reports are not shared snapshots.
        return new OrderPlanner.CandidatePlan { Stacks = stacks, Order = source.Order,
            AddedPallets = source.AddedPallets, SavedPallets = source.SavedPallets,
            Warnings = new System.Collections.Generic.List<PlanIssue>(source.Warnings),
            ValidationMilliseconds = source.ValidationMilliseconds,
            Approach = new ApproachReport { PalletChanges = source.Approach.PalletChanges } };
    }
    private LayerPlan Layer(LayerPlan source)
    {
        var key = Key(source);
        if (layers.TryGet(key, out var shared)) { Hits++; return shared; }
        Misses++;
        var copy = TopLayerMerger.CloneLayer(source);
        layers.Put(key, copy, 128 + copy.Boxes.Sum(b => 256L + 2L * (b.PlacementId.Length + b.Sku.Length + b.PalletId.Length)
            + b.SupportedByPlacementIds.Sum(id => 24L + 2L * id.Length)));
        return copy;
    }
    internal static string Key(LayerPlan layer)
    {
        var key = new StringBuilder();
        void I(int v) { key.Append((char)v).Append((char)((uint)v >> 16)); }
        void D(double v) { var bits = BitConverter.DoubleToInt64Bits(v); I((int)bits); I((int)(bits >> 32)); }
        void B(bool v) => key.Append(v ? '1' : '0');
        void S(string? v) { I(v?.Length ?? -1); if (v != null) key.Append(v); }
        I(layer.LayerIndex); I((int)layer.Kind); I(layer.BaseZ); I(layer.Height);
        S(layer.FixedPatternBlockId);
        B(layer.HasIntermediatePalletAbove); B(layer.IsFixedPattern); B(layer.FullLayerSupport); B(layer.IsTopMerged);
        I(layer.Boxes.Count);
        foreach (var b in layer.Boxes)
        {
            S(b.PlacementId); I(b.Sequence); S(b.Sku); S(b.PalletId); I((int)b.Station); I(b.LayerIndex);
            I(b.X); I(b.Y); I(b.Z); I(b.Length); I(b.Width); I(b.Height); I(b.Orientation); I(b.Weight);
            B(b.SupportColumn); I(b.StackLevel); I(b.SupportedByPlacementIds.Count);
            foreach (var id in b.SupportedByPlacementIds) S(id);
            B(b.ApproachPoint != null);
            if (b.ApproachPoint != null) { D(b.ApproachPoint.X); D(b.ApproachPoint.Y); D(b.ApproachPoint.Z); }
        }
        return key.ToString();
    }
}
