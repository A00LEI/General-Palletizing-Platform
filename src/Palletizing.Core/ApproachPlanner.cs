using System;
using System.Collections.Generic;
using System.Linq;
using System.Numerics;

namespace Palletizing.Core;

/// <summary>固定姿态线性进入；按SKU块搜索箱序。所有缓存仅属于本次几何布局。</summary>
internal static class ApproachPlanner
{
    internal readonly struct Solid
    {
        public readonly double X, Y, Z, L, W, H;
        public Solid(double x, double y, double z, double l, double w, double h)
        { X = x; Y = y; Z = z; L = l; W = w; H = h; }
        public static Solid Box(BoxPlacement b) => new Solid(b.X - b.Length / 2, b.Y - b.Width / 2,
            b.Z - b.Height, b.Length, b.Width, b.Height);
    }

    internal static IEnumerable<ApproachPoint> Points(BoxPlacement box, PlannerOptions options)
    {
        var dx = box.Length * options.ApproachHorizontalFactor;
        var dy = box.Width * options.ApproachHorizontalFactor;
        foreach (var direction in new[] { (0, 0), (1, 0), (0, 1), (-1, 0), (0, -1),
                     (1, 1), (1, -1), (-1, 1), (-1, -1) })
            yield return new ApproachPoint { X = box.X + direction.Item1 * dx,
                Y = box.Y + direction.Item2 * dy, Z = box.Z + box.Height * options.ApproachHeightFactor };
    }

    internal static int[] NonDominatedDirections(BigInteger[] blockers, bool[][] plateBlockers)
    {
        if (blockers.Length != plateBlockers.Length)
            throw new ArgumentException("方向阻挡数据长度不一致");
        bool Dominates(int left, int right)
        {
            if ((blockers[left] | blockers[right]) != blockers[right]) return false;
            if (plateBlockers[left].Length != plateBlockers[right].Length)
                throw new ArgumentException("中间托盘方向阻挡数据长度不一致");
            for (var plate = 0; plate < plateBlockers[left].Length; plate++)
                if (plateBlockers[left][plate] && !plateBlockers[right][plate]) return false;
            return true;
        }

        var keep = new List<int>();
        for (var direction = 0; direction < blockers.Length; direction++)
        {
            var dominated = false;
            for (var other = 0; other < blockers.Length; other++)
            {
                if (other == direction || !Dominates(other, direction)) continue;
                if (!Dominates(direction, other) || other < direction) { dominated = true; break; }
            }
            if (!dominated) keep.Add(direction);
        }
        return keep.ToArray();
    }

    /// <summary>开放实体相交；恰在终点接触支撑顶面不算碰撞。</summary>
    internal static bool SweptIntersects(Solid movingAtEnd, Solid obstacle, double dx, double dy, double dz)
    {
        var enter = 0.0;
        var leave = 1.0;
        bool Axis(double a, double size, double b, double otherSize, double delta)
        {
            const double epsilon = 1e-8;
            var low = b - a - size + epsilon;
            var high = b + otherSize - a - epsilon;
            if (Math.Abs(delta) < epsilon) return low < 0 && high > 0;
            var t1 = low / delta;
            var t2 = high / delta;
            enter = Math.Max(enter, Math.Min(t1, t2));
            leave = Math.Min(leave, Math.Max(t1, t2));
            return enter < leave;
        }
        return Axis(movingAtEnd.X, movingAtEnd.L, obstacle.X, obstacle.L, dx) &&
               Axis(movingAtEnd.Y, movingAtEnd.W, obstacle.Y, obstacle.W, dy) &&
               Axis(movingAtEnd.Z, movingAtEnd.H, obstacle.Z, obstacle.H, dz) && enter < leave;
    }

    internal static bool PathClear(BoxPlacement target, ApproachPoint point, Solid obstacle,
        PlannerOptions options, bool cartonObstacle = true)
        => PathFailure(target, point, obstacle, options, cartonObstacle) == PathConflictReason.None;

