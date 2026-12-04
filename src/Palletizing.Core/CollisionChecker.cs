using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal static class CollisionChecker
{
    public static CollisionReport Check(IEnumerable<BoxPlacement> placements, GripperSpecification gripper,
        Func<bool>? shouldStop = null)
    {
        var report = new CollisionReport { Enabled = true, Valid = true };
        var placed = new List<BoxPlacement>();

        foreach (var target in placements.OrderBy(p => p.Sequence))
        {
            if (shouldStop?.Invoke() == true) return report;
            var envelope = GripperGeometry.At(target, gripper);
            var left = envelope.X;
            var right = left + envelope.Length;
            var bottom = envelope.Y;
            var top = bottom + envelope.Width;
            var targetTop = target.Z;
            var targetBottomZ = target.Z - target.Height;

            foreach (var obstacle in placed.Where(p => p.PalletId == target.PalletId &&
                         (p.LayerIndex == target.LayerIndex || p.StackLevel > 1 || target.StackLevel > 1)))
            {
                if (shouldStop?.Invoke() == true) return report;
                if (target.SupportedByPlacementIds.Contains(obstacle.PlacementId)) continue;
                var obstacleLeft = obstacle.X - obstacle.Length / 2;
                var obstacleRight = obstacle.X + obstacle.Length / 2;
                var obstacleBottom = obstacle.Y - obstacle.Width / 2;
                var obstacleTopY = obstacle.Y + obstacle.Width / 2;
                var xyOverlap = left < obstacleRight && right > obstacleLeft &&
                                bottom < obstacleTopY && top > obstacleBottom;
                var obstacleTop = obstacle.Z;
                var clearanceHeight = obstacle.StackLevel > 1 || target.StackLevel > 1 ? targetBottomZ : targetTop;
                if (!xyOverlap || obstacleTop + gripper.ClearanceZ <= clearanceHeight) continue;

                report.Valid = false;
                report.Conflicts.Add(new CollisionConflict
                {
                    Reason = PathConflictReason.GripperSweep,
                    PlacementId = target.PlacementId,
                    ObstaclePlacementId = obstacle.PlacementId,
                    PalletId = target.PalletId,
                    LayerIndex = target.LayerIndex,
                    Message = $"夹具下降包围盒与已放置纸箱 {obstacle.PlacementId} 相交"
                });
            }
            placed.Add(target);
        }
        return report;
    }
}
