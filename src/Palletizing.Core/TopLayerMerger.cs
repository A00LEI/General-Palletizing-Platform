using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal enum TopMergeStatus
{
    NotApplicable,
    Merged,
    NotFeasible,
    TimeLimitReached
}

/// <summary>仅重排总垛顶部、被最后一张中间托盘隔开的两个纸箱层。</summary>
internal static partial class TopLayerMerger
{
    public static TopMergeStatus TryMerge(ArhatStackPlan stack, PalletSpecification pallet, int cartonGap,
        double minSupportRatio, IReadOnlyDictionary<string, int> skuRanks, Func<bool> shouldStop,
        PlannerOptions? qualityOptions = null, Func<List<BoxPlacement>, bool>? acceptLayout = null, bool refine = true,
        bool exhaustive = true)
    {
        if (stack.Layers.Count < 3) return TopMergeStatus.NotApplicable;
        var upper = stack.Layers[stack.Layers.Count - 1];
        var plate = stack.Layers[stack.Layers.Count - 2];
        var lower = stack.Layers[stack.Layers.Count - 3];
        if (lower.Kind != LayerKind.Cartons || plate.Kind != LayerKind.IntermediatePallet ||
            upper.Kind != LayerKind.Cartons) return TopMergeStatus.NotApplicable;
        if (!FixedPatternPolicy.CanMergeTop(stack)) return TopMergeStatus.NotApplicable;
        if (shouldStop()) return TopMergeStatus.TimeLimitReached;

        var lowerBoxes = lower.Boxes.Select(CloneBox).ToList();
        var upperBoxes = upper.Boxes.Select(CloneBox).ToList();
        foreach (var box in lowerBoxes)
        {
            box.StackLevel = 1;
            box.SupportColumn = false;
            box.SupportedByPlacementIds.Clear();
        }

        bool GeometryValid(List<BoxPlacement> layout)
        {
            foreach (var b in layout) { b.LayerIndex = lower.LayerIndex; b.PalletId = stack.StackId; }
            var trial = new ArhatStackPlan { StackId = stack.StackId, Layers = new List<LayerPlan> {
                new LayerPlan { BaseZ = lower.BaseZ, Kind = LayerKind.Cartons, Boxes = layout } } };
            return !shouldStop() && ApproachPlanner.ValidateGeometry(new[] { trial },
                skuRanks.OrderBy(p => p.Value).Select(p => p.Key).ToList(),
                new PlannerOptions { Pallet = pallet, TopMergeMinSupportRatio = minSupportRatio }, shouldStop, out _);
        }
        bool Accept(List<BoxPlacement> layout) => GeometryValid(layout) && (acceptLayout == null || acceptLayout(layout));
        var seen = new HashSet<string>(StringComparer.Ordinal);
        var pathAccepted = new HashSet<string>(StringComparer.Ordinal);
        var feasible = new List<List<BoxPlacement>>();
        void Consider(List<BoxPlacement>? layout)
        {
            if (layout == null || shouldStop()) return;
            var key = LayoutScoring.Key(layout);
            if (!seen.Add(key) || !GeometryValid(layout) || acceptLayout != null && !acceptLayout(layout)) return;
            feasible.Add(layout);
            pathAccepted.Add(key);
        }
        Consider(TryCompactTwoLevels(lowerBoxes, upperBoxes, lower.BaseZ, pallet, minSupportRatio, skuRanks));
        if (!shouldStop() && (refine || feasible.Count == 0)) Consider(TryStackIdenticalColumns(
            lowerBoxes.Concat(upperBoxes).ToList(), lower.BaseZ, pallet, cartonGap, skuRanks, shouldStop, refine && exhaustive));
        if (refine && exhaustive && !shouldStop())
            Consider(TryArrangeGreedy(upperBoxes, lowerBoxes, lower.BaseZ, pallet, cartonGap, minSupportRatio, skuRanks, shouldStop));
        if (refine && qualityOptions?.TopQualityEnabled == true)
        {
            foreach (var level in ColumnLevelCandidates(lowerBoxes.Concat(upperBoxes).ToList(), lower.BaseZ, pallet, 1, shouldStop))
                Consider(TryStackIdenticalColumns(lowerBoxes.Concat(upperBoxes).ToList(), lower.BaseZ,
                    pallet, cartonGap, skuRanks, level, shouldStop, exhaustive));
            foreach (var layout in BlockLayouts(lowerBoxes.Concat(upperBoxes).ToList(), lower.BaseZ,
                pallet, cartonGap, minSupportRatio, skuRanks, shouldStop)) Consider(layout);
        }
        var minimum = feasible.Count == 0 ? int.MaxValue : feasible.Min(layout => layout.Max(b => b.Z));
        var placed = feasible.Where(layout => layout.Max(b => b.Z) <= minimum +
                (qualityOptions?.TopQualityEnabled == true ? qualityOptions.TopQualityHeightAllowance : 0))
            .OrderBy(layout => qualityOptions?.TopQualityEnabled == true ? LayoutScoring.Measure(layout) :
                new LayoutQuality { Height = layout.Max(b => b.Z), MaximumStackLevel = layout.Max(b => b.StackLevel) },
                Comparer<LayoutQuality>.Create((a,b) => LayoutScoring.Compare(a,b,qualityOptions?.QualityPolicy ?? QualityPolicy.Legacy))).ThenBy(LayoutScoring.Key, StringComparer.Ordinal)
            .FirstOrDefault(layout => pathAccepted.Contains(LayoutScoring.Key(layout)) || acceptLayout == null || acceptLayout(layout));
        if (refine && exhaustive && placed == null && !shouldStop())
            placed = TryArrange(upperBoxes, lowerBoxes, lower.BaseZ, pallet, cartonGap,
                minSupportRatio, skuRanks, shouldStop, Accept);
        if (refine && exhaustive && placed == null && !shouldStop())
            placed = TryArrange(lowerBoxes.Concat(upperBoxes).ToList(), new List<BoxPlacement>(), lower.BaseZ,
                pallet, cartonGap, minSupportRatio, skuRanks, shouldStop, Accept);
        if (placed == null) return shouldStop() ? TopMergeStatus.TimeLimitReached : TopMergeStatus.NotFeasible;
        if (refine && qualityOptions?.TopQualityEnabled == true && !shouldStop())
        {
            var compacted = LayoutScoring.CompactGroups(placed, pallet, GeometryValid, shouldStop, qualityOptions.QualityPolicy);
            if (!shouldStop() && LayoutScoring.Compare(LayoutScoring.Measure(compacted), LayoutScoring.Measure(placed), qualityOptions.QualityPolicy) < 0 &&
                (acceptLayout == null || acceptLayout(compacted)))
                placed = compacted;
        }

        var height = placed.Max(box => box.Z) - lower.BaseZ;
        if (lower.BaseZ + height > pallet.MaxStackHeight) return TopMergeStatus.NotFeasible;
        var merged = new LayerPlan
        {
            LayerIndex = lower.LayerIndex,
            Kind = LayerKind.Cartons,
            BaseZ = lower.BaseZ,
            Height = height,
            HasIntermediatePalletAbove = false,
            IsFixedPattern = false,
            FullLayerSupport = false,
            IsTopMerged = true,
            Boxes = placed
        };
        foreach (var box in merged.Boxes)
        {
            box.PalletId = stack.StackId;
            box.LayerIndex = merged.LayerIndex;
            box.Station = StationKind.Arhat;
            box.SupportColumn = false;
        }

        stack.Layers.RemoveRange(stack.Layers.Count - 3, 3);
        stack.Layers.Add(merged);
        stack.TotalHeight = merged.BaseZ + merged.Height;
        var volume = stack.Layers.SelectMany(layer => layer.Boxes)
            .Sum(box => (double)box.Length * box.Width * box.Height);
        stack.VolumeUtilization = stack.TotalHeight == 0 ? 0 :
            volume / ((double)pallet.Length * pallet.Width * stack.TotalHeight);
        return TopMergeStatus.Merged;
    }

