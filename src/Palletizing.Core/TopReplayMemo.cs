using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;

namespace Palletizing.Core;

/// <summary>Order-local successful replay certificates, never path-search results or no-good entries.</summary>
internal sealed class TopReplayMemo
{
    private sealed class Passed { internal static readonly Passed Value = new Passed(); }
    private readonly CompletedCache<Passed> cache;
    internal TopReplayMemo(long budget = 32L * 1024 * 1024) { cache = new CompletedCache<Passed>(budget); }
    internal long Hits { get; private set; }
    internal long Misses { get; private set; }
    internal long Replays { get; private set; }
    internal long KeyTicks { get; private set; }
    internal long Bytes => cache.Bytes;
    internal long Evictions => cache.Evictions;

    internal ApproachStatus Check(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> order,
        PlannerOptions options, Func<bool> stop)
    {
        ApproachStatus Stopped() => options.CancellationToken.IsCancellationRequested
            ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached;
        if (stop()) return Stopped();
        var started = Stopwatch.GetTimestamp();
        string? key;
        try { key = Key(stacks, order, options, stop); }
        finally { KeyTicks += Stopwatch.GetTimestamp() - started; }
        if (key == null || stop()) return Stopped();
        // CompletedCache uses full ordinal string equality, not a hash-only comparison.
        if (cache.TryGet(key, out _)) { Hits++; return stop() ? Stopped() : ApproachStatus.Passed; }
        Misses++; Replays++;
        var status = ApproachPlanner.Plan(stacks, order, options, stop, replayOnly: true).Status;
        if (stop()) return Stopped();
        if (status == ApproachStatus.Passed) cache.Put(key, Passed.Value, 16);
        return status;
    }

    // Length-prefixed strings and fixed-width UTF-16 words preserve every bit, including double coordinates.
    // This is an in-memory exact key, not text/JSON and not a persistence format.
    internal static string? Key(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> order,
        PlannerOptions o, Func<bool> stop)
    {
        var key = new StringBuilder();
        void I(int v) { key.Append((char)v).Append((char)((uint)v >> 16)); }
        void L(long v) { I((int)v); I((int)(v >> 32)); }
        void D(double v) => L(BitConverter.DoubleToInt64Bits(v));
        void B(bool v) => key.Append(v ? '1' : '0');
        void S(string? v) { I(v?.Length ?? -1); if (v != null) key.Append(v); }
        // Include all scalar run configuration, even options currently irrelevant to replay.
        I(o.Pallet.Length); I(o.Pallet.Width); I(o.Pallet.MaxStackHeight); I(o.Pallet.IntermediatePalletHeight);
        I(o.MaxSearchStates); L(o.MaxPlanningTime.Ticks); I(o.ArhatCartonGap);
        B(o.ApproachEnabled); D(o.ApproachHorizontalFactor); D(o.ApproachHeightFactor); D(o.ApproachSqueezeClearance);
        B(o.TopQualityEnabled); I(o.TopQualityHeightAllowance); B(o.TopLayerMergeEnabled);
        D(o.TopMergeMinSupportRatio); B(o.CollisionEnabled);
        I((int)o.SearchStrategy); I((int)o.QualityPolicy); I((int)o.TopPlacementPolicy);
        B(o.Gripper != null);
        if (o.Gripper != null)
        {
            var g = o.Gripper;
            I((int)g.Anchor);
            I(g.Length); I(g.Width); I(g.Height); I(g.ClearanceXY); I(g.ClearanceZ); D(g.ContactHeight); B(g.RotateWithCarton);
        }
        I(order.Count); foreach (var sku in order) S(sku);
        I(stacks.Count);
        foreach (var stack in stacks)
        {
            if (stop()) return null;
            S(stack.StackId); I(stack.TotalHeight); D(stack.VolumeUtilization); I(stack.Layers.Count);
            foreach (var layer in stack.Layers)
            {
                I(layer.LayerIndex); I((int)layer.Kind); I(layer.BaseZ); I(layer.Height);
                S(layer.FixedPatternBlockId);
                B(layer.HasIntermediatePalletAbove); B(layer.IsFixedPattern); B(layer.FullLayerSupport); B(layer.IsTopMerged);
                I(layer.Boxes.Count);
                foreach (var b in layer.Boxes)
                {
                    if (stop()) return null;
                    S(b.PlacementId); I(b.Sequence); S(b.Sku); S(b.PalletId); I((int)b.Station); I(b.LayerIndex);
                    I(b.X); I(b.Y); I(b.Z); I(b.Length); I(b.Width); I(b.Height); I(b.Orientation); I(b.Weight);
                    B(b.SupportColumn); I(b.StackLevel); I(b.SupportedByPlacementIds.Count);
                    foreach (var id in b.SupportedByPlacementIds) S(id);
                    B(b.ApproachPoint != null);
                    if (b.ApproachPoint != null) { D(b.ApproachPoint.X); D(b.ApproachPoint.Y); D(b.ApproachPoint.Z); }
                }
            }
        }
        return stop() ? null : key.ToString();
    }
}
