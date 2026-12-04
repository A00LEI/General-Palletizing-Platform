using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal sealed partial class LayerPacker
{
    // Finite constructive family: four stable token orders, two axis directions,
    // three EMS fit rules. No recursion, permutation enumeration or state ceiling.
    internal static IEnumerable<LayerPacker?> StructuredSteps(int length, int width,
        IReadOnlyList<BoxToken> tokens, int gap, Func<bool> stop)
    {
        var orders = new[] {
            tokens.ToList(),
            tokens.OrderByDescending(t => Math.Max(t.Line.Length, t.Line.Width)).ThenBy(t => t.TokenIndex).ToList(),
            tokens.OrderByDescending(t => Math.Min(t.Line.Length, t.Line.Width)).ThenBy(t => t.TokenIndex).ToList(),
            tokens.OrderBy(t => (long)t.Line.Length * t.Line.Width).ThenBy(t => t.TokenIndex).ToList()
        };
        var seenOrders = new HashSet<string>(StringComparer.Ordinal);
        foreach (var order in orders)
        {
            if (!seenOrders.Add(string.Join(",", order.Select(t => t.TokenIndex)))) continue;
            for (var transpose = 0; transpose < 2; transpose++)
            for (var rule = 0; rule < 3; rule++)
            {
                if (stop()) yield break;
                var packer = new LayerPacker(transpose == 0 ? length : width, transpose == 0 ? width : length, gap);
                var valid = true;
                foreach (var token in order)
                {
                    if (stop()) yield break;
                    var input = transpose == 0 ? token : new BoxToken(new OrderLine {
                        Length = token.Line.Width, Width = token.Line.Length }, token.TokenIndex);
                    if (!packer.TryPlaceStructured(input, rule)) { valid = false; break; }
                    yield return null;
                }
                if (!valid) continue;
                packer.Center();
                if (transpose == 0) yield return packer;
                else
                {
                    var restored = new LayerPacker(length, width, gap);
                    var byIndex = tokens.ToDictionary(t => t.TokenIndex);
                    foreach (var p in packer.placed)
                        // Both the axes AND original dimensions were transposed, so
                        // Orientation remains relative to the original input dimensions.
                        restored.PlaceAt(byIndex[p.Token.TokenIndex],
                            new Rect2(p.Rect.Y, p.Rect.X, p.Rect.Height, p.Rect.Width), p.Orientation);
                    yield return restored;
                }
            }
        }
        // Linear-size orientation family, not 2^typeCount masks: align long sides
        // to one axis, optionally flip exactly one dimension group. This preserves
        // a repeated SKU's column platform without exploring arbitrary pose trees.
        var types = tokens.Select(t => (t.Line.Length, t.Line.Width)).Distinct().ToList();
        for (var longY = 0; longY < 2; longY++)
        for (var exception = -1; exception < types.Count; exception++)
        for (var rule = 0; rule < 3; rule++)
        for (var shelfPrefix = 0; shelfPrefix < 2; shelfPrefix++)
        {
            if (stop()) yield break;
            var packer = new LayerPacker(length, width, gap); var valid = true;
            var shelfTypes = new HashSet<(int, int)>(tokens.Select(t => (t.Line.Length, t.Line.Width)).Distinct().Take(2));
            var shelfX = 0; var shelfY = 0; var shelfHeight = 0; var shelfFinished = false;
            foreach (var token in tokens)
            {
                if (stop()) yield break;
                var type = types.IndexOf((token.Line.Length, token.Line.Width));
                var wantLongY = (longY == 1) ^ (type == exception);
                var pose = (token.Line.Length >= token.Line.Width) == wantLongY ? 1 : 0;
                // One explicit hybrid family: shelf the leading two dimension groups,
                // then fill their real residual EMS spaces. No arbitrary split search.
                if (!shelfTypes.Contains((token.Line.Length, token.Line.Width))) shelfFinished = true;
                if (shelfPrefix == 1 && !shelfFinished)
                {
                    var l = pose == 0 ? token.Line.Length : token.Line.Width;
                    var w = pose == 0 ? token.Line.Width : token.Line.Length;
                    if (shelfX > 0 && shelfX + l > length)
                    { shelfX = 0; shelfY += shelfHeight + gap; shelfHeight = 0; }
                    if (l > length || shelfY + w > width) { valid = false; break; }
                    packer.PlaceAt(token, new Rect2(shelfX, shelfY, l, w), pose);
                    shelfX += l + gap; shelfHeight = Math.Max(shelfHeight, w);
                }
                else if (!packer.TryPlaceStructured(token, rule, pose)) { valid = false; break; }
                yield return null;
            }
            if (valid) { packer.Center(); yield return packer; }
        }
    }

    private bool TryPlaceStructured(BoxToken token, int rule, int forcedOrientation = -1)
    {
        var found = false; Rect2 best = default; var pose = 0;
        (long A, long B, int Y, int X, int O) bestScore = default;
        foreach (var space in spaces)
        for (var orientation = 0; orientation < 2; orientation++)
        {
            if (forcedOrientation >= 0 && forcedOrientation != orientation) continue;
            var l = orientation == 0 ? token.Line.Length : token.Line.Width;
            var w = orientation == 0 ? token.Line.Width : token.Line.Length;
            if (l > space.Width || w > space.Height) continue;
            var rect = new Rect2(space.X, space.Y, l, w); var clearance = WithGap(rect);
            if (!space.Contains(clearance)) continue;
            var dx = space.Width - clearance.Width; var dy = space.Height - clearance.Height;
            long a = rule == 0 ? Math.Min(dx, dy) : rule == 1 ? Math.Max(dx, dy) : space.Y;
            long b = rule == 0 ? Math.Max(dx, dy) : rule == 1 ? Math.Min(dx, dy) : space.X;
            var score = (a, b, space.Y, space.X, orientation);
            if (!found || score.CompareTo(bestScore) < 0)
            { found = true; bestScore = score; best = rect; pose = orientation; }
        }
        if (found) PlaceAt(token, best, pose);
        return found;
    }
}
