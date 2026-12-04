using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Single-owner shared continuation for pure column packing, independent of fixed lower XY.</summary>
internal sealed class TopColumnMemo : IDisposable
{
    private sealed class Entry
    {
        internal IEnumerator<List<BoxPlacement>?>? Cursor;
        internal readonly List<List<BoxPlacement>> Results = new List<List<BoxPlacement>>();
        internal bool Complete;
    }
    private readonly Dictionary<string, Entry> active = new Dictionary<string, Entry>(StringComparer.Ordinal);
    private readonly CompletedCache<Entry> completed = new CompletedCache<Entry>(16L * 1024 * 1024);
    private readonly PlannerOptions options;
    private readonly Func<bool> stop;
    private readonly TopWorkMetrics? metrics;
    internal readonly FootprintPackingService Footprints;
    internal long Created { get; private set; }
    internal long Hits { get; private set; }
    internal int ActiveCount => active.Count;
    internal long CacheBytes => completed.Bytes;
    internal TopColumnMemo(PlannerOptions options, Func<bool> stop, TopWorkMetrics? metrics = null)
    { this.options = options; this.stop = stop; this.metrics = metrics; Footprints = new FootprintPackingService(stop, metrics); }

    internal IEnumerable<List<BoxPlacement>?> Steps(IReadOnlyList<BoxPlacement> source, int baseZ,
        IReadOnlyDictionary<string, int> ranks, int levels, bool exhaustive, bool crossSku = false)
    {
        // ColumnSteps ignores source XY/Z and input layer split. Preserve canonical IDs and all ordering fields.
        var key = options.Pallet.Length + "," + options.Pallet.Width + "," + options.Pallet.MaxStackHeight + "," +
            options.ArhatCartonGap + "|" + baseZ + "|" + levels + "|" + exhaustive + "|" + string.Join(";", source
            .OrderBy(b => ranks[b.Sku]).ThenBy(b => b.Sequence).ThenBy(b => b.PlacementId, StringComparer.Ordinal)
            .Select(b => $"{b.PlacementId.Length}:{b.PlacementId},{b.Sku.Length}:{b.Sku},{b.Sequence}," +
                $"{(b.Orientation == 1 ? b.Length : b.Width)},{(b.Orientation == 1 ? b.Width : b.Length)},{b.Height}"));
        key += "|cross:" + crossSku + (crossSku ? "|" + ContinuousGeometryRuns.RankGaps(source,ranks) : "");
        if (!active.TryGetValue(key, out var entry) && !completed.TryGet(key, out entry!))
        {
            entry = new Entry { Cursor = TopLayerMerger.ColumnSteps(source, baseZ, options.Pallet,
                options.ArhatCartonGap, ranks, levels, stop, exhaustive, metrics,
                options.SearchStrategy == PlannerSearchStrategy.Structured ? Footprints : null,
                finiteVariants: options.SearchStrategy == PlannerSearchStrategy.Structured, crossSku: crossSku).GetEnumerator() };
            active.Add(key, entry); Created++;
        }
        else Hits++;
        var index = 0; // Each reader consumes all results independently; null pulses aren't cached results.
        while (!stop())
        {
            if (index < entry.Results.Count) { yield return entry.Results[index++]; continue; }
            if (entry.Complete) yield break;
            if (!entry.Cursor!.MoveNext())
            {
                if (stop()) yield break; // Interrupted is not a completed failure.
                entry.Complete = true; entry.Cursor.Dispose(); entry.Cursor = null;
                active.Remove(key);
                completed.Put(key, entry, 128L + entry.Results.Sum(layout => 64L + layout.Sum(b =>
                    256L + 2L * (b.PlacementId.Length + b.Sku.Length + b.PalletId.Length) +
                    b.SupportedByPlacementIds.Sum(id => 24L + 2L * id.Length))));
                continue;
            }
            var raw = entry.Cursor.Current;
            if (raw == null) yield return null;
            else entry.Results.Add(raw);
        }
    }
    public void Dispose()
    {
        foreach (var entry in active.Values) entry.Cursor?.Dispose();
        active.Clear();
        Footprints.Dispose();
    }
}
