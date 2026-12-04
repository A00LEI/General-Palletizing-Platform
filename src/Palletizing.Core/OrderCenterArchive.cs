using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

// Priority metadata only, never an executable solution or a proof used to prune a candidate.
// No retained carton geometry. Each order keeps quality, low-height and optimistic-top representatives.
internal sealed class OrderCenterArchive
{
    internal sealed class Center
    {
        internal List<OrderLine> Order=null!;
        internal string Key="";
        internal int Stacks,Pallets,Height,PotentialPallets,PotentialHeight;
        internal FixedRetention Retention;
        internal LayoutQuality Quality=null!;
    }
    private sealed class Entry { internal Center Quality=null!,Low=null!,Potential=null!; }
    private readonly Dictionary<string,Entry> entries=new Dictionary<string,Entry>(StringComparer.Ordinal);
    private readonly HashSet<string> expanded=new HashSet<string>(StringComparer.Ordinal);
    private readonly string[] firstSkus;
    private int nextFirst;
    private readonly QualityPolicy policy;
    internal OrderCenterArchive(IEnumerable<string> skus, QualityPolicy policy = QualityPolicy.Legacy)
    {firstSkus=skus.Distinct().OrderBy(s=>s,StringComparer.Ordinal).ToArray();this.policy=policy;}
    internal int Count=>entries.Count;
    // A snapshot, not Take(): selection never changes when later neighborhood candidates arrive.
    internal List<Center> FreezeByFirstSku(Func<bool>? stop = null)
    {
        var selected = new List<Center>();
        var keys = new HashSet<string>(StringComparer.Ordinal);
        foreach (var first in firstSkus)
        for (var mode = 0; mode < 3; mode++)
        {
            Center? best = null;
            foreach (var entry in entries.Values)
            {
                if (stop?.Invoke() == true) return selected;
                var c = mode == 0 ? entry.Quality : mode == 1 ? entry.Low : entry.Potential;
                if (c.Order[0].Sku == first && (best == null || Compare(c, best, mode) < 0)) best = c;
            }
            if (best != null && keys.Add(best.Key)) selected.Add(best);
        }
        return selected;
    }
    internal void Observe(OrderPlanner.CandidatePlan candidate,Func<bool>? stop=null)
    {
        if(candidate.Order.Count==0)return;
        var c=new Center{Order=candidate.Order,Key=string.Join("\u001f",candidate.Order.Select(l=>l.Sku)),
            Stacks=candidate.Stacks.Count,Height=candidate.Quality.Height,Quality=candidate.Quality,Retention=FixedRetention.Measure(candidate.Stacks)};
        foreach(var stack in candidate.Stacks)
        {
            if(stop?.Invoke()==true)return;
            c.Pallets+=1+stack.Layers.Count(l=>l.Kind==LayerKind.IntermediatePallet);
            var n=stack.Layers.Count;
            var eligible=FixedPatternPolicy.CanMergeTop(stack);
            if(eligible)c.PotentialPallets--; // optimistic one original-top-pair saving, used ONLY for ordering.
            for(var i=0;i<n;i++)foreach(var b in stack.Layers[i].Boxes)
                c.PotentialHeight=Math.Max(c.PotentialHeight,eligible&&i>=n-3?stack.Layers[n-3].BaseZ+b.Height:b.Z);
        }
        c.PotentialPallets+=c.Pallets;
        if(!entries.TryGetValue(c.Key,out var e)){entries[c.Key]=new Entry{Quality=c,Low=c,Potential=c};return;}
        if(Compare(c,e.Quality,0)<0)e.Quality=c;
        if(Compare(c,e.Low,1)<0)e.Low=c;
        if(Compare(c,e.Potential,2)<0)e.Potential=c;
    }
    private int Compare(Center a,Center b,int mode)
    {
        var c=a.Stacks.CompareTo(b.Stacks);if(c!=0)return c;
        c=a.Retention.CompareTo(b.Retention);if(c!=0)return c;
        c=(mode==2?a.PotentialPallets:a.Pallets).CompareTo(mode==2?b.PotentialPallets:b.Pallets);if(c!=0)return c;
        if(mode!=0){c=(mode==2?a.PotentialHeight:a.Height).CompareTo(mode==2?b.PotentialHeight:b.Height);if(c!=0)return c;}
        c=LayoutScoring.Compare(a.Quality,b.Quality,policy);return c!=0?c:StringComparer.Ordinal.Compare(a.Key,b.Key);
    }
    internal Center? Take(int mode,Func<bool>? stop=null)
    {
        Center? Best(string? first)
        {
            Center? best=null;
            foreach(var pair in entries)
            {
                if(stop?.Invoke()==true)return null;
                if(expanded.Contains(pair.Key))continue;
                var e=pair.Value;var c=mode==0?e.Quality:mode==1?e.Low:e.Potential;
                if(first!=null&&c.Order[0].Sku!=first)continue;
                if(best==null||Compare(c,best,mode)<0)best=c;
            }
            return best;
        }
        Center? selected=null;
        if(mode==2)
        {
            for(var i=0;i<firstSkus.Length;i++)
            {if(stop?.Invoke()==true)return null;selected=Best(firstSkus[nextFirst++%firstSkus.Length]);if(selected!=null)break;}
        }
        else selected=Best(null);
        if(stop?.Invoke()==true)return null;
        if(selected!=null)expanded.Add(selected.Key);
        return selected;
    }
}