    public static ArhatStackPlan CloneStack(ArhatStackPlan source) => new ArhatStackPlan
    {
        StackId = source.StackId,
        TotalHeight = source.TotalHeight,
        VolumeUtilization = source.VolumeUtilization,
        Layers = source.Layers.Select(CloneLayer).ToList()
    };

    private static List<BoxPlacement>? TryArrangeGreedy(IReadOnlyList<BoxPlacement> pending,
        IReadOnlyList<BoxPlacement> fixedBoxes, int baseZ, PalletSpecification pallet, int cartonGap,
        double minSupportRatio, IReadOnlyDictionary<string, int> skuRanks, Func<bool> shouldStop)
    {
        var placed = fixedBoxes.Select(CloneBox).ToList();
        foreach (var source in Ordered(pending, skuRanks))
        {
            if (shouldStop()) return null;
            var candidate = TopCandidateSearch.Best(source, placed, baseZ, pallet, cartonGap, minSupportRatio, skuRanks, shouldStop);
            if (candidate == null) return null;
            placed.Add(candidate);
        }
        return placed;
    }

    private static List<BoxPlacement>? TryStackIdenticalColumns(IReadOnlyList<BoxPlacement> source,
        int baseZ, PalletSpecification pallet, int cartonGap, IReadOnlyDictionary<string, int> skuRanks,
        Func<bool> shouldStop, bool exhaustivePacking = true)
    {
        var palletArea = (long)pallet.Length * pallet.Width;
        var minimumLevels = (int)((source.Sum(box => (long)box.Length * box.Width) + palletArea - 1) / palletArea);
        foreach (var levels in ColumnLevelCandidates(source, baseZ, pallet, Math.Max(1, minimumLevels), shouldStop))
        {
            var result = TryStackIdenticalColumns(source, baseZ, pallet, cartonGap, skuRanks, levels, shouldStop, exhaustivePacking);
            if (result != null || shouldStop()) return result;
        }
        return null;
    }

