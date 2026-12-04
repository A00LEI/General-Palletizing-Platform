using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

// An explicit lexicographic objective, not a weighted bonus. Read actual layers after every transformation.
internal readonly struct FixedRetention : IEquatable<FixedRetention>
{
    internal readonly int Layers, Cartons;
    internal FixedRetention(int layers, int cartons) { Layers=layers; Cartons=cartons; }
    internal static FixedRetention Measure(IEnumerable<ArhatStackPlan> stacks)
    {
        var layers=0; var cartons=0;
        foreach(var layer in stacks.SelectMany(s=>s.Layers))
            if(layer.Kind==LayerKind.Cartons && layer.IsFixedPattern && !layer.IsTopMerged)
            { layers++; cartons+=layer.Boxes.Count; }
        return new FixedRetention(layers,cartons);
    }
    // Negative means left is preferred.
    internal int CompareTo(FixedRetention other)
    { var c=other.Layers.CompareTo(Layers); return c!=0?c:other.Cartons.CompareTo(Cartons); }
    public bool Equals(FixedRetention other)=>Layers==other.Layers && Cartons==other.Cartons;
    public override bool Equals(object? obj)=>obj is FixedRetention other && Equals(other);
    public override int GetHashCode()=>Layers*397^Cartons;
    public override string ToString()=>Layers+","+Cartons;
}

internal static class FixedPatternPolicy
{
    internal sealed class Block
    {
        internal int Start,Count;
        internal List<BoxToken> Tokens=null!;
        internal string Id=>"FB-"+(Start+1).ToString("D6");
    }
    // Reservations are computed before enabling/disabling any fallback. Their identities do not
    // shift when a different block is released. A block may span adjacent equal-geometry SKUs only.
    internal static List<Block> Reservations(IReadOnlyList<BoxToken> tokens,ISet<string> fallbacks,Func<bool> stop)
    {
        var result=new List<Block>();
        for(var start=0;start<tokens.Count;)
        {
            if(stop()) return result;
            var line=tokens[start].Line; var end=start+1;
            while(end<tokens.Count && Same(line,tokens[end].Line)) end++;
            if(LayerPacker.HasFixedPattern(line.UnitsPerTier) && !fallbacks.Contains(line.Sku))
                for(var i=start;i+line.UnitsPerTier<=end;i+=line.UnitsPerTier)
                {
                    if(stop()) return result;
                    var slice=tokens.Skip(i).Take(line.UnitsPerTier).ToList();
                    if(slice.Any(t=>fallbacks.Contains(t.Line.Sku))) continue;
                    result.Add(new Block{Start=i,Count=line.UnitsPerTier,Tokens=slice});
                }
            start=end;
        }
        return result;
    }
    internal static bool Same(OrderLine a,OrderLine b)=>a.Length==b.Length && a.Width==b.Width &&
        a.Height==b.Height && a.UnitsPerTier==b.UnitsPerTier;
    internal static List<BoxToken> Tokens(IEnumerable<OrderLine> order,IReadOnlyDictionary<string,int> quantities)=>
        order.SelectMany(l=>Enumerable.Range(0,quantities[l.Sku]).Select(i=>new BoxToken(l,i))).ToList();
    internal static bool CanMergeTop(ArhatStackPlan stack)
    {
        var n=stack.Layers.Count;
        return n>=3 && stack.Layers[n-2].Kind==LayerKind.IntermediatePallet &&
            !stack.Layers[n-1].IsTopMerged && !stack.Layers[n-3].IsTopMerged &&
            !stack.Layers[n-1].IsFixedPattern && !stack.Layers[n-3].IsFixedPattern;
    }
    // Ignoring SKU adjacency can only overestimate retention. This is an upper bound, not a promise.
    internal static FixedRetention UpperBound(IReadOnlyList<OrderLine> lines,IReadOnlyDictionary<string,int> quantities,ISet<string> fallbacks)
    {
        var layers=0; var cartons=0;
        foreach(var g in lines.Where(l=>LayerPacker.HasFixedPattern(l.UnitsPerTier)&&!fallbacks.Contains(l.Sku))
            .GroupBy(l=>(l.Length,l.Width,l.Height,l.UnitsPerTier)))
        { var n=(int)(g.Sum(l=>(long)quantities[l.Sku])/g.Key.UnitsPerTier); layers+=n; cartons+=n*g.Key.UnitsPerTier; }
        return new FixedRetention(layers,cartons);
    }
    internal static bool Validate(IReadOnlyList<ArhatStackPlan> stacks,IReadOnlyList<OrderLine> lines,
        PalletSpecification pallet,Func<bool> stop)
    {
        var bySku=lines.ToDictionary(l=>l.Sku); var ids=new HashSet<string>(StringComparer.Ordinal);
        foreach(var layer in stacks.SelectMany(s=>s.Layers).Where(l=>l.IsFixedPattern))
        {
            if(stop() || layer.Kind!=LayerKind.Cartons || layer.IsTopMerged || layer.Boxes.Count==0) return false;
            var first=bySku[layer.Boxes[0].Sku];
            if(layer.Boxes.Count!=first.UnitsPerTier || layer.Boxes.Any(b=>!Same(first,bySku[b.Sku]) ||
                b.StackLevel!=1 || b.Z-b.Height!=layer.BaseZ || b.Z!=layer.BaseZ+layer.Height)) return false;
            if(layer.FixedPatternBlockId!=null && !ids.Add(layer.FixedPatternBlockId)) return false;
            var actual=string.Join("|",layer.Boxes.Select(b=>$"{b.X},{b.Y},{b.Length},{b.Width},{b.Orientation}").OrderBy(s=>s,StringComparer.Ordinal));
            bool matched=false;
            // Moving a whole layer to a different stack need not change its already certified alternation.
            foreach(var parity in new[]{0,1})
            {
                var packer=new LayerPacker(pallet.Length,pallet.Width);
                var tokens=Enumerable.Range(0,first.UnitsPerTier).Select(i=>new BoxToken(first,i)).ToList();
                if(!packer.TryPlaceFixed(tokens,parity)) continue;
                var expected=string.Join("|",packer.Placed.Select(p=>$"{p.Rect.X+p.Rect.Width/2},{p.Rect.Y+p.Rect.Height/2},{p.Rect.Width},{p.Rect.Height},{p.Orientation+1}").OrderBy(s=>s,StringComparer.Ordinal));
                if(actual==expected){matched=true;break;}
            }
            if(!matched) return false;
        }
        return true;
    }
}

