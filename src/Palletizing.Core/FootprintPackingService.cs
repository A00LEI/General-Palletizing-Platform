using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

/// <summary>Pure ordered 2D geometry. No SKU, carton ID, Z, height or support certificate is retained.</summary>
internal sealed class FootprintPackingService : IDisposable
{
    internal readonly struct Placement
    {
        internal readonly int InputIndex, Orientation;
        internal readonly Rect2 Rect;
        internal Placement(int inputIndex, Rect2 rect, int orientation)
        { InputIndex = inputIndex; Rect = rect; Orientation = orientation; }
    }
    private sealed class Entry
    {
        internal IEnumerator<IReadOnlyList<Placement>?>? Cursor;
        internal readonly List<IReadOnlyList<Placement>> Results = new List<IReadOnlyList<Placement>>();
        internal bool Complete, Aborted;
    }
    private readonly Dictionary<string, Entry> active = new Dictionary<string, Entry>(StringComparer.Ordinal);
    private readonly CompletedCache<Entry> cache = new CompletedCache<Entry>(16L * 1024 * 1024);
    private readonly CompletedCache<object> audited = new CompletedCache<object>(4L * 1024 * 1024);
    private static readonly object AuditMarker = new object();
    private readonly Func<bool> stop;
    private readonly TopWorkMetrics? metrics;
    internal long AuditRequests, AuditRepeated, Created, Hits;
    internal int ActiveCount => active.Count;
    internal long CacheBytes => cache.Bytes;
    internal FootprintPackingService(Func<bool> stop, TopWorkMetrics? metrics = null) { this.stop = stop; this.metrics = metrics; }

    internal static string Key(int length, int width, int gap, IReadOnlyList<BoxToken> ordered) =>
        length + "," + width + "," + gap + "|" + string.Join(";", ordered.Select(t => t.Line.Length + "," + t.Line.Width));

    internal IEnumerable<IReadOnlyList<Placement>?> Steps(int length, int width, int gap, IReadOnlyList<BoxToken> ordered, bool exhaustive,
        bool finiteVariants = false)
    {
        if (stop()) yield break;
        // Read-only audit precedes lookup: no axis swaps, no extra sorting, and no semantic IDs.
        var footprintKey = Key(length, width, gap, ordered);
        AuditRequests++;
        if (audited.TryGet(footprintKey, out _)) AuditRepeated++;
        else audited.Put(footprintKey, AuditMarker, 32);
        var key = footprintKey + "|" + exhaustive + "|" + finiteVariants;
        if (!active.TryGetValue(key, out var entry) && !cache.TryGet(key, out entry!))
        {
            // Freeze only ordinal dimensions. Callers retain their own column/box metadata.
            var geometry = ordered.Select((t, i) => new BoxToken(new OrderLine {
                Length = t.Line.Length, Width = t.Line.Width }, i)).ToList();
            entry = new Entry { Cursor = Pack(length, width, gap, geometry, exhaustive, finiteVariants).GetEnumerator() };
            active.Add(key, entry); Created++;
        }
        else Hits++;
        var index = 0;
        while (true)
        {
            if (stop())
            {
                // Interrupted generation is NOT an empty completed packing. Pausing a
                // subscriber does not enter here; its shared cursor stays available.
                if (!entry.Complete && !entry.Aborted)
                { entry.Aborted = true; entry.Cursor?.Dispose(); active.Remove(key); }
                yield break;
            }
            if (entry.Aborted) yield break;
            if (index < entry.Results.Count) { yield return entry.Results[index++]; continue; }
            if (entry.Complete) yield break;
            var moved = entry.Cursor!.MoveNext();
            if (stop()) continue;
            if (!moved)
            {
                entry.Complete = true; entry.Cursor.Dispose(); entry.Cursor = null;
                active.Remove(key);
                cache.Put(key, entry, 128L + entry.Results.Sum(r => r.Count * 32L));
            }
            else if (entry.Cursor.Current == null) yield return null;
            else entry.Results.Add(entry.Cursor.Current);
        }
    }

    private IEnumerable<IReadOnlyList<Placement>?> Pack(int length, int width, int gap, IReadOnlyList<BoxToken> geometry,
        bool exhaustive, bool finiteVariants)
    {
        var seen = new HashSet<string>(StringComparer.Ordinal);
        bool New(IReadOnlyList<Placement> items) => seen.Add(string.Join(";", items.OrderBy(p => p.InputIndex)
            .Select(p => $"{p.InputIndex},{p.Rect.X},{p.Rect.Y},{p.Rect.Width},{p.Rect.Height},{p.Orientation}")));
        foreach (var step in PackOriginal(length, width, gap, geometry, exhaustive))
            if (step == null || New(step)) yield return step;
        if (!finiteVariants || stop() || !LayerPacker.HasNecessaryArea(length, width, geometry, gap)) yield break;
        foreach (var variant in LayerPacker.StructuredSteps(length, width, geometry, gap, stop))
        {
            if (stop()) yield break;
            if (variant == null) { yield return null; continue; }
            var items = variant.Placed.Select(p => new Placement(p.Token.TokenIndex, p.Rect, p.Orientation)).ToArray();
            if (New(items)) yield return items;
        }
    }

    private IEnumerable<IReadOnlyList<Placement>?> PackOriginal(int length, int width, int gap, IReadOnlyList<BoxToken> geometry, bool exhaustive)
    {
        if (!LayerPacker.HasNecessaryArea(length, width, geometry, gap)) yield break;
        LayerPacker? packer = null;
        foreach (var step in LayerPacker.ShelfSteps(length, width, geometry, stop, gap))
        { if (step == null) yield return null; else packer = step; }
        if (stop()) yield break;
        if (packer == null)
        {
            var greedy = new LayerPacker(length, width, gap);
            var success = true;
            foreach (var token in geometry)
            {
                if (stop()) yield break;
                if (!greedy.TryPlace(token)) { success = false; break; }
                yield return null;
            }
            if (success) packer = greedy;
            else if (exhaustive)
                foreach (var step in LayerPacker.FirstSteps(length, width, geometry, stop, gap, metrics))
                { if (step == null) yield return null; else packer = step; }
        }
        if (stop() || packer == null) yield break;
        packer.Center();
        yield return packer.Placed.Select(p => new Placement(p.Token.TokenIndex, p.Rect, p.Orientation)).ToArray();
    }
    public void Dispose()
    {
        foreach (var e in active.Values) { e.Aborted = true; e.Cursor?.Dispose(); }
        active.Clear();
    }
}