    internal static PathConflictReason PathFailure(BoxPlacement target, ApproachPoint point, Solid obstacle,
        PlannerOptions options, bool cartonObstacle = true)
    {
        var dx = point.X - target.X;
        var dy = point.Y - target.Y;
        var dz = point.Z - target.Z;
        if (double.IsNaN(dx + dy + dz) || double.IsInfinity(dx + dy + dz) || dz <= 0 ||
            options.Gripper == null || options.Gripper.Anchor != GripperAnchor.Center) return PathConflictReason.InvalidGeometry;
        var carton = Solid.Box(target);
        var gapX = Math.Max(0, Math.Max(obstacle.X - carton.X - carton.L, carton.X - obstacle.X - obstacle.L));
        var gapY = Math.Max(0, Math.Max(obstacle.Y - carton.Y - carton.W, carton.Y - obstacle.Y - obstacle.W));
        if (cartonObstacle && obstacle.Z + obstacle.H > carton.Z + 1e-8 &&
            obstacle.Z < carton.Z + carton.H && gapX < options.ApproachSqueezeClearance - 1e-8 &&
            gapY < options.ApproachSqueezeClearance - 1e-8)
        {
            // 对角邻箱只需朝其中一个开放轴离开；相反两侧夹堵则无候选。
            var open = obstacle.X + obstacle.L <= carton.X + 1e-8 && dx > 1e-8 ||
                       obstacle.X >= carton.X + carton.L - 1e-8 && dx < -1e-8 ||
                       obstacle.Y + obstacle.W <= carton.Y + 1e-8 && dy > 1e-8 ||
                       obstacle.Y >= carton.Y + carton.W - 1e-8 && dy < -1e-8;
            if (!open) return PathConflictReason.SqueezeDirection;
        }
        if (SweptIntersects(carton, obstacle, dx, dy, dz))
            return cartonObstacle ? PathConflictReason.CartonSweep : PathConflictReason.IntermediatePallet;
        var g = GripperGeometry.At(target, options.Gripper);
        var tool = new Solid(g.X, g.Y, g.Z, g.Length, g.Width, g.Height);
        return SweptIntersects(tool, obstacle, dx, dy, dz)
            ? cartonObstacle ? PathConflictReason.GripperSweep : PathConflictReason.IntermediatePallet
            : PathConflictReason.None;
    }

    public static ApproachReport Plan(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> skuOrder,
        PlannerOptions options, Func<bool> stop, bool replayOnly = false, bool exhaustiveSearch = true,
        ApproachCollisionMemo? collisionMemo = null)
        => ReversePathPlanner.Plan(stacks, skuOrder, options, stop, replayOnly, collisionMemo);

    // Retained as an independent small-instance test oracle, never called by production planning.
    internal static ApproachReport LegacyPlan(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> skuOrder,
        PlannerOptions options, Func<bool> stop, bool replayOnly = false, bool exhaustiveSearch = true,
        ApproachCollisionMemo? collisionMemo = null)
    {
        var report = new ApproachReport();
        if (!options.ApproachEnabled) return report;
        var boxes = stacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).OrderBy(b => b.Sequence).ToList();
        var ids = new Dictionary<string, int>(StringComparer.Ordinal);
        for (var i = 0; i < boxes.Count; i++)
            if (string.IsNullOrEmpty(boxes[i].PlacementId) || ids.ContainsKey(boxes[i].PlacementId))
                return Failure(boxes[i], "重复或空纸箱ID");
            else ids.Add(boxes[i].PlacementId, i);
        var ranks = skuOrder.Select((sku, rank) => (sku, rank)).ToDictionary(x => x.sku, x => x.rank);
        var done = new bool[boxes.Count];
        var sequence = new List<int>();
        var candidates = boxes.Select(b => replayOnly
            ? b.ApproachPoint == null ? new List<ApproachPoint>() : new List<ApproachPoint> { b.ApproachPoint }
            : Points(b, options).ToList()).ToList();
        var plates = stacks.SelectMany(s => s.Layers.Where(l => l.Kind == LayerKind.IntermediatePallet)
            .Select(l => (Stack: s.StackId, Layer: l, Below: boxes.Select((b, i) => (b, i))
                .Where(x => x.b.PalletId == s.StackId && x.b.LayerIndex < l.LayerIndex).Select(x => x.i).ToArray())))
            .ToList();
        var blockedBy = candidates.Select(points => points.Select(_ => BigInteger.Zero).ToArray()).ToArray();
        var plateBlocked = candidates.Select(points => points.Select(_ => new bool[plates.Count]).ToArray()).ToArray();
        var orderingBlockedBy = blockedBy;
        var orderingPlateBlocked = plateBlocked;
        var prerequisites = new BigInteger[boxes.Count];
        var blockingImpact = new int[boxes.Count];
        var doneMask = BigInteger.Zero;

