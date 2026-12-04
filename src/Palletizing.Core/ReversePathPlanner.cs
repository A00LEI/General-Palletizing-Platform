using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;

namespace Palletizing.Core;

/// <summary>Exact fixed-layout nine-direction feasibility using monotone reverse elimination.</summary>
internal static class ReversePathPlanner
{
    internal static ApproachReport Plan(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> skuOrder,
        PlannerOptions options, Func<bool> stop, bool replayOnly, ApproachCollisionMemo? memo)
    {
        var report = new ApproachReport();
        if (!options.ApproachEnabled) return report;
        var all = stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).OrderBy(b => b.Sequence).ToList();
        ApproachReport Fail(string message, BoxPlacement? box = null, string obstacle = "")
        {
            report.Status = stop() ? options.CancellationToken.IsCancellationRequested
                ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached : ApproachStatus.CandidateSearchExhausted;
            report.Conflicts.Add(new CollisionConflict { Message = message, PlacementId = box?.PlacementId ?? "",
                Reason = PathConflictReason.InvalidGeometry,
                PalletId = box?.PalletId ?? "", LayerIndex = box?.LayerIndex ?? 0, ObstaclePlacementId = obstacle });
            if (!replayOnly) foreach (var b in all) b.ApproachPoint = null;
            return report;
        }
        var ids = new HashSet<string>(StringComparer.Ordinal);
        foreach (var b in all)
            if (string.IsNullOrEmpty(b.PlacementId) || !ids.Add(b.PlacementId)) return Fail("重复或空纸箱ID", b);
        if (!ApproachPlanner.ValidateGeometry(stacks, skuOrder, options, stop, out var error)) return Fail(error);
        if (replayOnly) return Replay(stacks, all, skuOrder, options, stop, report, Fail);
        var ranks = skuOrder.Select((sku, rank) => (sku, rank)).ToDictionary(x => x.sku, x => x.rank);
        var ordered = new List<(BoxPlacement Box, int Local)>();
        foreach (var stack in stacks)
        {
            if (stop()) return Fail("路径检查中止");
            var boxes = stack.Layers.SelectMany(l => l.Boxes).OrderBy(b => b.Z).ThenBy(b => b.Y).ThenBy(b => b.X)
                .ThenBy(b => b.Length).ThenBy(b => b.Width).ThenBy(b => b.Height).ThenBy(b => b.Orientation).ToArray();
            if (boxes.Length == 0) continue;
            var plates = stack.Layers.Where(l => l.Kind == LayerKind.IntermediatePallet)
                .OrderBy(l => l.BaseZ).ThenBy(l => l.Height).ToArray();
            var n = boxes.Length + plates.Length;
            var points = boxes.Select(b => ApproachPlanner.Points(b, options).ToArray()).ToArray();
            var index = boxes.Select((b, i) => (b.PlacementId, i)).ToDictionary(x => x.PlacementId, x => x.i);
            var successors = new BitRows(n, n);
            for (var i = 0; i < boxes.Length; i++)
            {
                if (boxes[i].Z + options.Gripper!.ContactHeight - options.Gripper.ClearanceZ < -1e-8)
                    return Fail("夹具本体/安全包围盒越入底托上表面以下", boxes[i]);
                for (var j = 0; j < boxes.Length; j++)
                    if (i != j && (ranks[boxes[i].Sku] < ranks[boxes[j].Sku] ||
                        boxes[i].LayerIndex < boxes[j].LayerIndex)) successors.Set(i, j);
                foreach (var support in boxes[i].SupportedByPlacementIds)
                    if (index.TryGetValue(support, out var s)) successors.Set(s, i);
                for (var p = 0; p < plates.Length; p++)
                {
                    if (boxes[i].LayerIndex < plates[p].LayerIndex) successors.Set(i, boxes.Length + p);
                    if (boxes[i].LayerIndex > plates[p].LayerIndex) successors.Set(boxes.Length + p, i);
                }
            }
            PathMatrix? Build()
            {
                var matrix = new PathMatrix(boxes.Length, n);
                var solids = boxes.Select(ApproachPlanner.Solid.Box).ToArray();
                for (var i = 0; i < boxes.Length; i++)
                for (var d = 0; d < 9; d++)
                {
                    if (stop()) return null; // Partial matrices must never enter the cache.
                    for (var j = 0; j < boxes.Length; j++)
                    {
                        if (i == j) continue;
                        matrix.PairChecks++;
                        if (!ApproachPlanner.PathClear(boxes[i], points[i][d], solids[j], options))
                            matrix.Blockers.Set(i * 9 + d, j);
                    }
                    for (var p = 0; p < plates.Length; p++)
                        if (!ApproachPlanner.PathClear(boxes[i], points[i][d],
                            new ApproachPlanner.Solid(0, 0, plates[p].BaseZ, options.Pallet.Length,
                                options.Pallet.Width, plates[p].Height), options, false))
                            matrix.Blockers.Set(i * 9 + d, boxes.Length + p);
                }
                return matrix;
            }
            var key = Key(boxes, plates, options);
            var matrix = memo == null ? Build() : memo.GetMatrix(key, Build);
            if (matrix == null) return Fail("阻挡矩阵计算中止");
            report.PairChecks += matrix.PairChecks;
            report.DirectionCandidates += boxes.Length * 9;
            report.SearchGroups++;
            if (!Solve(matrix, successors, stop, out var removal, out var directions, out var examined))
            {
                var failure = Fail(stop() ? "路径检查中止" : "固定布局的九方向与SKU/支撑/托盘依赖不存在可执行箱序", boxes[0]);
                failure.Conflicts[0].Reason = PathConflictReason.DependencyBlocked;
                if (!stop())
                {
                    // Derive bounded diagnostic examples only on failure. Geometry caches
                    // never retain caller-specific SKU/placement IDs or add per-pair objects.
                    var removed = new HashSet<int>(removal);
                    var reasons = new HashSet<PathConflictReason>();
                    for (var i = 0; i < boxes.Length && reasons.Count < 4 && !stop(); i++)
                    {
                        if (removed.Contains(i)) continue;
                        for (var d = 0; d < 9 && !stop(); d++)
                        {
                            for (var j = 0; j < n && !stop(); j++)
                            {
                                if (removed.Contains(j) || !matrix.Blockers.Contains(i * 9 + d, j)) continue;
                                var solid = j < boxes.Length ? ApproachPlanner.Solid.Box(boxes[j]) :
                                    new ApproachPlanner.Solid(0, 0, plates[j - boxes.Length].BaseZ, options.Pallet.Length,
                                        options.Pallet.Width, plates[j - boxes.Length].Height);
                                var reason = ApproachPlanner.PathFailure(boxes[i], points[i][d], solid, options, j < boxes.Length);
                                if (reason != PathConflictReason.None && reasons.Add(reason))
                                    failure.Conflicts.Add(new CollisionConflict { Reason = reason, PlacementId = boxes[i].PlacementId,
                                        PalletId = boxes[i].PalletId, LayerIndex = boxes[i].LayerIndex,
                                        ObstaclePlacementId = j < boxes.Length ? boxes[j].PlacementId : stack.StackId + "/P" + plates[j - boxes.Length].LayerIndex,
                                        Message = $"固定布局方向{d}的阻挡示例：{reason}；不代表其他布局无解" });
                                break; // One actual blocker per remaining direction; not an exhaustive collision inventory.
                            }
                        }
                    }
                }
                if (stop()) failure.Status = options.CancellationToken.IsCancellationRequested ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached;
                return failure;
            }
            report.SearchStates += examined;
            var local = 0;
            for (var k = removal.Count - 1; k >= 0; k--)
            {
                var i = removal[k];
                if (i >= boxes.Length) continue;
                boxes[i].ApproachPoint = points[i][directions[i]];
                ordered.Add((boxes[i], local++));
            }
        }
        if (stop()) return Fail("路径检查中止");
        var sequence = ordered.OrderBy(x => ranks[x.Box.Sku]).ThenBy(x => x.Box.PalletId, StringComparer.Ordinal)
            .ThenBy(x => x.Local).Select(x => x.Box).ToList();
        for (var i = 0; i < sequence.Count; i++) sequence[i].Sequence = i + 1;
        report.Status = ApproachStatus.Passed;
        report.CheckedCartons = sequence.Count;
        return report;
    }

    // Also tested directly against exhaustive forward enumeration, including dependency cycles.
    internal static bool Solve(PathMatrix matrix, BitRows successors, Func<bool> stop,
        out List<int> removal, out int[] directions, out long examined)
    {
        removal = new List<int>(matrix.Nodes); directions = new int[matrix.Boxes]; examined = 0;
        var remaining = new ulong[(matrix.Nodes + 63) / 64];
        for (var i = 0; i < matrix.Nodes; i++) remaining[i >> 6] |= 1UL << (i & 63);
        while (removal.Count < matrix.Nodes)
        {
            if (stop()) return false;
            var chosen = -1;
            // Descending tie order yields stable low-coordinate-first forward sequences where unconstrained.
            for (var i = matrix.Nodes - 1; i >= 0; i--)
            {
                if ((remaining[i >> 6] & (1UL << (i & 63))) == 0 || successors.Intersects(i, remaining)) continue;
                examined++;
                if (i >= matrix.Boxes) { chosen = i; break; }
                for (var d = 0; d < 9; d++)
                    if (!matrix.Blockers.Intersects(i * 9 + d, remaining))
                    { chosen = i; directions[i] = d; break; }
                if (chosen >= 0) break;
            }
            if (chosen < 0) return false;
            remaining[chosen >> 6] &= ~(1UL << (chosen & 63));
            removal.Add(chosen);
        }
        return true;
    }

    // Independent forward geometry replay: no nine-direction search or cached blocker matrices.
    private static ApproachReport Replay(IReadOnlyList<ArhatStackPlan> stacks, List<BoxPlacement> boxes,
        IReadOnlyList<string> order, PlannerOptions options, Func<bool> stop, ApproachReport report,
        Func<string, BoxPlacement?, string, ApproachReport> fail)
    {
        var rank = order.Select((s, i) => (s, i)).ToDictionary(x => x.s, x => x.i);
        var done = new HashSet<string>(StringComparer.Ordinal);
        var plates = stacks.SelectMany(s => s.Layers.Where(l => l.Kind == LayerKind.IntermediatePallet)
            .Select(l => (s.StackId, Layer: l, Below: boxes.Where(b => b.PalletId == s.StackId && b.LayerIndex < l.LayerIndex).ToArray()))).ToArray();
        var previousRank = -1;
        ApproachReport Conflict(PathConflictReason reason, BoxPlacement box, string obstacle, string message)
        {
            var result = fail(message, box, obstacle);
            result.Conflicts[result.Conflicts.Count - 1].Reason = reason;
            return result;
        }
        for (var i = 0; i < boxes.Count; i++)
        {
            var b = boxes[i];
            if (stop()) return fail("重放中止", b, "");
            if (rank[b.Sku] < previousRank || b.ApproachPoint == null ||
                b.Z + options.Gripper!.ContactHeight - options.Gripper.ClearanceZ < -1e-8)
                return fail("型号连续或过渡点不合法", b, "");
            previousRank = rank[b.Sku];
            foreach (var support in b.SupportedByPlacementIds)
                if (!done.Contains(support)) return fail("支撑箱尚未放置", b, support);
            for (var j = 0; j < boxes.Count; j++)
            {
                var other = boxes[j];
                if (other.PalletId != b.PalletId || j == i) continue;
                if (j > i && other.LayerIndex < b.LayerIndex) return fail("下层尚未完成", b, other.PlacementId);
                if (j >= i) continue;
                report.PairChecks++;
                var reason = ApproachPlanner.PathFailure(b, b.ApproachPoint, ApproachPlanner.Solid.Box(other), options);
                if (reason != PathConflictReason.None)
                    return Conflict(reason, b, other.PlacementId, "原点位重放: " + reason);
            }
            foreach (var p in plates)
                if (p.StackId == b.PalletId && p.Below.All(x => done.Contains(x.PlacementId)) &&
                    !ApproachPlanner.PathClear(b, b.ApproachPoint, new ApproachPlanner.Solid(0, 0, p.Layer.BaseZ,
                        options.Pallet.Length, options.Pallet.Width, p.Layer.Height), options, false))
                    return Conflict(PathConflictReason.IntermediatePallet, b, "Plate-" + p.Layer.LayerIndex,
                        "进入段与已经放置的中间托盘相交");
            done.Add(b.PlacementId);
        }
        if (stop()) return fail("重放中止", null, "");
        report.Status = ApproachStatus.Passed; report.CheckedCartons = boxes.Count;
        return report;
    }

    private static string Key(BoxPlacement[] boxes, LayerPlan[] plates, PlannerOptions o)
    {
        var g = o.Gripper!;
        var key = new StringBuilder();
        key.Append("gripper-center-v1:").Append((int)g.Anchor).Append('|');
        key.Append(FormattableString.Invariant($"{o.Pallet.Length},{o.Pallet.Width},{g.Length},{g.Width},{g.Height},{g.ContactHeight},{g.ClearanceXY},{g.ClearanceZ},{g.RotateWithCarton},{o.ApproachHorizontalFactor:R},{o.ApproachHeightFactor:R},{o.ApproachSqueezeClearance}|"));
        foreach (var b in boxes) key.Append(FormattableString.Invariant($"{b.X},{b.Y},{b.Z},{b.Length},{b.Width},{b.Height},{b.Orientation};"));
        key.Append('#');
        foreach (var p in plates) key.Append(p.BaseZ).Append(',').Append(p.Height).Append(';');
        return key.ToString();
    }
}
