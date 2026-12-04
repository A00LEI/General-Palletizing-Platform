using System.Collections.Generic;
using System.Linq;

namespace Palletizing.Core;

// Non-owning views of real cartons. Never creates a virtual OrderLine or reallocates inventory.
internal static class ContinuousGeometryRuns
{
    internal static List<List<BoxPlacement>> Create(IEnumerable<BoxPlacement> source, IReadOnlyDictionary<string,int> ranks)
    {
        var runs=new List<List<BoxPlacement>>();
        foreach(var box in source.OrderBy(b=>ranks[b.Sku]).ThenBy(b=>b.Sequence).ThenBy(b=>b.PlacementId,System.StringComparer.Ordinal))
        {
            var last=runs.Count==0?null:runs[runs.Count-1].Last();
            if(last==null || !GeometryTypeKey.From(last).Equals(GeometryTypeKey.From(box)) ||
                last.Sku!=box.Sku && ranks[box.Sku]!=ranks[last.Sku]+1) runs.Add(new List<BoxPlacement>());
            runs[runs.Count-1].Add(box);
        }
        return runs;
    }
    internal static bool IsMixed(IReadOnlyList<BoxPlacement> run) => run.Count>1 && run[0].Sku!=run[run.Count-1].Sku;
    internal static string RankGaps(IEnumerable<BoxPlacement> source,IReadOnlyDictionary<string,int> ranks)
    {
        var values=source.Select(b=>ranks[b.Sku]).Distinct().OrderBy(x=>x).ToList();
        return string.Join(",",values.Skip(1).Select((v,i)=>v-values[i]));
    }
}