        ApproachReport Failure(BoxPlacement b, string reason, string obstacle = "")
        {
            report.Status = ApproachStatus.CandidateSearchExhausted;
            report.Conflicts = new List<CollisionConflict> { new CollisionConflict { PlacementId = b.PlacementId,
                PalletId = b.PalletId, LayerIndex = b.LayerIndex, ObstaclePlacementId = obstacle, Message = reason } };
            return report;
        }
        bool Ready(int i, int currentSkuRank)
        {
            var b = boxes[i];
            return ranks.TryGetValue(b.Sku, out var rank) && rank == currentSkuRank &&
                   (prerequisites[i] & ~doneMask) == BigInteger.Zero;
        }
        bool Clear(int i, int direction, bool explain = false)
        {
            if (boxes[i].Z + options.Gripper!.ContactHeight - options.Gripper.ClearanceZ < -1e-8)
            {
                if (explain) Failure(boxes[i], "夹具本体/安全包围盒越入底托上表面以下，增加托盘无法修复首箱");
                return false;
            }
            var blockers = blockedBy[i][direction] & doneMask;
            if (blockers != BigInteger.Zero)
            {
                if (explain)
                {
                    var obstacle = 0;
                    while ((blockers & (BigInteger.One << obstacle)) == 0) obstacle++;
                    Failure(boxes[i], "邻箱挤压方向或扫掠实体冲突", boxes[obstacle].PlacementId);
                }
                return false;
            }
            for (var p = 0; p < plates.Count; p++)
            {
                if (stop()) return false;
                var plate = plates[p];
                if (plate.Stack != boxes[i].PalletId || !plateBlocked[i][direction][p]) continue;
                var active = true;
                for (var below = 0; below < plate.Below.Length; below++)
                    if (!done[plate.Below[below]]) { active = false; break; }
                if (!active) continue;
                if (explain) Failure(boxes[i], "进入段与已经放置的中间托盘相交", "Plate-" + plate.Layer.LayerIndex);
                return false;
            }
            report.CacheHits++;
            return true;
        }
        int CurrentSkuRank()
        {
            var current = int.MaxValue;
            for (var i = 0; i < boxes.Count; i++)
                if (!done[i] && ranks.TryGetValue(boxes[i].Sku, out var rank)) current = Math.Min(current, rank);
            return current;
        }
        int OrderingDirectionCount(int i)
        {
            if (boxes[i].Z + options.Gripper!.ContactHeight - options.Gripper.ClearanceZ < -1e-8) return 0;
            var count = 0;
            for (var direction = 0; direction < orderingBlockedBy[i].Length; direction++)
            {
                if ((orderingBlockedBy[i][direction] & doneMask) != BigInteger.Zero) continue;
                var blocked = false;
                for (var p = 0; p < plates.Count && !blocked; p++)
                {
                    if (!orderingPlateBlocked[i][direction][p] || plates[p].Stack != boxes[i].PalletId) continue;
                    blocked = plates[p].Below.All(below => done[below]);
                }
                if (!blocked) count++;
            }
            return count;
        }
        bool Replay()
        {
            for (var i = 0; i < boxes.Count; i++)
            {
                if (stop() || !Ready(i, CurrentSkuRank()) || candidates[i].Count != 1 || !Clear(i, 0, true)) return false;
                done[i] = true; doneMask |= BigInteger.One << i; sequence.Add(i);
            }
            return !stop();
        }

