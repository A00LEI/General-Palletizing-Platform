using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal static partial class TopLayerMerger
{
    // Null denotes a cooperative yield, not geometric failure.
    internal static IEnumerable<List<BoxPlacement>?> LayoutSteps(List<BoxPlacement> lower, List<BoxPlacement> upper,
        int baseZ, PlannerOptions options, IReadOnlyDictionary<string, int> ranks, int phase,
        Func<bool> stop, Func<bool> accepted,
        Func<IReadOnlyList<BoxPlacement>, int, bool, bool, IEnumerable<List<BoxPlacement>?>>? columnFactory = null,
        TopWorkMetrics? metrics = null)
    {
        if (options.SearchStrategy == PlannerSearchStrategy.Structured && phase == 2) yield break;
        var pallet = options.Pallet; var gap = options.ArhatCartonGap; var ratio = options.TopMergeMinSupportRatio;
        var source = lower.Concat(upper).ToList();
        IEnumerable<List<BoxPlacement>?> Columns(int level, bool exhaustive, bool crossSku = false) => columnFactory == null
            ? ColumnSteps(source, baseZ, pallet, gap, ranks, level, stop, exhaustive, metrics, crossSku: crossSku)
            : columnFactory(source, level, exhaustive, crossSku);
        IEnumerable<List<BoxPlacement>?> CrossSkuLayouts(bool blocks)
        {
            if(stop()) yield break;
            var runs=ContinuousGeometryRuns.Create(source,ranks);
            if(!runs.Any(run=>ContinuousGeometryRuns.IsMixed(run))) yield break;
            var fits=runs.Select(g=>(pallet.MaxStackHeight-baseZ)/g[0].Height).ToArray();
            if(fits.Any(f=>f<=0)) yield break;
            var max=runs.Select((g,i)=>Math.Min(g.Count,fits[i])).Max();
            var levels=new HashSet<string>(StringComparer.Ordinal);
            for(var level=1;level<=max && !stop();level++)
            {
                var key=string.Join(",",runs.Select((g,i)=>(g.Count+Math.Min(level,fits[i])-1)/Math.Min(level,fits[i])));
                if(!levels.Add(key)) continue;
                var found=false;
                foreach(var x in Columns(level,false,true)){if(x!=null)found=true; yield return x;}
                if(!blocks && found) break;
            }
            if(!blocks || stop() || !ContinuousGeometryRuns.IsMixed(runs[0])) yield break;
            var ordered=Ordered(source,ranks); var first=runs[0];
            var originalCount=ordered.TakeWhile(b=>Equivalent(b,ordered[0])).Count();
            // Original single-SKU prefix blocks already ran. Only append the new cross-boundary sizes.
            for(var count=first.Count;count>originalCount && !stop();count--)
            {
                var block=PackUniformPlane(first.Take(count).ToList(),baseZ,pallet); yield return null;
                if(block==null) continue;
                var frame=LayoutScoring.Frame(block);
                foreach(var dx in new[]{0,-frame.X,pallet.Length-frame.Right}.Distinct())
                foreach(var dy in new[]{0,-frame.Y,pallet.Width-frame.Top}.Distinct())
                {
                    if(stop()) yield break;
                    var moved=block.Select(CloneBox).ToList();
                    foreach(var b in moved){b.X+=dx;b.Y+=dy;}
                    if(metrics!=null)metrics.CrossSkuBlockAttempts++;
                    foreach(var x in GreedySteps(ordered.Skip(count).ToList(),moved,baseZ,options,ranks,stop,metrics)) yield return x;
                }
            }
        }
        if (phase == 0)
        {
            yield return TryCompactTwoLevels(lower, upper, baseZ, pallet, ratio, ranks);
            var area = (long)pallet.Length * pallet.Width;
            var minimum = Math.Max(1, (int)((source.Sum(b => (long)b.Length * b.Width) + area - 1) / area));
            foreach (var level in ColumnLevelCandidates(source, baseZ, pallet, minimum, stop))
            {
                bool found = false;
                foreach (var x in Columns(level, false))
                { if (x != null) found = true; yield return x; }
                if (found || stop()) break;
            }
            foreach(var x in CrossSkuLayouts(false)) yield return x;
        }
        else if (phase == 1)
        {
            if (options.TopQualityEnabled)
            {
                foreach (var level in ColumnLevelCandidates(source, baseZ, pallet, 1, stop))
                    foreach (var x in Columns(level, false)) yield return x;
                var ordered = Ordered(source, ranks);
                var first = ordered.TakeWhile(b => Equivalent(b, ordered[0])).ToList();
                for (var count = first.Count; count >= 1; count--)
                {
                    if (stop()) yield break;
                    var block = PackUniformPlane(first.Take(count).ToList(), baseZ, pallet);
                    yield return null;
                    if (block == null) continue;
                    var frame = LayoutScoring.Frame(block);
                    foreach (var dx in new[] { 0, -frame.X, pallet.Length - frame.Right }.Distinct())
                    foreach (var dy in new[] { 0, -frame.Y, pallet.Width - frame.Top }.Distinct())
                    {
                        var moved = block.Select(CloneBox).ToList();
                        foreach (var b in moved) { b.X += dx; b.Y += dy; }
                        foreach (var x in GreedySteps(ordered.Skip(count).ToList(), moved, baseZ, options, ranks, stop, metrics))
                            yield return x;
                    }
                }
                foreach(var x in CrossSkuLayouts(true)) yield return x;
            }
        }
        else if (phase == 3)
        {
            foreach (var x in GreedySteps(upper, lower, baseZ, options, ranks, stop, metrics)) yield return x;
        }
        else
        {
            // The expensive column fallback resumes its original 2D DFS instead of restarting it.
            foreach (var level in ColumnLevelCandidates(source, baseZ, pallet, 1, stop))
                foreach (var x in Columns(level, true)) yield return x;
            if (!accepted())
                foreach (var x in DeepSteps(upper, lower, baseZ, options, ranks, stop, accepted, metrics)) yield return x;
            if (!accepted())
                foreach (var x in DeepSteps(source, new List<BoxPlacement>(), baseZ, options, ranks, stop, accepted, metrics)) yield return x;
        }
    }

    private static IEnumerable<List<BoxPlacement>?> GreedySteps(IReadOnlyList<BoxPlacement> pending,
        IReadOnlyList<BoxPlacement> fixedBoxes, int baseZ, PlannerOptions options, IReadOnlyDictionary<string, int> ranks, Func<bool> stop,
        TopWorkMetrics? metrics = null)
    {
        var placed = fixedBoxes.Select(CloneBox).ToList();
        foreach (var b in Ordered(pending, ranks))
        {
            TopPlacementCandidate? best = null;
            foreach (var c in TopCandidateSearch.Scan(b, placed, baseZ, options.Pallet,
                         options.ArhatCartonGap, options.TopMergeMinSupportRatio, ranks, stop,
                         bestOnly: options.SearchStrategy == PlannerSearchStrategy.Structured,
                         policy: options.TopPlacementPolicy, metrics: metrics))
            {
                if (c.IsPulse) { yield return null; continue; }
                if (!best.HasValue || c.CompareTo(best.Value) < 0) best = c;
            }
            if (stop() || !best.HasValue) yield break;
            placed.Add(best.Value.Materialize(b, placed, baseZ, ranks));
        }
        yield return placed;
    }

    internal static IEnumerable<List<BoxPlacement>?> DeepSteps(IReadOnlyList<BoxPlacement> pending,
        IReadOnlyList<BoxPlacement> fixedBoxes, int baseZ, PlannerOptions options, IReadOnlyDictionary<string, int> ranks,
        Func<bool> stop, Func<bool> accepted, TopWorkMetrics? metrics, bool prefixPathCheck = true, bool incrementalPrefix = true,
        bool relaxedSpaceBound = false, bool compactVisited = true)
    {
        var placed = fixedBoxes.Select(CloneBox).ToList();
        var ordered = Ordered(pending, ranks);
        TopPrefixPathSession? prefixSession = null;
        var visited = compactVisited ? null : new HashSet<string>(StringComparer.Ordinal);
        var compactKeys = compactVisited ? new ExactPrefixSet() : null;
        long retainedKeyBytes = 0;
        var buffers = Enumerable.Range(0, ordered.Count).Select(_ => new List<TopPlacementCandidate>()).ToArray();
        RelaxedTopSpace? rootSpace=null;
        if(relaxedSpaceBound)
        {
            var started=System.Diagnostics.Stopwatch.GetTimestamp();
            rootSpace=RelaxedTopSpace.Full(options.Pallet,baseZ);
            foreach(var b in placed){rootSpace=rootSpace?.Subtract(b,stop);if(rootSpace==null)break;}
            if(metrics!=null)metrics.SpaceBoundTicks+=System.Diagnostics.Stopwatch.GetTimestamp()-started;
        }
        IEnumerable<List<BoxPlacement>?> Search(int index,RelaxedTopSpace? parentSpace)
        {
            if (stop() || accepted()) yield break;
            yield return null;
            if (index == ordered.Count) { yield return placed.Select(CloneBox).ToList(); yield break; }
            var space=parentSpace;
            if(space!=null)
            {
                var started=System.Diagnostics.Stopwatch.GetTimestamp();
                bool impossible;
                try
                {
                    if(index>0)space=space.Subtract(placed[placed.Count-1],stop);
                    if(metrics!=null){metrics.SpaceBoundChecks++;metrics.SpaceBoundPeakCuboids=Math.Max(metrics.SpaceBoundPeakCuboids,space?.Spaces.Count??0);}
                    impossible=space?.CanFitRemaining(ordered,index,stop)==false&&!stop();
                    if(impossible&&metrics!=null)metrics.SpaceBoundPrunes++;
                }
                finally {if(metrics!=null)metrics.SpaceBoundTicks+=System.Diagnostics.Stopwatch.GetTimestamp()-started;}
                if(impossible)yield break;
            }
            var key = StateKey(index, placed);
            if (index > 0) key += "|last:" + StateKey(0, new[] { placed[fixedBoxes.Count + index - 1] });
            if (metrics != null) metrics.DeepVisits++;
            var beforeBytes=compactKeys?.EstimatedBytes??0;
            if (!(compactKeys?.Add(key)??visited!.Add(key))) { if (metrics != null) metrics.DeepDuplicates++; yield break; }
            var keyBytes = compactKeys!=null ? compactKeys.EstimatedBytes-beforeBytes : 64L + key.Length * 2L;
            retainedKeyBytes += keyBytes;
            metrics?.Added(false, keyBytes);
            // Stop at the first impossible prefix, not only immediately before the last carton.
            // A cancelled/partial check never certifies failure; preserve all viable complete layouts.
            if (prefixPathCheck && options.ApproachEnabled && placed.Count >= 2)
            {
                if (incrementalPrefix)
                {
                    if (prefixSession == null)
                    {
                        prefixSession = new TopPrefixPathSession(fixedBoxes.Count + ordered.Count, options, ranks);
                        if (metrics != null)
                        {
                            metrics.PrefixLiveBytes += prefixSession.EstimatedBytes;
                            metrics.PrefixPeakBytes = Math.Max(metrics.PrefixPeakBytes, metrics.PrefixLiveBytes);
                        }
                    }
                    if (prefixSession.Impossible(placed, baseZ, stop, metrics)) yield break;
                }
                else if (TopPrefixPathCheck.Impossible(placed, baseZ, options, ranks, stop, metrics)) yield break;
            }
            var buffer = buffers[index]; buffer.Clear();
            foreach (var c in TopCandidateSearch.Scan(ordered[index], placed, baseZ, options.Pallet,
                         options.ArhatCartonGap, options.TopMergeMinSupportRatio, ranks, stop,
                         policy: options.TopPlacementPolicy, metrics: metrics))
                if (c.IsPulse) yield return null; else buffer.Add(c);
            if (stop()) yield break;
            buffer.Sort();
            foreach (var c in buffer)
            {
                var candidate = c.Materialize(ordered[index], placed, baseZ, ranks);
                if (index > 0 && Equivalent(ordered[index - 1], ordered[index]) &&
                    ComparePlacement(candidate, placed[fixedBoxes.Count + index - 1]) < 0) continue;
                placed.Add(candidate);
                foreach (var x in Search(index + 1,space)) yield return x;
                placed.RemoveAt(placed.Count - 1);
                if (stop() || accepted()) yield break;
            }
        }
        try { foreach (var x in Search(0,rootSpace)) yield return x; }
        finally
        {
            if (metrics != null)
            {
                metrics.DeepLiveKeyBytes -= retainedKeyBytes;
                if (prefixSession != null) metrics.PrefixLiveBytes -= prefixSession.EstimatedBytes;
            }
        }
    }
    internal static IEnumerable<List<BoxPlacement>?> ColumnSteps(IReadOnlyList<BoxPlacement> source,
        int baseZ, PalletSpecification pallet, int cartonGap, IReadOnlyDictionary<string, int> skuRanks,
        int levelLimit, Func<bool> shouldStop, bool exhaustivePacking = true, TopWorkMetrics? metrics = null,
        FootprintPackingService? footprints = null, bool finiteVariants = false, bool crossSku = false)
    {
        var columns = new List<List<BoxPlacement>>();
        var tokens = new List<BoxToken>();
        IEnumerable<List<BoxPlacement>> groups = crossSku ? ContinuousGeometryRuns.Create(source,skuRanks) : source.GroupBy(box =>
                     (box.Sku, Length: OriginalLength(box), Width: OriginalWidth(box), box.Height))
                 .OrderBy(group => skuRanks.TryGetValue(group.First().Sku, out var rank) ? rank : int.MaxValue)
                 .Select(group=>group.OrderBy(box=>box.Sequence).ThenBy(box=>box.PlacementId,StringComparer.Ordinal).ToList());
        if(crossSku && metrics!=null)metrics.CrossSkuColumnJobs++;
        foreach (var boxes in groups)
        {
            if(shouldStop()) yield break;
            var maxLevels = Math.Min(levelLimit, (pallet.MaxStackHeight - baseZ) / boxes[0].Height);
            if (maxLevels == 0) yield break;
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

        if (!LayerPacker.HasNecessaryArea(pallet.Length, pallet.Width, tokens, cartonGap)) yield break;
        var packingOrder = tokens.OrderByDescending(token => (long)token.Line.Length * token.Line.Width)
            .ThenBy(token => skuRanks.TryGetValue(token.Line.Sku, out var rank) ? rank : int.MaxValue)
            .ThenBy(token => token.TokenIndex).ToList();
        if (footprints != null)
        {
            foreach (var step in footprints.Steps(pallet.Length, pallet.Width, cartonGap, packingOrder, exhaustivePacking, finiteVariants))
            {
                if (shouldStop()) yield break;
                if (step == null) yield return null;
                else yield return BuildColumns(step.Select(p => new PackedToken {
                    Token = packingOrder[p.InputIndex], Rect = p.Rect, Orientation = p.Orientation }));
            }
            yield break;
        }
        LayerPacker? packer = null;
        if (footprints == null)
        {
        foreach (var step in LayerPacker.ShelfSteps(pallet.Length, pallet.Width, packingOrder, shouldStop, cartonGap))
        { if (step == null) yield return null; else packer = step; }
        if (packer == null)
        {
            var greedy = new LayerPacker(pallet.Length, pallet.Width, cartonGap);
            if (packingOrder.All(greedy.TryPlace)) packer = greedy;
            else if (exhaustivePacking)
                foreach (var step in LayerPacker.FirstSteps(pallet.Length, pallet.Width, packingOrder, shouldStop, cartonGap, metrics))
                { if (step == null) yield return null; else packer = step; }
        }
        if (packer == null) yield break;
        packer.Center();
        }
        yield return BuildColumns(packer!.Placed);
        List<BoxPlacement> BuildColumns(IEnumerable<PackedToken> packedTokens)
        {
        if(crossSku && metrics!=null)metrics.CrossSkuColumnLayouts++;
        var placed = new List<BoxPlacement>();
        foreach (var packed in packedTokens)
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
    }

}
