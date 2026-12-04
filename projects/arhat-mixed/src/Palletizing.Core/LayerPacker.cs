using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal sealed class BoxToken
{
    public OrderLine Line { get; }
    public int TokenIndex { get; }

    public BoxToken(OrderLine line, int tokenIndex)
    {
        Line = line;
        TokenIndex = tokenIndex;
    }
}

internal sealed class PackedToken
{
    public BoxToken Token { get; set; } = null!;
    public Rect2 Rect { get; set; }
    public int Orientation { get; set; }
    public bool SupportColumn { get; set; }
}

internal readonly struct Rect2
{
    public int X { get; }
    public int Y { get; }
    public int Width { get; }
    public int Height { get; }
    public int Right => X + Width;
    public int Top => Y + Height;
    public long Area => (long)Width * Height;

    public Rect2(int x, int y, int width, int height)
    {
        X = x;
        Y = y;
        Width = width;
        Height = height;
    }

    public bool Contains(Rect2 other) => X <= other.X && Y <= other.Y && Right >= other.Right && Top >= other.Top;
    public bool Intersects(Rect2 other) => X < other.Right && Right > other.X && Y < other.Top && Top > other.Y;
}

/// <summary>顺序不变的二维 MaxRects/EMS 放置器。</summary>
internal sealed partial class LayerPacker
{
    private const int BestLayoutStateLimit = 100000;
    private readonly int palletLength;
    private readonly int palletWidth;
    private readonly int cartonGap;
    private readonly List<Rect2> spaces = new List<Rect2>();
    private readonly List<PackedToken> placed = new List<PackedToken>();

    public LayerPacker(int palletLength, int palletWidth, int cartonGap = 0)
    {
        this.palletLength = palletLength;
        this.palletWidth = palletWidth;
        this.cartonGap = cartonGap;
        spaces.Add(new Rect2(0, 0, palletLength, palletWidth));
    }

    public IReadOnlyList<PackedToken> Placed => placed;

    public static bool HasFixedPattern(int unitsPerTier) =>
        unitsPerTier == 6 || unitsPerTier == 8 || unitsPerTier == 9 || unitsPerTier == 10 ||
        unitsPerTier == 12 || unitsPerTier == 16 || unitsPerTier == 20;

    public static LayerPacker? TryPackBest(int palletLength, int palletWidth, IReadOnlyList<BoxToken> tokens,
        Func<bool>? shouldStop = null, int cartonGap = 0)
    {
        if (tokens.Count == 0) return null;
        var states = 0;
        var theoreticalArea = tokens.Sum(t => (long)t.Line.Length * t.Line.Width);
        var seen = new HashSet<string>(StringComparer.Ordinal);
        LayerPacker? best = null;
        long bestArea = long.MaxValue;
        var bestSpan = int.MaxValue;
        var bestKey = string.Empty;

        void Search(LayerPacker current, int index)
        {
            if (shouldStop?.Invoke() == true || states++ >= BestLayoutStateLimit) return;
            if (index == tokens.Count)
            {
                var minX = current.placed.Min(p => p.Rect.X);
                var minY = current.placed.Min(p => p.Rect.Y);
                var width = current.placed.Max(p => p.Rect.Right) - minX;
                var height = current.placed.Max(p => p.Rect.Top) - minY;
                var area = (long)width * height;
                var key = current.LayoutKey();
                if (area < bestArea || area == bestArea && (width + height < bestSpan ||
                    width + height == bestSpan && string.CompareOrdinal(key, bestKey) < 0))
                {
                    best = current.Clone();
                    bestArea = area;
                    bestSpan = width + height;
                    bestKey = key;
                }
                return;
            }

            foreach (var candidate in current.Candidates(tokens[index]))
            {
                if (shouldStop?.Invoke() == true) return;
                var next = current.Clone();
                next.PlaceAt(tokens[index], candidate.Rect, candidate.Orientation);
                var stateKey = (index + 1) + "|" + next.LayoutKey();
                if (seen.Add(stateKey)) Search(next, index + 1);
                if (bestArea == theoreticalArea) return;
            }
        }

        Search(new LayerPacker(palletLength, palletWidth, cartonGap), 0);
        if (best == null && shouldStop?.Invoke() != true)
        {
            var greedy = new LayerPacker(palletLength, palletWidth, cartonGap);
            if (tokens.All(greedy.TryPlace)) best = greedy;
        }
        best?.Center();
        return best;
    }

