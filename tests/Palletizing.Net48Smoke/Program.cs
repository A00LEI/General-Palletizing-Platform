using System;
using System.Collections.Generic;
using Palletizing.Core;

namespace Palletizing.Net48Smoke
{
    internal static class Program
    {
        private static int Main()
        {
            foreach (var compatibilityInput in new[] { false, true })
            {
            var result = new OrderPlanner(new PlannerOptions
            {
                SearchStrategy = compatibilityInput ? PlannerSearchStrategy.LegacyExplore : PlannerSearchStrategy.Structured,
                TopPlacementPolicy = compatibilityInput ? TopPlacementPolicy.OriginFirst : TopPlacementPolicy.SpaceCompact,
                QualityPolicy = compatibilityInput ? QualityPolicy.Legacy : QualityPolicy.LowFirst,
                ApproachEnabled = !compatibilityInput,
                TopQualityEnabled = !compatibilityInput,
                TopLayerMergeEnabled = !compatibilityInput,
                Gripper = new GripperSpecification { Length = 150, Width = 120, Height = 60, ContactHeight = 50 },
                Pallet = new PalletSpecification { Length = 1100, Width = 1100, MaxStackHeight = 1600, IntermediatePalletHeight = 145 }
            }).Plan(new OrderPlanRequest
            {
                OrderId = "NET48-SMOKE",
                Lines = new List<OrderLine>
                {
                    new OrderLine { Sku = "00101", Quantity = 14, Length = 510, Width = 340, Height = 120, Weight = 2400, UnitsPerTier = 6, CanSupportIntermediatePallet = true }
                }
            });
            Console.WriteLine("Production5.4 legacyFields=" + compatibilityInput + ": " + result.Status + ": " + result.Summary.PlannedCartons);
            if (!result.Success || !result.IsExecutable || !result.Summary.ConservationOk ||
                result.PlanningContext?.Gripper?.Anchor != GripperAnchor.Center ||
                result.PlanningContext?.TopPlacementPolicy != TopPlacementPolicy.SpaceCompact ||
                result.PlanningContext?.SearchStrategy != PlannerSearchStrategy.Structured ||
                result.PlanningContext?.QualityPolicy != QualityPolicy.LowFirst ||
                result.PlanningContext?.FixedPatternPolicy != "StacksThenFixedLayersThenPallets" ||
                result.PlanningContext?.ApproachEnabled != true) return 1;
            }
            return 0;
        }
    }
}
