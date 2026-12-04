using System;
using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

internal static class SupportPillars
{
    // Input MUST be an actual contiguous prefix of the real SKU stream, not pooled inventory.
    internal static LayerPacker? TryPack(PalletSpecification pallet, int gap, IReadOnlyList<BoxToken> selected,
        bool allowMixed, Func<bool> stop)
    {
        if(selected.Count<4 || stop()) return null;
        var height=selected.Max(t=>t.Line.Height);
        var last=selected[selected.Count-1].Line;
        var old=selected.Where(t=>t.Line.Sku==last.Sku).Take(4).ToList();
        if(old.Count==4 && last.Height==height && last.CanSupportIntermediatePallet)
        {
            var packed=Pack(old); if(packed!=null) return packed;
        }
        if(!allowMixed) return null;
        // Scan real-prefix windows, not arbitrary n-choose-4 carton selections.
        foreach(var group in selected.Where(t=>t.Line.Height==height && t.Line.CanSupportIntermediatePallet)
            .GroupBy(t=>GeometryTypeKey.From(t.Line)).Reverse())
        {
            var pool=group.ToList();
            if(pool.Count<4 || pool.Select(t=>t.Line.Sku).Distinct().Count()<2) continue;
            var signatures=new HashSet<string>(StringComparer.Ordinal);
            for(var start=pool.Count-4;start>=0;start--)
            {
                if(stop()) return null;
                var four=pool.Skip(start).Take(4).ToList();
                if(four.Select(t=>t.Line.Sku).Distinct().Count()<2) continue;
                var key=string.Join("|",four.Select(t=>t.Line.Sku.Length+":"+t.Line.Sku));
                if(!signatures.Add(key)) continue;
                var packed=Pack(four); if(packed!=null) return packed;
            }
        }
        return null;

        LayerPacker? Pack(List<BoxToken> pillars)
        {
            if(stop()) return null;
            var packer=new LayerPacker(pallet.Length,pallet.Width,gap);
            if(!packer.TryPlacePillars(pillars)) return null;
            foreach(var token in selected)
            { if(stop()) return null; if(!pillars.Contains(token) && !packer.TryPlace(token)) return null; }
            return packer;
        }
    }

    internal static bool HasMixedOpportunity(IReadOnlyList<OrderLine> lines, IReadOnlyDictionary<string,int> quantities) =>
        lines.Where(l=>l.CanSupportIntermediatePallet && quantities[l.Sku]>0)
            .GroupBy(GeometryTypeKey.From).Any(g=>g.Count()>1 && g.Sum(l=>(long)quantities[l.Sku])>=4);

    internal static bool Valid(LayerPlan layer, PalletSpecification pallet, IReadOnlyDictionary<string,bool> allowed)
    {
        var top=layer.BaseZ+layer.Height;
        if(layer.Kind!=LayerKind.Cartons || layer.IsTopMerged || layer.Boxes.Count==0) return false;
        if(layer.FullLayerSupport)
            return layer.IsFixedPattern && layer.Boxes.All(b=>b.Z==top && allowed.TryGetValue(b.Sku,out var ok) && ok);
        var four=layer.Boxes.Where(b=>b.SupportColumn).ToList();
        if(four.Count!=4 || four.Select(GeometryTypeKey.From).Distinct().Count()!=1 ||
            four.Any(b=>b.Z!=top || b.Z-b.Height!=layer.BaseZ || !allowed.TryGetValue(b.Sku,out var ok) || !ok)) return false;
        foreach(var corner in new[]{(0,0),(pallet.Length,0),(pallet.Length,pallet.Width),(0,pallet.Width)})
            if(!four.Any(b=>{var r=TopLayerMerger.Footprint(b);return
                (corner.Item1==0?r.X==0:r.Right==pallet.Length) && (corner.Item2==0?r.Y==0:r.Top==pallet.Width);})) return false;
        return true;
    }
}