    // No business limit on StackLevel. Only inventory and remaining height bound homogeneous columns.
    // Equal column-count vectors produce exactly the same token list and per-column assignment.
    internal static IEnumerable<int> ColumnLevelCandidates(IReadOnlyList<BoxPlacement> source,
        int baseZ, PalletSpecification pallet, int minimum, Func<bool> stop)
    {
        var groups = source.GroupBy(b => (b.Sku, Length: OriginalLength(b), Width: OriginalWidth(b), b.Height))
            .Select(g => (Count: g.Count(), Fit: g.Key.Height > 0 ? (pallet.MaxStackHeight - baseZ) / g.Key.Height : 0)).ToArray();
        if (groups.Length == 0 || groups.Any(g => g.Fit <= 0)) yield break;
        var maximum = groups.Max(g => Math.Min(g.Count, g.Fit));
        var seen = new HashSet<string>(StringComparer.Ordinal);
        for (var level = Math.Max(1, minimum); level <= maximum && !stop(); level++)
        {
            var key = string.Join(",", groups.Select(g => (g.Count + Math.Min(level, g.Fit) - 1) / Math.Min(level, g.Fit)));
            if (seen.Add(key)) yield return level;
        }
    }

    private static List<BoxPlacement>? TryCompactTwoLevels(IReadOnlyList<BoxPlacement> lower,
        IReadOnlyList<BoxPlacement> upper, int baseZ, PalletSpecification pallet,
        double minSupportRatio, IReadOnlyDictionary<string, int> skuRanks)
    {
        if (lower.Count == 0 || upper.Count == 0 || lower.Any(box => !Equivalent(lower[0], box))) return null;
        var packedLower = PackUniformPlane(Ordered(lower, skuRanks), baseZ, pallet);
        if (packedLower == null) return null;
        var supportTop = packedLower[0].Z;
        var orderedUpper = upper.OrderByDescending(box => (long)box.Length * box.Width)
            .ThenBy(box => skuRanks.TryGetValue(box.Sku, out var rank) ? rank : int.MaxValue)
            .ThenBy(box => box.Sequence).ToList();
        var packedUpper = upper.All(box => Equivalent(upper[0], box))
            ? PackUniformPlane(orderedUpper, supportTop, pallet)
            : PackPlane(orderedUpper, supportTop, 2, pallet, 0);
        if (packedUpper == null || packedUpper.Any(box => box.Z > pallet.MaxStackHeight)) return null;
        foreach (var box in packedUpper) box.StackLevel = 2;

        foreach (var box in packedUpper)
        {
            var footprint = Footprint(box);
            var supports = packedLower.Where(support => Footprint(support).Intersects(footprint)).ToList();
            if (CoverageRatio(footprint, supports) + 1e-12 < minSupportRatio) return null;
            box.SupportedByPlacementIds = supports.Select(support => support.PlacementId)
                .OrderBy(id => id, StringComparer.Ordinal).ToList();
        }
        return packedLower.Concat(packedUpper).ToList();
    }