        bool SearchGroup(int[] group)
        {
            var localPositions = group.Select((global, local) => (global, local))
                .ToDictionary(item => item.global, item => item.local);
            var failedLocal = new HashSet<BigInteger>();
            var localMask = BigInteger.Zero;
            var choices = new int[group.Length + 1][];
            var nextChoice = new int[group.Length + 1];
            var depth = 0;
            while (!stop())
            {
                if (depth == group.Length) return true;
                var advanced = false;
                if (choices[depth] == null)
                {
                    report.SearchStates++;
                    choices[depth] = group.Where(i => !done[i] &&
                            (prerequisites[i] & ~doneMask) == BigInteger.Zero)
                        .Select(i => (Index: i, Directions: OrderingDirectionCount(i)))
                        .Where(item => item.Directions > 0)
                        .OrderBy(item => item.Directions).ThenBy(item => blockingImpact[item.Index])
                        .ThenByDescending(item => boxes[item.Index].StackLevel).ThenBy(item => boxes[item.Index].Z)
                        .ThenBy(item => item.Index).Select(item => item.Index).ToArray();
                }
                while (nextChoice[depth] < choices[depth].Length && !stop())
                {
                    var i = choices[depth][nextChoice[depth]++];
                    var direction = -1;
                    for (var d = 0; d < candidates[i].Count; d++)
                        if (Clear(i, d)) { direction = d; break; }
                    if (direction < 0) continue;
                    done[i] = true; doneMask |= BigInteger.One << i; sequence.Add(i);
                    localMask |= BigInteger.One << localPositions[i];
                    boxes[i].ApproachPoint = candidates[i][direction];
                    // 障碍只会增加；所有方向已经封堵的未放箱可证明此分支必败。
                    var blocked = failedLocal.Contains(localMask) || Enumerable.Range(0, boxes.Count).Any(j => !done[j] &&
                        boxes[j].PalletId == boxes[i].PalletId &&
                        !Enumerable.Range(0, candidates[j].Count).Any(d => Clear(j, d)));
                    if (!blocked)
                    {
                        depth++;
                        nextChoice[depth] = 0;
                        choices[depth] = null!;
                        advanced = true;
                        break;
                    }
                    sequence.RemoveAt(sequence.Count - 1); done[i] = false; doneMask ^= BigInteger.One << i;
                    localMask ^= BigInteger.One << localPositions[i];
                }
                if (advanced) continue;
                failedLocal.Add(localMask);
                if (depth == 0) return false;
                if (!exhaustiveSearch) return false;
                depth--;
                var previous = sequence[sequence.Count - 1];
                done[previous] = false; doneMask ^= BigInteger.One << previous;
                localMask ^= BigInteger.One << localPositions[previous];
                sequence.RemoveAt(sequence.Count - 1);
            }
            return false;
        }

        bool Search()
        {
            // 固定SKU顺序下，不同总垛互不形成障碍；同一总垛的层又有严格先后关系。
            // 分组求解不会改变任何箱最终成为障碍物的集合，避免后续组失败时回溯已经完成的独立组。
            for (var rank = 0; rank < skuOrder.Count && !stop(); rank++)
            {
                var sku = skuOrder[rank];
                var groups = Enumerable.Range(0, boxes.Count).Where(i => boxes[i].Sku == sku)
                    .GroupBy(i => new { boxes[i].PalletId, boxes[i].LayerIndex })
                    .OrderBy(group => group.Key.PalletId, StringComparer.Ordinal)
                    .ThenBy(group => group.Key.LayerIndex)
                    .Select(group => group.ToArray()).ToList();
                foreach (var group in groups)
                {
                    report.SearchGroups++;
                    if (!SearchGroup(group)) return false;
                }
            }
            return !stop() && sequence.Count == boxes.Count;
        }

