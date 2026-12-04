using Palletizing.Core;

namespace Palletizing.Testing;

/// <summary>Local quality review, not a safety certificate or a weighted production objective.</summary>
public sealed record QualityMetrics(int Stacks, int PhysicalPallets, int MaximumHeight,
    double EnvelopeUtilization, double CartonSpaceUtilization, double LowerHalfOccupancy,
    double MaterialMeanHeight, double MaterialRms, double SlabVoidRatio,
    double MaximumIsolation, double MinimumSupportRatio, int MaximumStackLevel)
{
    public int RetainedFixedLayers { get; init; }
    public int RetainedFixedCartons { get; init; }
}

public sealed record QualityMetricChange(string Metric, string Unit, string Preference,
    double Baseline, double Candidate, string Change);

public sealed record QualityReview(string Verdict, bool SameCost, bool WithinHardHeight,
    bool Historical25mmWindow, QualityMetrics Baseline, QualityMetrics Candidate,
    IReadOnlyList<QualityMetricChange> Metrics, string Note);

public static class QualityComparison
{
    public static QualityMetrics Measure(OrderPlanResult result, PalletSpecification pallet)
    {
        if (pallet.Length <= 0 || pallet.Width <= 0 || pallet.MaxStackHeight <= 0)
            throw new ArgumentException("质量比较需要该结果实际使用的托盘配置");
        var boxes = result.ArhatStacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes).ToList();
        var area = (double)pallet.Length * pallet.Width;
        double volume = 0, moment = 0, square = 0, lower = 0, envelope = 0, net = 0;
        var split = pallet.MaxStackHeight / 2.0;
        foreach (var b in boxes)
        {
            var v = (double)b.Length * b.Width * b.Height; var bottom = (double)b.Z - b.Height;
            volume += v; moment += v * (bottom + b.Z) / 2;
            square += v * (bottom * bottom + bottom * b.Z + (double)b.Z * b.Z) / 3;
            lower += (double)b.Length * b.Width * Math.Max(0, Math.Min(b.Z, split) - Math.Max(0, bottom));
        }
        foreach (var s in result.ArhatStacks)
        {
            var height = s.Layers.SelectMany(l => l.Boxes).Select(b => b.Z).DefaultIfEmpty(0).Max();
            envelope += area * height;
            net += area * Math.Max(0, height - s.Layers.Where(l => l.Kind == LayerKind.IntermediatePallet).Sum(l => l.Height));
        }
        var q = result.Quality;
        return new(result.ArhatStacks.Count, result.Summary.PhysicalPalletCount,
            boxes.Select(b => b.Z).DefaultIfEmpty(0).Max(), envelope == 0 ? 0 : volume / envelope,
            net == 0 ? 0 : volume / net, result.ArhatStacks.Count == 0 ? 0 : lower / (area * split * result.ArhatStacks.Count),
            volume == 0 ? 0 : moment / volume, volume == 0 ? 0 : Math.Sqrt(square / volume),
            q.SlabVoidRatio, q.MaximumIsolation, q.MinimumSupportRatio, boxes.Select(b => b.StackLevel).DefaultIfEmpty(0).Max())
        {
            RetainedFixedLayers = result.ArhatStacks.SelectMany(s => s.Layers).Count(l => l.Kind == LayerKind.Cartons && l.IsFixedPattern && !l.IsTopMerged),
            RetainedFixedCartons = result.ArhatStacks.SelectMany(s => s.Layers).Where(l => l.Kind == LayerKind.Cartons && l.IsFixedPattern && !l.IsTopMerged).Sum(l => l.Boxes.Count)
        };
    }

    public static QualityReview Compare(OrderPlanResult candidate, PalletSpecification candidatePallet,
        OrderPlanResult baseline, PalletSpecification baselinePallet)
    {
        if (candidatePallet.Length != baselinePallet.Length || candidatePallet.Width != baselinePallet.Width ||
            candidatePallet.MaxStackHeight != baselinePallet.MaxStackHeight ||
            candidatePallet.IntermediatePalletHeight != baselinePallet.IntermediatePalletHeight)
            throw new ArgumentException("托盘配置不同，不能直接比较占用率或低处填充");
        string Inventory(OrderPlanResult r) => string.Join(";", r.ArhatStacks.SelectMany(s => s.Layers).SelectMany(l => l.Boxes)
            .Select(b => $"{b.Sku.Length}:{b.Sku},{Math.Min(b.Length,b.Width)},{Math.Max(b.Length,b.Width)},{b.Height}")
            .GroupBy(x => x).OrderBy(g => g.Key, StringComparer.Ordinal).Select(g => g.Key + ":" + g.Count()));
        if (Inventory(candidate) != Inventory(baseline)) throw new ArgumentException("叠罗汉物料不同，应先核对工位分配，不能直接作同物料质量对照");
        var a = Measure(candidate, candidatePallet); var b = Measure(baseline, baselinePallet);
        var metrics = new List<QualityMetricChange>();
        void Add(string key, string unit, double oldValue, double newValue, bool larger)
        {
            var delta = newValue - oldValue;
            var change = Math.Abs(delta) <= 1e-9 ? "Equivalent" : (larger ? delta > 0 : delta < 0) ? "Better" : "Worse";
            metrics.Add(new(key, unit, larger ? "Higher" : "Lower", oldValue, newValue, change));
        }
        Add("MaximumHeight", "mm", b.MaximumHeight, a.MaximumHeight, false);
        Add("EnvelopeUtilization", "ratio", b.EnvelopeUtilization, a.EnvelopeUtilization, true);
        Add("CartonSpaceUtilization", "ratio", b.CartonSpaceUtilization, a.CartonSpaceUtilization, true);
        Add("LowerHalfOccupancy", "ratio", b.LowerHalfOccupancy, a.LowerHalfOccupancy, true);
        Add("MaterialMeanHeight", "mm", b.MaterialMeanHeight, a.MaterialMeanHeight, false);
        Add("MaterialRms", "mm", b.MaterialRms, a.MaterialRms, false);
        Add("SlabVoidRatio", "ratio", b.SlabVoidRatio, a.SlabVoidRatio, false);
        Add("MaximumIsolation", "mm", b.MaximumIsolation, a.MaximumIsolation, false);
        Add("MinimumSupportRatio", "ratio", b.MinimumSupportRatio, a.MinimumSupportRatio, true);
        var better = metrics.Any(m => m.Change == "Better"); var worse = metrics.Any(m => m.Change == "Worse");
        var sameCost = a.Stacks == b.Stacks && a.RetainedFixedLayers == b.RetainedFixedLayers &&
            a.RetainedFixedCartons == b.RetainedFixedCartons && a.PhysicalPallets == b.PhysicalPallets;
        var verdict = !sameCost ? "DifferentCostReviewPrimaryFirst" : better && worse ? "TradeOffNeedsReview" :
            worse ? "BaselineDominates" : better ? "CandidateDominates" : "Equivalent";
        var hardHeight = a.MaximumHeight <= candidatePallet.MaxStackHeight;
        if (!candidate.IsExecutable || candidate.Approach.Status != ApproachStatus.Passed || !hardHeight)
            verdict = "NotExecutableOrHardLimitFailed";
        return new(verdict, sameCost, hardHeight,
            a.MaximumHeight <= (baseline.Quality.MinimumFeasibleHeight > 0 ? baseline.Quality.MinimumFeasibleHeight : b.MaximumHeight) + 25,
            b, a, metrics,
            "Primary comparison: stacks ASC, actual retained fixed layers DESC, fixed cartons DESC, physical pallets ASC. " +
            "No weighted total: correlated metrics are not added. Mixed improvements require review, not automatic acceptance. " +
            "Historical +25mm is informational here; the planner's internal height window is unchanged. " +
            "Utilization/height moments are recomputed from cartons; void/isolation/support are the stored validated quality fields. " +
            "StackLevel is diagnostic only. This report does not replace independent safety replay or performance/count gates.");
    }
}