    private static List<BoxPlacement>? PackUniformPlane(IReadOnlyList<BoxPlacement> source, int bottomZ,
        PalletSpecification pallet)
    {
        var layouts = new List<(int Columns, int Rows, int Length, int Width, int Orientation)>();
        for (var orientation = 0; orientation < (source[0].Length == source[0].Width ? 1 : 2); orientation++)
        {
            var length = orientation == 0 ? OriginalLength(source[0]) : OriginalWidth(source[0]);
            var width = orientation == 0 ? OriginalWidth(source[0]) : OriginalLength(source[0]);
            for (var columns = 1; columns * length <= pallet.Length; columns++)
            {
                var rows = (source.Count + columns - 1) / columns;
                if (rows * width <= pallet.Width) layouts.Add((columns, rows, length, width, orientation));
            }
        }
        var layout = layouts.OrderBy(item => (long)item.Columns * item.Length * item.Rows * item.Width)
            .ThenBy(item => Math.Abs(item.Columns * item.Length - item.Rows * item.Width))
            .ThenByDescending(item => item.Columns * item.Length).FirstOrDefault();
        if (layout.Columns == 0) return null;

        var frameLength = layout.Columns * layout.Length;
        var frameWidth = layout.Rows * layout.Width;
        var offsetX = (pallet.Length - frameLength) / 2;
        var offsetY = (pallet.Width - frameWidth) / 2;
        return source.Select((sourceBox, index) =>
        {
            var box = CloneBox(sourceBox);
            box.X = offsetX + index % layout.Columns * layout.Length + layout.Length / 2;
            box.Y = offsetY + index / layout.Columns * layout.Width + layout.Width / 2;
            box.Z = bottomZ + box.Height;
            box.Length = layout.Length;
            box.Width = layout.Width;
            box.Orientation = layout.Orientation + 1;
            box.StackLevel = 1;
            box.SupportColumn = false;
            box.SupportedByPlacementIds.Clear();
            return box;
        }).ToList();
    }

    private static List<BoxPlacement>? PackPlane(IReadOnlyList<BoxPlacement> source, int bottomZ, int stackLevel,
        PalletSpecification pallet, int gap)
    {
        var tokens = source.Select((box, index) => new BoxToken(new OrderLine
        {
            Sku = box.Sku,
            Length = OriginalLength(box),
            Width = OriginalWidth(box),
            Height = box.Height
        }, index)).ToList();
        var packer = new LayerPacker(pallet.Length, pallet.Width, gap);
        if (!tokens.All(packer.TryPlace)) return null;
        packer.Center();
        return packer.Placed.Select(packed =>
        {
            var box = CloneBox(source[packed.Token.TokenIndex]);
            box.X = packed.Rect.X + packed.Rect.Width / 2;
            box.Y = packed.Rect.Y + packed.Rect.Height / 2;
            box.Z = bottomZ + box.Height;
            box.Length = packed.Rect.Width;
            box.Width = packed.Rect.Height;
            box.Orientation = packed.Orientation + 1;
            box.StackLevel = stackLevel;
            box.SupportColumn = false;
            box.SupportedByPlacementIds.Clear();
            return box;
        }).ToList();
    }

