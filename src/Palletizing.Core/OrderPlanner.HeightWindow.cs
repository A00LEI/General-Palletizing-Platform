using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    // Same selection operations as the original Accept block; separated to audit the moving height window.
    internal static CandidatePlan SelectHeightWindow(List<CandidatePlan> frontier, CandidatePlan candidate, int allowance,
        QualityPolicy policy = QualityPolicy.Legacy)
    {
        if(frontier.Count>0)
        {
            var cost=CompareCost(candidate,frontier[0]);
            if(cost>0) return frontier.OrderBy(c=>c.Quality,Comparer<LayoutQuality>.Create((a,b)=>LayoutScoring.Compare(a,b,policy))).First();
            if(cost<0) frontier.Clear();
        }
        frontier.Add(candidate);
        var minimum = frontier.Min(c => c.Quality.Height);
        frontier.RemoveAll(c => c.Quality.Height > minimum + allowance);
        var best = frontier.OrderBy(c => c.Quality, Comparer<LayoutQuality>.Create((a,b) => LayoutScoring.Compare(a,b,policy)))
            .ThenBy(c => OrderKey(c.Order), StringComparer.Ordinal).First();
        best.Quality.MinimumFeasibleHeight = minimum;
        foreach (var group in frontier.GroupBy(c => c.Quality.Height).ToList())
        {
            var winner = group.OrderBy(c => c.Quality, Comparer<LayoutQuality>.Create((a,b) => LayoutScoring.Compare(a,b,policy))).First();
            frontier.RemoveAll(c => c.Quality.Height == group.Key && c != winner);
        }
        return best;
    }
    private static void ObserveHeight(SearchDiagnostics diagnostics, CandidatePlan candidate, long elapsed)
    {
        var stacks = candidate.Stacks.Count; var pallets = CandidatePhysicalPallets(candidate);
        var retained=FixedRetention.Measure(candidate.Stacks);
        var group = diagnostics.FeasibleHeightGroups.Find(g => g.ArhatStackCount == stacks && g.ArhatPhysicalPalletCount == pallets &&
            g.FixedLayerCount==retained.Layers && g.FixedCartonCount==retained.Cartons);
        if (group == null)
        {
            group = new FeasibleHeightGroup { ArhatStackCount = stacks, ArhatPhysicalPalletCount = pallets,
                FixedLayerCount=retained.Layers,FixedCartonCount=retained.Cartons,
                MinimumHeight = candidate.Quality.Height, MinimumFoundMilliseconds = elapsed };
            diagnostics.FeasibleHeightGroups.Add(group);
        }
        group.Candidates++;
        if (candidate.Quality.Height < group.MinimumHeight)
        { group.MinimumHeight = candidate.Quality.Height; group.MinimumFoundMilliseconds = elapsed; }
    }
}