        if (!ValidateGeometry(stacks, skuOrder, options, stop, out var geometryError))
        {
            Failure(boxes.FirstOrDefault() ?? new BoxPlacement(), geometryError);
            if (stop()) report.Status = options.CancellationToken.IsCancellationRequested ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached;
            return report;
        }
        for (var i = 0; i < boxes.Count; i++)
        {
            for (var j = 0; j < boxes.Count; j++)
                if (i != j && boxes[i].PalletId == boxes[j].PalletId && boxes[j].LayerIndex < boxes[i].LayerIndex)
                    prerequisites[i] |= BigInteger.One << j;
            foreach (var support in boxes[i].SupportedByPlacementIds)
                if (ids.TryGetValue(support, out var supportIndex)) prerequisites[i] |= BigInteger.One << supportIndex;
        }
        // 同一标准化整垛的“目标箱×方向×障碍”只做一次几何扫掠；后续候选直接复用阻挡位掩码。
        foreach (var stackId in boxes.Select(box => box.PalletId).Distinct(StringComparer.Ordinal))
        {
            var stackBoxIndices = Enumerable.Range(0, boxes.Count).Where(i => boxes[i].PalletId == stackId)
                .OrderBy(i => boxes[i].Z)
                .ThenBy(i => boxes[i].Y).ThenBy(i => boxes[i].X)
                .ThenBy(i => boxes[i].Length).ThenBy(i => boxes[i].Width)
                .ThenBy(i => boxes[i].Height).ThenBy(i => boxes[i].Orientation).ToArray();
            var stackPlateIndices = Enumerable.Range(0, plates.Count).Where(p => plates[p].Stack == stackId)
                .OrderBy(p => plates[p].Layer.BaseZ).ThenBy(p => plates[p].Layer.Height).ToArray();

            if (collisionMemo != null && !replayOnly)
            {
                var key = string.Join(";", stackBoxIndices.Select(i =>
                    $"{boxes[i].X},{boxes[i].Y},{boxes[i].Z},{boxes[i].Length},{boxes[i].Width},{boxes[i].Height},{boxes[i].Orientation}")) +
                    "#" + string.Join(";", stackPlateIndices.Select(p =>
                        $"{plates[p].Layer.BaseZ},{plates[p].Layer.Height}"));
                var template = collisionMemo.GetOrCreate(key, () =>
                {
                    var templateBlockers = stackBoxIndices.Select(_ => new BigInteger[9]).ToArray();
                    var templatePlates = stackBoxIndices.Select(_ => Enumerable.Range(0, 9)
                        .Select(__ => new bool[stackPlateIndices.Length]).ToArray()).ToArray();
                    long pairChecks = 0;
                    for (var localTarget = 0; localTarget < stackBoxIndices.Length; localTarget++)
                    {
                        var targetIndex = stackBoxIndices[localTarget];
                        var points = Points(boxes[targetIndex], options).ToList();
                        for (var direction = 0; direction < points.Count; direction++)
                        {
                            for (var localObstacle = 0; localObstacle < stackBoxIndices.Length; localObstacle++)
                            {
                                if (localTarget == localObstacle) continue;
                                var obstacleIndex = stackBoxIndices[localObstacle];
                                if (!PathClear(boxes[targetIndex], points[direction], Solid.Box(boxes[obstacleIndex]), options))
                                    templateBlockers[localTarget][direction] |= BigInteger.One << localObstacle;
                                pairChecks++;
                            }
                            for (var localPlate = 0; localPlate < stackPlateIndices.Length; localPlate++)
                            {
                                var plate = plates[stackPlateIndices[localPlate]].Layer;
                                templatePlates[localTarget][direction][localPlate] = !PathClear(boxes[targetIndex],
                                    points[direction], new Solid(0, 0, plate.BaseZ, options.Pallet.Length,
                                        options.Pallet.Width, plate.Height), options, false);
                            }
                        }
                    }
                    return new ApproachStackCollisionTemplate(templateBlockers, templatePlates, pairChecks);
                });
                report.PairChecks += template.PairChecks;
                for (var localTarget = 0; localTarget < stackBoxIndices.Length; localTarget++)
                {
                    var targetIndex = stackBoxIndices[localTarget];
                    for (var direction = 0; direction < candidates[targetIndex].Count; direction++)
                    {
                        var canonicalMask = template.BlockedBy[localTarget][direction];
                        for (var localObstacle = 0; localObstacle < stackBoxIndices.Length; localObstacle++)
                        {
                            if ((canonicalMask & (BigInteger.One << localObstacle)) == BigInteger.Zero) continue;
                            var obstacleIndex = stackBoxIndices[localObstacle];
                            blockedBy[targetIndex][direction] |= BigInteger.One << obstacleIndex;
                            blockingImpact[obstacleIndex]++;
                        }
                        for (var localPlate = 0; localPlate < stackPlateIndices.Length; localPlate++)
                            plateBlocked[targetIndex][direction][stackPlateIndices[localPlate]] =
                                template.PlateBlocked[localTarget][direction][localPlate];
                    }
                }
            }
            else
            {
                foreach (var i in stackBoxIndices)
                for (var direction = 0; direction < candidates[i].Count && !stop(); direction++)
                {
                    foreach (var j in stackBoxIndices)
                    {
                        if (i == j) continue;
                        if (!PathClear(boxes[i], candidates[i][direction], Solid.Box(boxes[j]), options))
                        {
                            blockedBy[i][direction] |= BigInteger.One << j;
                            blockingImpact[j]++;
                        }
                        report.PairChecks++;
                    }
                    foreach (var p in stackPlateIndices)
                    {
                        var plate = plates[p].Layer;
                        plateBlocked[i][direction][p] = !PathClear(boxes[i], candidates[i][direction],
                            new Solid(0, 0, plate.BaseZ, options.Pallet.Length, options.Pallet.Width, plate.Height),
                            options, false);
                    }
                }
            }
        }