public sealed partial class OrderPlanner
{
    private static void DescribeFixedRetention(OrderPlanResult result,CandidatePlan? best,List<OrderLine> lines,ISet<string> fallbacks)
    {
        var quantities=result.Allocations.ToDictionary(a=>a.Sku,a=>a.ArhatQuantity);
        var upper=FixedPatternPolicy.UpperBound(lines,quantities,fallbacks);
        var d=result.Search; d.FixedLayerUpperBound=upper.Layers; d.FixedCartonUpperBound=upper.Cartons;
        if(best==null)return;
        var retained=FixedRetention.Measure(best.Stacks);
        d.RetainedFixedLayerCount=retained.Layers;d.RetainedFixedCartonCount=retained.Cartons;
        d.FixedRetentionOptimalityProven=retained.Equals(upper);
        var kept=new HashSet<string>(best.Stacks.SelectMany(s=>s.Layers).Where(l=>l.IsFixedPattern && l.FixedPatternBlockId!=null)
            .Select(l=>l.FixedPatternBlockId!),StringComparer.Ordinal);
        foreach(var b in FixedPatternPolicy.Reservations(FixedPatternPolicy.Tokens(best.Order,quantities),fallbacks,()=>false))
            d.FixedBlockDecisions.Add(new FixedBlockDecision{BlockId=b.Id,Cartons=b.Count,Skus=b.Tokens.Select(t=>t.Line.Sku).Distinct().ToList(),
                Retained=kept.Contains(b.Id),Reason=kept.Contains(b.Id)?"Retained":d.Truncated?"SearchInterrupted":"NotRetainedInSelectedPlan"});
        if(d.FixedBlockDecisions.Any(b=>!b.Retained))
            result.Warnings.Add(new PlanIssue{Code="FixedPatternNotRetained",Message=d.Truncated?
                "搜索中断：当前快照未保留全部固定整层机会，不能据此认定固定方案不可行。":
                "当前有限搜索按总垛数、固定整层保留、托盘数选择方案；部分预留机会未获选，详见search.fixedBlockDecisions。未获选不等于固定方案数学上不可行。"});
    }
    // Bound comparisons must use the same objective as final selection. A top transformation
    // cannot change retention: both participating panels are nonfixed and all other layers are immutable.
    internal static int CompareBound(int stacks,FixedRetention retention,int pallets,CandidatePlan other)
    {
        var c=stacks.CompareTo(other.Stacks.Count); if(c!=0)return c;
        c=retention.CompareTo(FixedRetention.Measure(other.Stacks));
        return c!=0?c:pallets.CompareTo(CandidatePhysicalPallets(other));
    }
    private static bool SameRetention(CandidatePlan a,CandidatePlan b)=>FixedRetention.Measure(a.Stacks).Equals(FixedRetention.Measure(b.Stacks));
}
