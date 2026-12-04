using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal sealed partial class LayerPacker
{
    // A necessary condition, never a feasibility certificate. Extending every rectangle to
    // +X/+Y by gap preserves non-overlap and fits inside (palletLength+gap)x(palletWidth+gap).
    // This counts real footprints once; summing overlapping EMS spaces would be unsound.
    internal static bool HasNecessaryArea(int palletLength, int palletWidth, IReadOnlyList<BoxToken> tokens, int gap)
    {
        if (palletLength <= 0 || palletWidth <= 0 || gap < 0) return false;
        decimal available = ((decimal)palletLength + gap) * ((decimal)palletWidth + gap);
        decimal used = 0;
        foreach (var token in tokens)
        {
            var l = token.Line.Length; var w = token.Line.Width;
            if (l <= 0 || w <= 0 || !(l <= palletLength && w <= palletWidth || w <= palletLength && l <= palletWidth)) return false;
            used += ((decimal)l + gap) * ((decimal)w + gap);
            if (used > available) return false;
        }
        return true;
    }
    internal static IEnumerable<LayerPacker?> ShelfSteps(int palletLength, int palletWidth, IReadOnlyList<BoxToken> tokens,
        Func<bool>? shouldStop = null, int cartonGap = 0)
    {
        if (tokens.Count == 0) yield break;
        var types = tokens.Select(token => (token.Line.Length, token.Line.Width)).Distinct().ToList();
        if (types.Count > 20) yield break;
        var typeIndexes = types.Select((type, index) => new { type, index })
            .ToDictionary(item => item.type, item => item.index);
        var combinations = 1 << types.Count;
        for (var mask = 0; mask < combinations; mask++)
        {
            if (shouldStop?.Invoke() == true) yield break;
            yield return null;
            var packer = new LayerPacker(palletLength, palletWidth, cartonGap);
            var x = 0;
            var y = 0;
            var rowHeight = 0;
            var valid = true;
            foreach (var token in tokens)
            {
                var typeIndex = typeIndexes[(token.Line.Length, token.Line.Width)];
                var orientation = token.Line.Length == token.Line.Width ? 0 : mask >> typeIndex & 1;
                var width = orientation == 0 ? token.Line.Length : token.Line.Width;
                var height = orientation == 0 ? token.Line.Width : token.Line.Length;
                if (x > 0 && x + width > palletLength)
                {
                    x = 0;
                    y += rowHeight + cartonGap;
                    rowHeight = 0;
                }
                if (width > palletLength || y + height > palletWidth) { valid = false; break; }
                packer.PlaceAt(token, new Rect2(x, y, width, height), orientation);
                x += width + cartonGap;
                rowHeight = Math.Max(rowHeight, height);
            }
            if (!valid) continue;
            packer.Center();
            yield return packer;
            yield break;
        }
        yield break;
    }


    internal static IEnumerable<LayerPacker?> FirstSteps(int palletLength, int palletWidth, IReadOnlyList<BoxToken> tokens,
        Func<bool> stop, int cartonGap, TopWorkMetrics? metrics = null, bool probeBeforeClone = true,
        bool compactVisited = true, bool scaledAreaBound = true)
    {
        if (!HasNecessaryArea(palletLength, palletWidth, tokens, cartonGap)) yield break;
        if (scaledAreaBound)
        {
            var started = System.Diagnostics.Stopwatch.GetTimestamp();
            var mayFit = ColumnAreaBound.MayFit(palletLength, palletWidth, tokens, cartonGap, stop, metrics);
            if (metrics != null) metrics.ColumnAreaTicks += System.Diagnostics.Stopwatch.GetTimestamp() - started;
            if (!mayFit || stop()) yield break;
        }
        // Preserve the exact old ordinal key identity and lifetime. Encoding numeric keys
        // must not evict visited layouts or alter candidate/iterator order.
        var seen = compactVisited ? null : new HashSet<string>(StringComparer.Ordinal);
        var compactKeys = compactVisited ? new ExactNumericKeySet() : null;
        long retainedKeyBytes = 0;
        bool found = false;
        IEnumerable<LayerPacker?> Search(LayerPacker current, int index)
        {
            if (stop()) yield break;
            yield return null;
            if (index == tokens.Count) { found = true; current.Center(); yield return current; yield break; }
            // LayoutKey depends only on the sorted placed footprints, not the updated EMS spaces.
            // Cache their existing string representation once per parent, preserving exact ordinal ordering.
            var parts = probeBeforeClone ? current.placed.Select(p => $"{p.Rect.X},{p.Rect.Y},{p.Rect.Width},{p.Rect.Height}")
                .OrderBy(value => value, StringComparer.Ordinal).ToArray() : Array.Empty<string>();
            foreach (var candidate in current.Candidates(tokens[index]))
            {
                LayerPacker? next = null;
                string layoutKey;
                if (probeBeforeClone)
                {
                    var r = candidate.Rect;
                    var added = $"{r.X},{r.Y},{r.Width},{r.Height}";
                    var insertion = Array.BinarySearch(parts, added, StringComparer.Ordinal);
                    if (insertion < 0) insertion = ~insertion;
                    var merged = new string[parts.Length + 1];
                    Array.Copy(parts, 0, merged, 0, insertion); merged[insertion] = added;
                    Array.Copy(parts, insertion, merged, insertion + 1, parts.Length - insertion);
                    layoutKey = string.Join(";", merged);
                }
                else
                {
                    next = current.Clone(); next.PlaceAt(tokens[index], candidate.Rect, candidate.Orientation);
                    if (metrics != null) metrics.ColumnClonesCreated++;
                    layoutKey = next.LayoutKey();
                }
                var key = (index + 1) + "|" + layoutKey;
                if (metrics != null) metrics.ColumnVisits++;
                var beforeBytes = compactKeys?.EstimatedBytes ?? 0;
                if (!(compactKeys?.Add(key) ?? seen!.Add(key)))
                {
                    if (metrics != null) { metrics.ColumnDuplicates++; if (probeBeforeClone) metrics.ColumnClonesAvoided++; }
                    continue;
                }
                var keyBytes = compactKeys != null ? compactKeys.EstimatedBytes - beforeBytes : 64L + key.Length * 2L;
                retainedKeyBytes += keyBytes;
                metrics?.Added(true, keyBytes);
                if (next == null)
                {
                    next = current.Clone(); next.PlaceAt(tokens[index], candidate.Rect, candidate.Orientation);
                    if (metrics != null) metrics.ColumnClonesCreated++;
                }
                foreach (var step in Search(next, index + 1)) yield return step;
                if (found || stop()) yield break;
            }
        }
        try
        {
            if (tokens.Count > 0)
                foreach (var step in Search(new LayerPacker(palletLength, palletWidth, cartonGap), 0)) yield return step;
        }
        finally { if (metrics != null) metrics.ColumnLiveKeyBytes -= retainedKeyBytes; }
    }
}