        report.DirectionCandidates = candidates.Sum(points => points.Count);
        orderingBlockedBy = blockedBy.Select(directions => directions.ToArray()).ToArray();
        orderingPlateBlocked = plateBlocked.Select(directions => directions
            .Select(blocked => blocked.ToArray()).ToArray()).ToArray();
        for (var i = 0; i < boxes.Count && !stop(); i++)
        {
            var keep = NonDominatedDirections(blockedBy[i], plateBlocked[i]);
            report.DirectionCandidatesEliminated += candidates[i].Count - keep.Length;
            candidates[i] = keep.Select(direction => candidates[i][direction]).ToList();
            blockedBy[i] = keep.Select(direction => blockedBy[i][direction]).ToArray();
            plateBlocked[i] = keep.Select(direction => plateBlocked[i][direction]).ToArray();
        }
        if (!replayOnly)
        {
            // 必要先后关系预检查：若i的所有方向都被j单独阻挡，则i必须先于j。
            // 这是证明式剪枝，不减少可行箱序；结论复用到后续逐段检查。
            for (var i = 0; i < boxes.Count && !stop(); i++)
            for (var j = 0; j < boxes.Count && !stop(); j++)
            {
                if (i == j || boxes[i].PalletId != boxes[j].PalletId) continue;
                var obstacle = BigInteger.One << j;
                var possible = candidates[i].Select((_, d) => d).Any(d => (blockedBy[i][d] & obstacle) == BigInteger.Zero);
                if (!possible && !stop())
                {
                    if (ranks[boxes[i].Sku] > ranks[boxes[j].Sku])
                        return Failure(boxes[i], "固定SKU顺序使全部候选进入方向被前序型号阻挡", boxes[j].PlacementId);
                    prerequisites[j] |= BigInteger.One << i;
                }
            }
            var removed = BigInteger.Zero;
            var removedCount = 0;
            while (removedCount < boxes.Count && !stop())
            {
                var ready = Enumerable.Range(0, boxes.Count).Where(i => (removed & (BigInteger.One << i)) == 0 &&
                    (prerequisites[i] & ~removed) == BigInteger.Zero).ToList();
                if (ready.Count == 0) return Failure(boxes.First(b => (removed & (BigInteger.One << ids[b.PlacementId])) == 0),
                    "进入路径和支撑/托盘先后关系成环");
                foreach (var i in ready) removed |= BigInteger.One << i;
                removedCount += ready.Count;
            }
        }
        if (!(replayOnly ? Replay() : Search()))
        {
            report.Status = stop() ? options.CancellationToken.IsCancellationRequested
                ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached : ApproachStatus.CandidateSearchExhausted;
            if (!replayOnly) foreach (var b in boxes) b.ApproachPoint = null;
            if (report.Conflicts.Count == 0) Failure(boxes.FirstOrDefault() ?? new BoxPlacement(), "支撑/SKU/托盘依赖或路径候选不满足");
            if (stop()) report.Status = options.CancellationToken.IsCancellationRequested ? ApproachStatus.Cancelled : ApproachStatus.TimeLimitReached;
            return report;
        }
        for (var i = 0; i < sequence.Count; i++) boxes[sequence[i]].Sequence = i + 1;
        report.Status = ApproachStatus.Passed;
        report.CheckedCartons = boxes.Count;
        report.Conflicts.Clear();
        return report;
    }

    internal static bool ValidateGeometry(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> order,
        PlannerOptions options, Func<bool> stop, out string reason)
        => LayerGeometryValidator.Validate(stacks, order, options, stop, out reason);

    internal static bool ValidateGeometryReference(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> order,
        PlannerOptions options, Func<bool> stop, out string reason)
    {
        reason = "";
        var rank = order.Select((sku, i) => (sku, i)).ToDictionary(x => x.sku, x => x.i);
        foreach (var stack in stacks)
        foreach (var layer in stack.Layers.Where(l => l.Kind == LayerKind.Cartons))
        foreach (var b in layer.Boxes)
        {
            if (stop()) { reason = "验证中止"; return false; }
            if (!rank.ContainsKey(b.Sku)) { reason = "纸箱型号不在调用顺序中"; return false; }
            var r = TopLayerMerger.Footprint(b);
            if (r.X < 0 || r.Y < 0 || r.Right > options.Pallet.Length || r.Top > options.Pallet.Width ||
                b.Z > options.Pallet.MaxStackHeight || b.Z - b.Height < layer.BaseZ || b.StackLevel < 1)
            { reason = "边界、限高或叠放级别不合法"; return false; }
            if (layer.Boxes.Any(other => other != b && TopLayerMerger.Footprint(other).Intersects(r) &&
                other.Z > b.Z - b.Height && other.Z - other.Height < b.Z))
            { reason = "纸箱实体相交"; return false; }
            var supports = layer.Boxes.Where(other => other != b && other.Z == b.Z - b.Height &&
                TopLayerMerger.Footprint(other).Intersects(r)).ToList();
            if (b.Z - b.Height == layer.BaseZ)
            {
                if (b.StackLevel != 1 || b.SupportedByPlacementIds.Count != 0)
                { reason = "底层支撑引用不合法"; return false; }
                continue;
            }
            if (supports.Count == 0 || TopLayerMerger.CoverageRatio(r, supports) + 1e-12 < options.TopMergeMinSupportRatio ||
                supports.Any(s => !rank.ContainsKey(s.Sku) || !rank.ContainsKey(b.Sku) || rank[s.Sku] > rank[b.Sku]) ||
                b.StackLevel != 1 + supports.Max(s => s.StackLevel) ||
                !new HashSet<string>(supports.Select(s => s.PlacementId)).SetEquals(b.SupportedByPlacementIds))
            { reason = "实际同高支撑、引用或SKU依赖不合法"; return false; }
        }
        return true;
    }
}
