namespace Palletizing.Core;

// Single-owner counters for existing searches. These counters never change acceptance or pruning.
internal sealed class TopWorkMetrics
{
    internal long CrossSkuColumnJobs, CrossSkuColumnLayouts, CrossSkuBlockAttempts;
    internal long DeepVisits, DeepDuplicates, DeepStates, DeepLiveKeyBytes, DeepPeakKeyBytes;
    internal long ColumnVisits, ColumnDuplicates, ColumnStates, ColumnLiveKeyBytes, ColumnPeakKeyBytes;
    internal long ColumnClonesCreated, ColumnClonesAvoided;
    internal long ColumnAreaChecks, ColumnAreaPrunes, ColumnAreaTicks;
    internal long PrefixChecks, PrefixPrunes, PrefixTicks;
    internal long PrefixPairChecks, PrefixPairChecksAvoided;
    internal long PrefixLiveBytes, PrefixPeakBytes;
    internal long SpaceBoundChecks, SpaceBoundPrunes, SpaceBoundTicks;
    internal int SpaceBoundPeakCuboids;
    internal long ScanPositions, ScanGeometryChecks, ScanSpatialScores, ScanSpatialBoundPrunes;
    internal void Added(bool column, long bytes)
    {
        if (column) { ColumnStates++; ColumnLiveKeyBytes += bytes; if (ColumnLiveKeyBytes > ColumnPeakKeyBytes) ColumnPeakKeyBytes = ColumnLiveKeyBytes; }
        else { DeepStates++; DeepLiveKeyBytes += bytes; if (DeepLiveKeyBytes > DeepPeakKeyBytes) DeepPeakKeyBytes = DeepLiveKeyBytes; }
    }
}