    public static LayerPacker? TryPackFirst(int palletLength, int palletWidth, IReadOnlyList<BoxToken> tokens,
        Func<bool>? shouldStop = null, int cartonGap = 0)
    {
        if (tokens.Count == 0 || !HasNecessaryArea(palletLength, palletWidth, tokens, cartonGap)) return null;
        var seen = new HashSet<string>(StringComparer.Ordinal);
        LayerPacker? result = null;

        bool Search(LayerPacker current, int index)
        {
            if (shouldStop?.Invoke() == true) return false;
            if (index == tokens.Count) { result = current; return true; }
            foreach (var candidate in current.Candidates(tokens[index]))
            {
                var next = current.Clone();
                next.PlaceAt(tokens[index], candidate.Rect, candidate.Orientation);
                if (!seen.Add((index + 1) + "|" + next.LayoutKey())) continue;
                if (Search(next, index + 1)) return true;
            }
            return false;
        }

        Search(new LayerPacker(palletLength, palletWidth, cartonGap), 0);
        result?.Center();
        return result;
    }

    public static LayerPacker? TryPackShelves(int palletLength, int palletWidth, IReadOnlyList<BoxToken> tokens,
        Func<bool>? shouldStop = null, int cartonGap = 0)
    {
        if (tokens.Count == 0) return null;
        var types = tokens.Select(token => (token.Line.Length, token.Line.Width)).Distinct().ToList();
        if (types.Count > 20) return null;
        var typeIndexes = types.Select((type, index) => new { type, index })
            .ToDictionary(item => item.type, item => item.index);
        var combinations = 1 << types.Count;
        for (var mask = 0; mask < combinations; mask++)
        {
            if (shouldStop?.Invoke() == true) return null;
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
            return packer;
        }
        return null;
    }

    public bool TryPlace(BoxToken token)
    {
        Rect2 best = default;
        var bestOrientation = 0;
        long bestWaste = long.MaxValue;
        var found = false;

        foreach (var space in spaces.OrderBy(s => s.Y).ThenBy(s => s.X).ThenBy(s => s.Area))
        {
            for (var orientation = 0; orientation <= 1; orientation++)
            {
                var width = orientation == 0 ? token.Line.Length : token.Line.Width;
                var height = orientation == 0 ? token.Line.Width : token.Line.Length;
                if (width > space.Width || height > space.Height) continue;
                var rect = new Rect2(space.X, space.Y, width, height);
                var clearance = WithGap(rect);
                if (!space.Contains(clearance)) continue;

                var waste = space.Area - clearance.Area;
                if (!found || waste < bestWaste ||
                    (waste == bestWaste && (space.Y < best.Y || space.Y == best.Y && space.X < best.X)))
                {
                    best = rect;
                    bestOrientation = orientation;
                    bestWaste = waste;
                    found = true;
                }
            }
        }

        if (!found) return false;
        Occupy(WithGap(best));
        placed.Add(new PackedToken { Token = token, Rect = best, Orientation = bestOrientation });
        return true;
    }