    private static List<BoxPlacement>? TryStackIdenticalColumns(IReadOnlyList<BoxPlacement> source,
        int baseZ, PalletSpecification pallet, int cartonGap, IReadOnlyDictionary<string, int> skuRanks,
        int levelLimit, Func<bool> shouldStop, bool exhaustivePacking = true)
    {
        var columns = new List<List<BoxPlacement>>();
        var tokens = new List<BoxToken>();
        foreach (var group in source.GroupBy(box =>
                     (box.Sku, Length: OriginalLength(box), Width: OriginalWidth(box), box.Height))
                 .OrderBy(group => skuRanks.TryGetValue(group.First().Sku, out var rank) ? rank : int.MaxValue))
        {
            var boxes = group.OrderBy(box => box.Sequence).ThenBy(box => box.PlacementId, StringComparer.Ordinal)
                .ToList();
            var maxLevels = Math.Min(levelLimit, (pallet.MaxStackHeight - baseZ) / boxes[0].Height);
            if (maxLevels == 0) return null;
            var columnCount = (boxes.Count + maxLevels - 1) / maxLevels;
            var groupColumns = Enumerable.Range(0, columnCount).Select(_ => new List<BoxPlacement>()).ToList();
            for (var index = 0; index < boxes.Count; index++) groupColumns[index % columnCount].Add(boxes[index]);
            var line = new OrderLine
            {
                Sku = boxes[0].Sku,
                Length = OriginalLength(boxes[0]),
                Width = OriginalWidth(boxes[0]),
                Height = boxes[0].Height
            };
            foreach (var column in groupColumns)
            {
                tokens.Add(new BoxToken(line, columns.Count));
                columns.Add(column);
            }
        }

        var packingOrder = tokens.OrderByDescending(token => (long)token.Line.Length * token.Line.Width)
            .ThenBy(token => skuRanks.TryGetValue(token.Line.Sku, out var rank) ? rank : int.MaxValue)
            .ThenBy(token => token.TokenIndex).ToList();
        var packer = LayerPacker.TryPackShelves(pallet.Length, pallet.Width, packingOrder, shouldStop, cartonGap);
        if (packer == null)
        {
            var greedy = new LayerPacker(pallet.Length, pallet.Width, cartonGap);
            packer = packingOrder.All(greedy.TryPlace)
                ? greedy
                : exhaustivePacking ? LayerPacker.TryPackFirst(pallet.Length, pallet.Width, packingOrder, shouldStop, cartonGap) : null;
        }
        if (packer == null) return null;
        packer.Center();
        var placed = new List<BoxPlacement>();
        foreach (var packed in packer.Placed)
        {
            BoxPlacement? support = null;
            var level = 0;
            foreach (var sourceBox in columns[packed.Token.TokenIndex])
            {
                var box = CloneBox(sourceBox);
                box.X = packed.Rect.X + packed.Rect.Width / 2;
                box.Y = packed.Rect.Y + packed.Rect.Height / 2;
                box.Z = baseZ + (++level * box.Height);
                box.Length = packed.Rect.Width;
                box.Width = packed.Rect.Height;
                box.Orientation = packed.Orientation + 1;
                box.StackLevel = level;
                box.SupportColumn = false;
                box.SupportedByPlacementIds = support == null
                    ? new List<string>()
                    : new List<string> { support.PlacementId };
                placed.Add(box);
                support = box;
            }
        }
        return placed;
    }

    private static List<BoxPlacement>? TryArrange(IReadOnlyList<BoxPlacement> pending,
        IReadOnlyList<BoxPlacement> fixedBoxes, int baseZ, PalletSpecification pallet, int cartonGap,
        double minSupportRatio, IReadOnlyDictionary<string, int> skuRanks, Func<bool> shouldStop,
        Func<List<BoxPlacement>, bool>? accept = null)
    {
        var placed = fixedBoxes.Select(CloneBox).ToList();
        var ordered = Ordered(pending, skuRanks);
        var fixedCount = placed.Count;
        var failed = new HashSet<string>(StringComparer.Ordinal);

        bool Search(int index)
        {
            if (shouldStop()) return false;
            if (index == ordered.Count) return accept == null || accept(placed);
            var state = StateKey(index, placed);
            if (!failed.Add(state)) return false;
            foreach (var candidate in Candidates(ordered[index], placed, baseZ, pallet, cartonGap,
                         minSupportRatio, skuRanks, shouldStop))
            {
                if (index > 0 && Equivalent(ordered[index - 1], ordered[index]) &&
                    ComparePlacement(candidate, placed[fixedCount + index - 1]) < 0) continue;
                placed.Add(candidate);
                if (Search(index + 1)) return true;
                placed.RemoveAt(placed.Count - 1);
            }
            return false;
        }

        return Search(0) ? placed : null;
    }

