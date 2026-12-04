using System;
using System.Collections.Generic;
using System.Linq;
namespace Palletizing.Core;
internal static partial class LayoutScoring
{
    internal static IEnumerable<List<BoxPlacement>?> CompactSteps(List<BoxPlacement> initial, PalletSpecification pallet,
        Func<List<BoxPlacement>, bool> validate, Func<bool> stop, QualityPolicy policy = QualityPolicy.Legacy,
        bool rejectSolidIntersections = false)
    {
        var best = initial;
        var groups = new List<HashSet<string>>();
        foreach (var b in initial)
        {
            if (stop()) yield break;
            var connected = groups.Where(g => g.Contains(b.PlacementId) || b.SupportedByPlacementIds.Any(g.Contains)).ToList();
            var merged = new HashSet<string>(b.SupportedByPlacementIds) { b.PlacementId };
            foreach (var g in connected) { merged.UnionWith(g); groups.Remove(g); }
            groups.Add(merged);
        }
        foreach (var group in groups)
        {
            if (stop()) break;
            var frame = Frame(best.Where(b => group.Contains(b.PlacementId)));
            var rest = best.Where(b => !group.Contains(b.PlacementId)).ToList();
            var dxs = new HashSet<int> { 0, -frame.X, pallet.Length - frame.Right };
            var dys = new HashSet<int> { 0, -frame.Y, pallet.Width - frame.Top };
            foreach (var other in rest)
            {
                var r = TopLayerMerger.Footprint(other);
                dxs.Add(r.X - frame.X); dxs.Add(r.Right - frame.Right);
                dxs.Add(r.Right - frame.X); dxs.Add(r.X - frame.Right);
                dys.Add(r.Y - frame.Y); dys.Add(r.Top - frame.Top);
                dys.Add(r.Top - frame.Y); dys.Add(r.Y - frame.Top);
            }
            var original = best;
            var moving = original.Where(b => group.Contains(b.PlacementId)).ToArray();
            var probe = rejectSolidIntersections ? new TranslationScoreProbe(original, group) : null;
            var score = Measure(best);
            foreach (var dx in dxs.OrderBy(x => x))
            foreach (var dy in dys.OrderBy(y => y))
            {
                if (stop()) yield break;
                yield return null;
                if (dx == 0 && dy == 0 || frame.X + dx < 0 || frame.Right + dx > pallet.Length ||
                    frame.Y + dy < 0 || frame.Top + dy > pallet.Width) continue;
                if (rejectSolidIntersections)
                {
                    var intersects = false;
                    foreach (var a in moving)
                    {
                        var r = TopLayerMerger.Footprint(a);
                        var shifted = new Rect2(r.X + dx, r.Y + dy, r.Width, r.Height);
                        foreach (var b in rest)
                            if (a.Z - a.Height < b.Z && b.Z - b.Height < a.Z && shifted.Intersects(TopLayerMerger.Footprint(b)))
                            { intersects = true; break; }
                        if (intersects) break;
                    }
                    // Exact hard-invalid rejection before carton cloning and expensive scoring.
                    // Remaining trials still receive full support/path validation below.
                    if (intersects) continue;
                    if (!probe!.MayImprove(dx, dy, score)) continue;
                }
                var trial = original.Select(TopLayerMerger.CloneBox).ToList();
                foreach (var b in trial.Where(b => group.Contains(b.PlacementId))) { b.X += dx; b.Y += dy; }
                var trialScore = Measure(trial);
                if (Compare(trialScore, score, policy) >= 0 || !validate(trial)) continue;
                best = trial; score = trialScore;
            }
        }
        yield return best;
    }
}