    private IEnumerable<(Rect2 Rect, int Orientation)> Candidates(BoxToken token)
    {
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var space in spaces.OrderBy(s => s.Y).ThenBy(s => s.X).ThenBy(s => s.Area))
        for (var orientation = 0; orientation <= 1; orientation++)
        {
            var width = orientation == 0 ? token.Line.Length : token.Line.Width;
            var height = orientation == 0 ? token.Line.Width : token.Line.Length;
            if (width > space.Width || height > space.Height) continue;
            var rect = new Rect2(space.X, space.Y, width, height);
            if (!space.Contains(WithGap(rect))) continue;
            var key = $"{rect.X},{rect.Y},{rect.Width},{rect.Height}";
            if (seen.Add(key)) yield return (rect, orientation);
        }
    }

    private void PlaceAt(BoxToken token, Rect2 rect, int orientation)
    {
        Occupy(WithGap(rect));
        placed.Add(new PackedToken { Token = token, Rect = rect, Orientation = orientation });
    }

    private LayerPacker Clone()
    {
        var copy = new LayerPacker(palletLength, palletWidth, cartonGap);
        copy.spaces.Clear();
        copy.spaces.AddRange(spaces);
        copy.placed.AddRange(placed.Select(p => new PackedToken
        {
            Token = p.Token,
            Rect = p.Rect,
            Orientation = p.Orientation,
            SupportColumn = p.SupportColumn
        }));
        return copy;
    }

    private string LayoutKey() => string.Join(";", placed.Select(p =>
            $"{p.Rect.X},{p.Rect.Y},{p.Rect.Width},{p.Rect.Height}")
        .OrderBy(value => value, StringComparer.Ordinal));

    public bool TryPlaceFixed(IReadOnlyList<BoxToken> tokens, int layerIndex)
    {
        if (placed.Count != 0 || tokens.Count == 0 || tokens.Count != tokens[0].Line.UnitsPerTier) return false;
        var line = tokens[0].Line;
        if (tokens.Any(t => t.Line.Length != line.Length || t.Line.Width != line.Width ||
                            t.Line.Height != line.Height || t.Line.UnitsPerTier != line.UnitsPerTier)) return false;
        var pattern = BuildFixedPattern(line, layerIndex);
        if (pattern == null || pattern.Count != tokens.Count ||
            pattern.Any(p => p.Rect.X < 0 || p.Rect.Y < 0 || p.Rect.Right > palletLength || p.Rect.Top > palletWidth)) return false;
        for (var i = 0; i < pattern.Count; i++)
            for (var j = i + 1; j < pattern.Count; j++)
                if (pattern[i].Rect.Intersects(pattern[j].Rect)) return false;
        pattern = OrderForPositiveApproach(pattern);
        for (var i = 0; i < pattern.Count; i++)
        {
            Occupy(pattern[i].Rect);
            placed.Add(new PackedToken { Token = tokens[i], Rect = pattern[i].Rect, Orientation = pattern[i].Orientation });
        }
        return true;
    }

    public bool TryPlacePillars(IReadOnlyList<BoxToken> pillarTokens)
    {
        if (pillarTokens.Count != 4) return false;
        var line = pillarTokens[0].Line;

        var orientationMasks = new[] { 0, 15, 10, 5 }
            .Concat(Enumerable.Range(1, 14).Where(mask => mask != 5 && mask != 10));
        foreach (var mask in orientationMasks)
        {
            var corners = new Rect2[4];
            var orientations = new int[4];
            var fits = true;
            for (var i = 0; i < 4; i++)
            {
                var orientation = mask >> i & 1;
                var width = orientation == 0 ? line.Length : line.Width;
                var height = orientation == 0 ? line.Width : line.Length;
                if (width > palletLength || height > palletWidth) { fits = false; break; }
                var right = i == 1 || i == 2;
                var top = i == 2 || i == 3;
                corners[i] = new Rect2(right ? palletLength - width : 0,
                    top ? palletWidth - height : 0, width, height);
                orientations[i] = orientation;
            }
            if (!fits || Enumerable.Range(0, 4).Any(i => Enumerable.Range(i + 1, 3 - i)
                    .Any(j => !HasClearance(corners[i], corners[j])))) continue;

            for (var i = 0; i < 4; i++)
            {
                Occupy(WithGap(corners[i]));
                placed.Add(new PackedToken
                {
                    Token = pillarTokens[i],
                    Rect = corners[i],
                    Orientation = orientations[i],
                    SupportColumn = true
                });
            }
            return true;
        }
        return false;
    }

    private bool HasClearance(Rect2 first, Rect2 second) =>
        first.Right + cartonGap <= second.X || second.Right + cartonGap <= first.X ||
        first.Top + cartonGap <= second.Y || second.Top + cartonGap <= first.Y;

    public void Center()
    {
        if (placed.Count == 0 || placed.Any(p => p.SupportColumn)) return;
        var minX = placed.Min(p => p.Rect.X);
        var maxX = placed.Max(p => p.Rect.Right);
        var minY = placed.Min(p => p.Rect.Y);
        var maxY = placed.Max(p => p.Rect.Top);
        var dx = (palletLength - (maxX - minX)) / 2 - minX;
        var dy = (palletWidth - (maxY - minY)) / 2 - minY;
        foreach (var p in placed)
            p.Rect = new Rect2(p.Rect.X + dx, p.Rect.Y + dy, p.Rect.Width, p.Rect.Height);
    }

    private void Occupy(Rect2 used)
    {
        var next = new List<Rect2>();
        foreach (var space in spaces)
        {
            if (!space.Intersects(used))
            {
                next.Add(space);
                continue;
            }

            if (used.X > space.X)
                next.Add(new Rect2(space.X, space.Y, used.X - space.X, space.Height));
            if (used.Right < space.Right)
                next.Add(new Rect2(used.Right, space.Y, space.Right - used.Right, space.Height));
            if (used.Y > space.Y)
                next.Add(new Rect2(space.X, space.Y, space.Width, used.Y - space.Y));
            if (used.Top < space.Top)
                next.Add(new Rect2(space.X, used.Top, space.Width, space.Top - used.Top));
        }

        spaces.Clear();
        foreach (var candidate in next.Where(s => s.Width > 0 && s.Height > 0))
        {
            if (next.Any(other => !other.Equals(candidate) && other.Contains(candidate))) continue;
            if (!spaces.Contains(candidate)) spaces.Add(candidate);
        }
    }

    private Rect2 WithGap(Rect2 rect)
    {
        if (cartonGap == 0) return rect;
        return new Rect2(rect.X, rect.Y,
            Math.Min(palletLength, rect.Right + cartonGap) - rect.X,
            Math.Min(palletWidth, rect.Top + cartonGap) - rect.Y);
    }

    private List<PatternBox>? BuildFixedPattern(OrderLine line, int layerIndex)
    {
        var n = line.UnitsPerTier;
        var l = line.Length;
        var w = line.Width;
        if (n == 6) return BuildAlternatingGrid(line, layerIndex, 2, 3);

        if (n == 8 || n == 12 || n == 16)
        {
            var m = n / 4;
            var grid = n == 16;
            var frame = grid ? 2 * (l + w) : l + m * w;
            if (frame > palletLength || frame > palletWidth)
                return n == 12 ? BuildAlternatingGrid(line, layerIndex, 3, 4) : null;
            var ox = (palletLength - frame) / 2;
            var oy = (palletWidth - frame) / 2;
            var boxes = new List<PatternBox>();
            for (var corner = 0; corner < 4; corner++)
            {
                var vertical = grid ? ((corner % 2 == 1) != (layerIndex % 2 == 1))
                                    : ((corner % 2 == 0) != (layerIndex % 2 == 1));
                var cols = vertical ? (grid ? 2 : m) : (grid ? 2 : 1);
                var rows = vertical ? (grid ? 2 : 1) : (grid ? 2 : m);
                var sx = vertical ? w : l;
                var sy = vertical ? l : w;
                var blockWidth = cols * sx;
                var blockHeight = rows * sy;
                var anchorX = ox + (corner == 1 || corner == 2 ? frame - blockWidth : 0);
                var anchorY = oy + (corner == 0 || corner == 1 ? frame - blockHeight : 0);
                for (var i = 0; i < m; i++)
                    boxes.Add(new PatternBox(new Rect2(anchorX + i % cols * sx, anchorY + i / cols * sy, sx, sy), vertical ? 1 : 0));
            }
            return boxes;
        }

        if (n == 9)
        {
            var frameX = 2 * l + w;
            var frameY = l + 2 * w;
            if (frameX > palletLength || frameY > palletWidth) return null;
            var data = new[]
            {
                new[] { 0, 0, l, w, 0 }, new[] { l, 0, l, w, 0 }, new[] { 0, w, l, w, 0 },
                new[] { 0, 2 * w, w, l, 1 }, new[] { l, w, w, l, 1 }, new[] { 2 * l, 0, w, l, 1 },
                new[] { w, l + w, l, w, 0 }, new[] { l + w, l, l, w, 0 }, new[] { l + w, l + w, l, w, 0 }
            };
            var ox = (palletLength - frameX) / 2;
            var oy = (palletWidth - frameY) / 2;
            return data.Select(p =>
            {
                var x = layerIndex % 2 == 1 ? frameX - p[0] - p[2] : p[0];
                return new PatternBox(new Rect2(ox + x, oy + p[1], p[2], p[3]), p[4]);
            }).ToList();
        }

        if (n == 10)
        {
            var frameX = Math.Max(4 * w, 2 * l);
            var frameY = 2 * l + w;
            if (frameX <= palletLength && frameY <= palletWidth)
            {
                var data = new List<PatternBox>();
                var oxA = (frameX - 4 * w) / 2;
                var oxB = (frameX - 2 * l) / 2;
                for (var row = 0; row < 2; row++)
                    for (var col = 0; col < 4; col++)
                        data.Add(new PatternBox(new Rect2(oxA + col * w, row * l, w, l), 1));
                for (var col = 0; col < 2; col++) data.Add(new PatternBox(new Rect2(oxB + col * l, 2 * l, l, w), 0));
                var ox = (palletLength - frameX) / 2;
                var oy = (palletWidth - frameY) / 2;
                return data.Select(p =>
                {
                    var r = p.Rect;
                    if (layerIndex % 2 == 1) r = new Rect2(frameX - r.X - r.Width, frameY - r.Y - r.Height, r.Width, r.Height);
                    return new PatternBox(new Rect2(ox + r.X, oy + r.Y, r.Width, r.Height), p.Orientation);
                }).ToList();
            }
            return BuildAlternatingGrid(line, layerIndex, 2, 5);
        }

        if (n == 20)
        {
            var grids = new[] { new[] { 4, 5 }, new[] { 5, 4 } };
            var grid = grids.Where(g => g[0] * l <= palletLength && g[1] * w <= palletWidth &&
                                        g[1] * w <= palletLength && g[0] * l <= palletWidth)
                .OrderBy(g => palletLength - g[0] * l + palletWidth - g[1] * w +
                              palletLength - g[1] * w + palletWidth - g[0] * l).FirstOrDefault();
            if (grid == null) return null;
            var boxes = new List<PatternBox>();
            for (var row = 0; row < grid[1]; row++)
                for (var col = 0; col < grid[0]; col++)
                    boxes.Add(new PatternBox(new Rect2(col * l, row * w, l, w), 0));
            var frameX = grid[0] * l;
            var frameY = grid[1] * w;
            if (layerIndex % 2 == 1)
            {
                boxes = boxes.Select(p => new PatternBox(
                    new Rect2(frameY - p.Rect.Y - p.Rect.Height, p.Rect.X, p.Rect.Height, p.Rect.Width), 1)).ToList();
                var swap = frameX; frameX = frameY; frameY = swap;
            }
            var ox = (palletLength - frameX) / 2;
            var oy = (palletWidth - frameY) / 2;
            return boxes.Select(p => new PatternBox(
                new Rect2(ox + p.Rect.X, oy + p.Rect.Y, p.Rect.Width, p.Rect.Height), p.Orientation)).ToList();
        }
        return null;
    }

    private List<PatternBox>? BuildAlternatingGrid(OrderLine line, int layerIndex, int columns, int rows)
    {
        foreach (var rotated in layerIndex % 2 == 1 ? new[] { true, false } : new[] { false, true })
        {
            var boxWidth = rotated ? line.Width : line.Length;
            var boxHeight = rotated ? line.Length : line.Width;
            var gridColumns = rotated ? rows : columns;
            var gridRows = rotated ? columns : rows;
            var frameX = gridColumns * boxWidth;
            var frameY = gridRows * boxHeight;
            if (frameX > palletLength || frameY > palletWidth) continue;
            var ox = (palletLength - frameX) / 2;
            var oy = (palletWidth - frameY) / 2;
            var boxes = new List<PatternBox>(columns * rows);
            for (var row = 0; row < gridRows; row++)
            for (var col = 0; col < gridColumns; col++)
                boxes.Add(new PatternBox(
                    new Rect2(ox + col * boxWidth, oy + row * boxHeight, boxWidth, boxHeight),
                    rotated ? 1 : 0));
            return boxes;
        }
        return null;
    }

    /// <summary>从+X/+Y斜向进场时，被正方向相邻箱遮挡的位置必须先放。</summary>
    private static List<PatternBox> OrderForPositiveApproach(IReadOnlyList<PatternBox> boxes)
    {
        // ponytail: 固定层最多20箱，O(n²)足够；模板显著扩大时再换空间索引。
        var edges = Enumerable.Range(0, boxes.Count).Select(_ => new List<int>()).ToArray();
        var incoming = new int[boxes.Count];
        for (var target = 0; target < boxes.Count; target++)
        for (var blocker = 0; blocker < boxes.Count; blocker++)
        {
            if (target == blocker) continue;
            var a = boxes[target].Rect;
            var b = boxes[blocker].Rect;
            var blocks = b.X >= a.Right && Math.Min(a.Top, b.Top) > Math.Max(a.Y, b.Y) ||
                         b.Y >= a.Top && Math.Min(a.Right, b.Right) > Math.Max(a.X, b.X);
            if (!blocks) continue;
            edges[target].Add(blocker);
            incoming[blocker]++;
        }

        var result = new List<PatternBox>(boxes.Count);
        var used = new bool[boxes.Count];
        while (result.Count < boxes.Count)
        {
            var next = Enumerable.Range(0, boxes.Count).Where(i => !used[i] && incoming[i] == 0)
                .OrderBy(i => DistanceFromOrigin(boxes[i].Rect)).ThenBy(i => boxes[i].Rect.Y)
                .ThenBy(i => boxes[i].Rect.X).DefaultIfEmpty(-1).First();
            if (next < 0) return boxes.OrderBy(box => DistanceFromOrigin(box.Rect))
                .ThenBy(box => box.Rect.Y).ThenBy(box => box.Rect.X).ToList();
            used[next] = true;
            result.Add(boxes[next]);
            foreach (var blocked in edges[next]) incoming[blocked]--;
        }
        return result;
    }

    private static long DistanceFromOrigin(Rect2 rect)
    {
        var centerX2 = 2L * rect.X + rect.Width;
        var centerY2 = 2L * rect.Y + rect.Height;
        return centerX2 * centerX2 + centerY2 * centerY2;
    }

    private sealed class PatternBox
    {
        public Rect2 Rect { get; }
        public int Orientation { get; }
        public PatternBox(Rect2 rect, int orientation) { Rect = rect; Orientation = orientation; }
    }
}