    private static IEnumerable<BoxPlacement> Candidates(BoxPlacement source, IReadOnlyList<BoxPlacement> placed,
        int baseZ, PalletSpecification pallet, int cartonGap, double minSupportRatio,
        IReadOnlyDictionary<string, int> skuRanks, Func<bool>? shouldStop = null)
        => TopCandidateSearch.All(source, placed, baseZ, pallet, cartonGap, minSupportRatio, skuRanks, shouldStop ?? (() => false));

    internal static IEnumerable<BoxPlacement> LegacyCandidates(BoxPlacement source, IReadOnlyList<BoxPlacement> placed,
        int baseZ, PalletSpecification pallet, int cartonGap, double minSupportRatio,
        IReadOnlyDictionary<string, int> skuRanks, Func<bool>? shouldStop = null)
    {
        var sourceRank = skuRanks.TryGetValue(source.Sku, out var rank) ? rank : int.MaxValue;
        var bottoms = new[] { baseZ }.Concat(placed.Where(box =>
                !skuRanks.TryGetValue(box.Sku, out var supportRank) || supportRank <= sourceRank)
            .Select(box => box.Z)).Distinct();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        var candidates = new List<(BoxPlacement Box, double Coverage, long Alignment)>();

        foreach (var bottomZ in bottoms)
        for (var rotation = 0; rotation < (source.Length == source.Width ? 1 : 2); rotation++)
        {
            var length = rotation == 0 ? source.Length : source.Width;
            var width = rotation == 0 ? source.Width : source.Length;
            if (length > pallet.Length || width > pallet.Width || bottomZ + source.Height > pallet.MaxStackHeight)
                continue;

            var placementGap = bottomZ == baseZ ? cartonGap : 0;
            var xs = CandidateAxes(placed, true, length, pallet.Length, placementGap);
            var ys = CandidateAxes(placed, false, width, pallet.Width, placementGap);
            foreach (var y in ys)
            foreach (var x in xs)
            {
                if (shouldStop?.Invoke() == true) return new List<BoxPlacement>();
                var footprint = new Rect2(x, y, length, width);
                if (IntersectsOrViolatesGap(footprint, bottomZ, source.Height, placed, placementGap)) continue;

                var supports = new List<BoxPlacement>();
                var level = 1;
                var coverage = 1.0;
                if (bottomZ != baseZ)
                {
                    supports = placed.Where(box => box.Z == bottomZ &&
                            (!skuRanks.TryGetValue(box.Sku, out var supportRank) || supportRank <= sourceRank) &&
                            Footprint(box).Intersects(footprint))
                        .ToList();
                    coverage = CoverageRatio(footprint, supports);
                    if (supports.Count == 0 || coverage + 1e-12 < minSupportRatio)
                        continue;
                    level = supports.Max(box => box.StackLevel) + 1;
                }

                var key = $"{x},{y},{bottomZ},{length},{width}";
                if (!seen.Add(key)) continue;
                var candidate = CloneBox(source);
                candidate.X = x + length / 2;
                candidate.Y = y + width / 2;
                candidate.Z = bottomZ + source.Height;
                candidate.Length = length;
                candidate.Width = width;
                candidate.Orientation = rotation == 0 ? source.Orientation : source.Orientation == 1 ? 2 : 1;
                candidate.StackLevel = level;
                candidate.SupportColumn = false;
                candidate.SupportedByPlacementIds = supports.Select(box => box.PlacementId)
                    .OrderBy(id => id, StringComparer.Ordinal).ToList();
                var alignment = supports.Count == 0 ? 0 : supports.Min(box =>
                    Math.Abs((long)candidate.X - box.X) + Math.Abs((long)candidate.Y - box.Y));
                candidates.Add((candidate, coverage, alignment));
            }
        }
        return candidates.OrderBy(item => item.Box.StackLevel).ThenBy(item => item.Box.Z)
            .ThenByDescending(item => item.Coverage).ThenBy(item => item.Alignment)
            .ThenBy(item => (long)item.Box.X * item.Box.X + (long)item.Box.Y * item.Box.Y)
            .ThenBy(item => item.Box.Y).ThenBy(item => item.Box.X).ThenBy(item => item.Box.Orientation)
            .Select(item => item.Box).ToList();
    }

