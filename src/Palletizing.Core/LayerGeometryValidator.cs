using System;
using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>Original geometry rules/error order, with one footprint per carton and a reused support buffer.</summary>
internal static class LayerGeometryValidator
{
    internal static bool Validate(IReadOnlyList<ArhatStackPlan> stacks, IReadOnlyList<string> order,
        PlannerOptions options, Func<bool> stop, out string reason)
    {
        reason = "";
        var ranks = new Dictionary<string, int>();
        for (var i = 0; i < order.Count; i++) ranks.Add(order[i], i);
        foreach (var stack in stacks)
        foreach (var layer in stack.Layers)
        {
            if (layer.Kind != LayerKind.Cartons) continue;
            var boxes = layer.Boxes; var footprints = new Rect2[boxes.Count];
            for (var i = 0; i < boxes.Count; i++) footprints[i] = TopLayerMerger.Footprint(boxes[i]);
            var supports = new List<BoxPlacement>();
            for (var i = 0; i < boxes.Count; i++)
            {
                var b = boxes[i]; var r = footprints[i];
                if (stop()) { reason = "验证中止"; return false; }
                if (!ranks.ContainsKey(b.Sku)) { reason = "纸箱型号不在调用顺序中"; return false; }
                if (r.X < 0 || r.Y < 0 || r.Right > options.Pallet.Length || r.Top > options.Pallet.Width ||
                    b.Z > options.Pallet.MaxStackHeight || b.Z - b.Height < layer.BaseZ || b.StackLevel < 1)
                { reason = "边界、限高或叠放级别不合法"; return false; }
                supports.Clear();
                for (var j = 0; j < boxes.Count; j++)
                {
                    var other = boxes[j];
                    if (ReferenceEquals(other, b) || !footprints[j].Intersects(r)) continue;
                    if (other.Z > b.Z - b.Height && other.Z - other.Height < b.Z)
                    { reason = "纸箱实体相交"; return false; }
                    if (other.Z == b.Z - b.Height) supports.Add(other);
                }
                if (b.Z - b.Height == layer.BaseZ)
                {
                    if (b.StackLevel != 1 || b.SupportedByPlacementIds.Count != 0)
                    { reason = "底层支撑引用不合法"; return false; }
                    continue;
                }
                var valid = supports.Count != 0 && !(TopLayerMerger.CoverageRatio(r, supports) + 1e-12 < options.TopMergeMinSupportRatio);
                var level = int.MinValue;
                foreach (var s in supports)
                {
                    if (!ranks.TryGetValue(s.Sku, out var rank) || rank > ranks[b.Sku]) valid = false;
                    level = Math.Max(level, s.StackLevel);
                }
                if (!valid || b.StackLevel != level + 1 || !new HashSet<string>(SupportIds(supports)).SetEquals(b.SupportedByPlacementIds))
                { reason = "实际同高支撑、引用或SKU依赖不合法"; return false; }
            }
        }
        return true;
    }
    private static IEnumerable<string> SupportIds(List<BoxPlacement> boxes)
    { foreach (var b in boxes) yield return b.PlacementId; }
}