    internal static List<int> CandidateAxes(IReadOnlyList<BoxPlacement> placed, bool xAxis, int size, int limit,
        int gap)
    {
        var values = new HashSet<int> { 0, limit - size };
        foreach (var box in placed)
        {
            var start = xAxis ? box.X - box.Length / 2 : box.Y - box.Width / 2;
            var boxSize = xAxis ? box.Length : box.Width;
            values.Add(start);
            values.Add(start + boxSize);
            values.Add(start + boxSize + gap);
            values.Add(start - size);
            values.Add(start - size - gap);
            values.Add(start + boxSize - size);
            values.Add(start + (boxSize - size) / 2);
        }
        foreach (var group in placed.GroupBy(b => b.Z))
        {
            var frame = LayoutScoring.Frame(group);
            var start = xAxis ? frame.X : frame.Y;
            var span = xAxis ? frame.Width : frame.Height;
            values.Add(start + (span - size) / 2);
            values.Add(start); values.Add(start + span - size);
        }
        return values.Where(value => value >= 0 && value + size <= limit).OrderBy(value => value).ToList();
    }

    internal static bool IntersectsOrViolatesGap(Rect2 footprint, int bottomZ, int height,
        IEnumerable<BoxPlacement> placed, int gap)
    {
        var topZ = bottomZ + height;
        foreach (var box in placed)
        {
            var boxBottom = box.Z - box.Height;
            if (bottomZ >= box.Z || topZ <= boxBottom) continue;
            var other = Footprint(box);
            if (footprint.Intersects(other)) return true;
            if (gap <= 0) continue;
            var separatedX = footprint.Right + gap <= other.X || other.Right + gap <= footprint.X;
            var separatedY = footprint.Top + gap <= other.Y || other.Top + gap <= footprint.Y;
            if (!separatedX && !separatedY) return true;
        }
        return false;
    }

    internal static double CoverageRatio(Rect2 target, IEnumerable<BoxPlacement> supports)
        => CoverageSweep.Ratio(target, supports);

    // Independent original implementation retained for exact regression tests, not production search.
    internal static double CoverageRatioReference(Rect2 target, IEnumerable<BoxPlacement> supports)
    {
        var clips = supports.Select(Footprint).Select(rect => new Rect2(
                Math.Max(target.X, rect.X), Math.Max(target.Y, rect.Y),
                Math.Max(0, Math.Min(target.Right, rect.Right) - Math.Max(target.X, rect.X)),
                Math.Max(0, Math.Min(target.Top, rect.Top) - Math.Max(target.Y, rect.Y))))
            .Where(rect => rect.Width > 0 && rect.Height > 0).ToList();
        var xs = clips.SelectMany(rect => new[] { rect.X, rect.Right }).Distinct().OrderBy(value => value).ToList();
        long area = 0;
        for (var i = 0; i + 1 < xs.Count; i++)
        {
            var x1 = xs[i];
            var x2 = xs[i + 1];
            var intervals = clips.Where(rect => rect.X < x2 && rect.Right > x1)
                .Select(rect => (Start: rect.Y, End: rect.Top)).OrderBy(value => value.Start).ToList();
            if (intervals.Count == 0) continue;
            var start = intervals[0].Start;
            var end = intervals[0].End;
            long coveredY = 0;
            foreach (var interval in intervals.Skip(1))
            {
                if (interval.Start > end)
                {
                    coveredY += end - start;
                    start = interval.Start;
                    end = interval.End;
                }
                else end = Math.Max(end, interval.End);
            }
            coveredY += end - start;
            area += (long)(x2 - x1) * coveredY;
        }
        return target.Area == 0 ? 0 : (double)area / target.Area;
    }

    internal static Rect2 Footprint(BoxPlacement box) =>
        new Rect2(box.X - box.Length / 2, box.Y - box.Width / 2, box.Length, box.Width);

    private static List<BoxPlacement> Ordered(IEnumerable<BoxPlacement> boxes,
        IReadOnlyDictionary<string, int> skuRanks) => boxes.Select(CloneBox)
        .OrderBy(box => skuRanks.TryGetValue(box.Sku, out var rank) ? rank : int.MaxValue)
        .ThenBy(box => box.Sequence).ThenBy(box => box.PlacementId, StringComparer.Ordinal).ToList();

    private static int OriginalLength(BoxPlacement box) => box.Orientation == 2 ? box.Width : box.Length;
    private static int OriginalWidth(BoxPlacement box) => box.Orientation == 2 ? box.Length : box.Width;

    private static bool Equivalent(BoxPlacement left, BoxPlacement right) =>
        left.Sku == right.Sku && OriginalLength(left) == OriginalLength(right) &&
        OriginalWidth(left) == OriginalWidth(right) && left.Height == right.Height;

    private static int ComparePlacement(BoxPlacement left, BoxPlacement right)
    {
        var result = left.StackLevel.CompareTo(right.StackLevel);
        if (result != 0) return result;
        result = left.X.CompareTo(right.X);
        if (result != 0) return result;
        result = left.Y.CompareTo(right.Y);
        if (result != 0) return result;
        result = left.Z.CompareTo(right.Z);
        if (result != 0) return result;
        return left.Orientation.CompareTo(right.Orientation);
    }

    internal static string StateKey(int index, IEnumerable<BoxPlacement> boxes) => index + "|" +
        string.Join(";", boxes.Select(box =>
                $"{box.Sku},{box.X},{box.Y},{box.Z},{box.Length},{box.Width},{box.StackLevel}")
            .OrderBy(value => value, StringComparer.Ordinal));

    internal static LayerPlan CloneLayer(LayerPlan source) => new LayerPlan
    {
        FixedPatternBlockId = source.FixedPatternBlockId,
        LayerIndex = source.LayerIndex,
        Kind = source.Kind,
        BaseZ = source.BaseZ,
        Height = source.Height,
        HasIntermediatePalletAbove = source.HasIntermediatePalletAbove,
        IsFixedPattern = source.IsFixedPattern,
        FullLayerSupport = source.FullLayerSupport,
        IsTopMerged = source.IsTopMerged,
        Boxes = source.Boxes.Select(CloneBox).ToList()
    };

    internal static BoxPlacement CloneBox(BoxPlacement source) => new BoxPlacement
    {
        PlacementId = source.PlacementId,
        Sequence = source.Sequence,
        Sku = source.Sku,
        PalletId = source.PalletId,
        Station = source.Station,
        LayerIndex = source.LayerIndex,
        X = source.X,
        Y = source.Y,
        Z = source.Z,
        Length = source.Length,
        Width = source.Width,
        Height = source.Height,
        Orientation = source.Orientation,
        Weight = source.Weight,
        SupportColumn = source.SupportColumn,
        StackLevel = source.StackLevel,
        SupportedByPlacementIds = source.SupportedByPlacementIds.ToList(),
        ApproachPoint = source.ApproachPoint == null ? null : new ApproachPoint {
            X = source.ApproachPoint.X, Y = source.ApproachPoint.Y, Z = source.ApproachPoint.Z }
    };

    private static IEnumerable<List<BoxPlacement>> BlockLayouts(List<BoxPlacement> source, int baseZ,
        PalletSpecification pallet, int gap, double ratio, IReadOnlyDictionary<string, int> ranks, Func<bool> stop)
    {
        // 同SKU前缀组成底面矩形/尾数块；余箱仍使用原EMS真实支撑候选。
        var ordered = Ordered(source, ranks);
        var first = ordered.TakeWhile(b => Equivalent(b, ordered[0])).ToList();
        // 保留所有同SKU前缀长度。分阶段调度、问题去重和路径位掩码负责压缩耗时，
        // 这里不以“典型块大小”裁掉候选，避免为提速漏掉更紧凑的软质量方案。
        foreach (var count in Enumerable.Range(1, first.Count).Reverse())
        {
            if (stop()) yield break;
            var block = PackUniformPlane(first.Take(count).ToList(), baseZ, pallet);
            if (block == null) continue;
            var frame = LayoutScoring.Frame(block);
            foreach (var dx in new[] { 0, -frame.X, pallet.Length - frame.Right }.Distinct())
            foreach (var dy in new[] { 0, -frame.Y, pallet.Width - frame.Top }.Distinct())
            {
                if (stop()) yield break;
                var moved = block.Select(CloneBox).ToList();
                foreach (var b in moved) { b.X += dx; b.Y += dy; }
                var layout = TryArrangeGreedy(ordered.Skip(count).ToList(), moved, baseZ, pallet, gap, ratio, ranks, stop);
                if (layout != null) yield return layout;
            }
        }
    }
}
