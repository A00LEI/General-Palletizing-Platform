using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.CompilerServices;

namespace Palletizing.Core;

public sealed partial class OrderPlanner
{
    internal sealed partial class TopWorkScheduler
    {
        private readonly HashSet<Context> activeContexts = new HashSet<Context>();
        private sealed class ParentMemory { internal int Contexts; internal long Bytes; }
        private readonly Dictionary<LayerPlan, ParentMemory> activeLayers = new Dictionary<LayerPlan, ParentMemory>();
        private readonly Dictionary<CandidatePlan, ParentMemory> activeParents = new Dictionary<CandidatePlan, ParentMemory>();
        private long activeParentBytes;
        private readonly TopWorkMetrics workMetrics = new TopWorkMetrics();
        private long registeredKeyBytes, progressKeyBytes, lastMemorySample = -5000, memorySampleTicks;
        private static long StringBytes(string value) => 24L + 2L * value.Length;
        private void RetainContext(Context c)
        {
            if (c.LiveSubscriptions++ != 0) return;
            activeContexts.Add(c);
            if (!activeParents.TryGetValue(c.Parent, out var parent))
            {
                var bytes = 256L;
                foreach (var stack in c.Parent.Stacks)
                {
                    bytes += 128;
                    foreach (var layer in stack.Layers)
                    {
                        if (!activeLayers.TryGetValue(layer, out var value))
                        {
                            value = new ParentMemory { Bytes = 128 + EstimateBoxes(layer.Boxes) };
                            activeLayers.Add(layer, value); activeParentBytes += value.Bytes;
                        }
                        value.Contexts++;
                    }
                }
                activeParents[c.Parent] = parent = new ParentMemory { Bytes = bytes };
                activeParentBytes += bytes;
            }
            parent.Contexts++;
        }
        private void ReleaseContext(Context c)
        {
            if (--c.LiveSubscriptions < 0) throw new InvalidOperationException("顶部订阅引用计数失衡");
            if (c.LiveSubscriptions != 0) return;
            activeContexts.Remove(c);
            var parent = activeParents[c.Parent];
            if (--parent.Contexts == 0)
            {
                activeParents.Remove(c.Parent); activeParentBytes -= parent.Bytes;
                foreach (var stack in c.Parent.Stacks)
                    foreach (var layer in stack.Layers)
                    {
                        var value = activeLayers[layer];
                        if (--value.Contexts == 0) { activeLayers.Remove(layer); activeParentBytes -= value.Bytes; }
                    }
            }
        }
        private sealed class Identity<T> : IEqualityComparer<T> where T : class
        {
            internal static readonly Identity<T> Instance = new Identity<T>();
            public bool Equals(T? x, T? y) => ReferenceEquals(x, y);
            public int GetHashCode(T obj) => RuntimeHelpers.GetHashCode(obj);
        }
        private void SampleMemory()
        {
            diagnostics.CrossSkuColumnJobs=workMetrics.CrossSkuColumnJobs;
            diagnostics.CrossSkuColumnLayouts=workMetrics.CrossSkuColumnLayouts;
            diagnostics.CrossSkuBlockAttempts=workMetrics.CrossSkuBlockAttempts;
            diagnostics.TopDeepStateVisits = workMetrics.DeepVisits;
            diagnostics.TopPrefixPathChecks = workMetrics.PrefixChecks;
            diagnostics.TopPrefixPathPrunes = workMetrics.PrefixPrunes;
            diagnostics.TopPrefixPathMilliseconds = workMetrics.PrefixTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopPrefixPairChecks = workMetrics.PrefixPairChecks;
            diagnostics.TopPrefixPairChecksAvoided = workMetrics.PrefixPairChecksAvoided;
            diagnostics.TopPrefixLiveBytes = workMetrics.PrefixLiveBytes;
            diagnostics.TopPrefixPeakBytes = workMetrics.PrefixPeakBytes;
            diagnostics.TopSpaceBoundChecks=workMetrics.SpaceBoundChecks;
            diagnostics.TopSpaceBoundPrunes=workMetrics.SpaceBoundPrunes;
            diagnostics.TopSpaceBoundMilliseconds=workMetrics.SpaceBoundTicks*1000/Stopwatch.Frequency;
            diagnostics.TopSpaceBoundPeakCuboids=workMetrics.SpaceBoundPeakCuboids;
            diagnostics.TopDeepDuplicateStates = workMetrics.DeepDuplicates;
            diagnostics.TopDeepNewStates = workMetrics.DeepStates;
            diagnostics.TopDeepLiveKeyBytes = workMetrics.DeepLiveKeyBytes;
            diagnostics.TopDeepPeakKeyBytes = workMetrics.DeepPeakKeyBytes;
            diagnostics.TopColumnStateVisits = workMetrics.ColumnVisits;
            diagnostics.TopColumnDuplicateStates = workMetrics.ColumnDuplicates;
            diagnostics.TopColumnNewStates = workMetrics.ColumnStates;
            diagnostics.TopColumnLiveKeyBytes = workMetrics.ColumnLiveKeyBytes;
            diagnostics.TopColumnPeakKeyBytes = workMetrics.ColumnPeakKeyBytes;
            diagnostics.TopColumnClonesCreated = workMetrics.ColumnClonesCreated;
            diagnostics.TopColumnClonesAvoided = workMetrics.ColumnClonesAvoided;
            diagnostics.TopColumnAreaChecks = workMetrics.ColumnAreaChecks;
            diagnostics.TopColumnAreaPrunes = workMetrics.ColumnAreaPrunes;
            diagnostics.TopColumnAreaMilliseconds = workMetrics.ColumnAreaTicks * 1000 / Stopwatch.Frequency;
            diagnostics.TopRegisteredLogicalKeyBytes = registeredKeyBytes;
            diagnostics.TopRegisteredKeyBytes = registered.EstimatedBytes;
            diagnostics.TopSnapshotLayerHits = snapshots.Hits;
            diagnostics.TopSnapshotLayerMisses = snapshots.Misses;
            diagnostics.TopSnapshotCacheBytes = snapshots.Bytes;
            diagnostics.TopProgressKeyBytes = progressKeyBytes;
            diagnostics.TopActiveContexts = activeContexts.Count;
            if (clock.ElapsedMilliseconds - lastMemorySample < 5000 && Pending != 0) return;
            lastMemorySample = clock.ElapsedMilliseconds;
            var watch = Stopwatch.StartNew();
            try
            {
                var keys = new HashSet<string>(Identity<string>.Instance);
                var testedKeys = new HashSet<string>(Identity<string>.Instance);
                var profiles = new HashSet<TopContinuationProfile>();
                long keyBytes = 0, testedBytes = 0, logicalTestedBytes = 0, parentBytes = activeParentBytes, geometryBytes = 0, profileBytes = 0;
                long testedReferences = 0, subscribers = 0, pinnedIdle = 0;
                void Key(string key) { if (keys.Add(key)) keyBytes += StringBytes(key); }
                bool Stop() => clock.IsExpired || watch.ElapsedMilliseconds > 100;
                foreach (var c in activeContexts)
                {
                    if (Stop()) { diagnostics.TopMemorySamplesAborted++; return; }
                    subscribers += c.LiveSubscriptions;
                    foreach (var key in c.Tested)
                    {
                        testedReferences++; logicalTestedBytes += StringBytes(key); Key(key);
                        if (testedKeys.Add(key)) testedBytes += StringBytes(key);
                    }
                    foreach (var profile in c.Continuations)
                        if (profiles.Add(profile)) profileBytes += profile.Bytes;
                }
                foreach (var g in geometry.Values)
                {
                    if (Stop()) { diagnostics.TopMemorySamplesAborted++; return; }
                    if (g.Subscribers == 0) pinnedIdle++;
                    Key(g.Key); geometryBytes += 256;
                    foreach (var layout in g.Layouts) { geometryBytes += 32 + EstimateBoxes(layout.Boxes); Key(layout.Key); }
                    foreach (var key in g.Seen) Key(key);
                }
                diagnostics.TopMemorySampleAtMilliseconds = clock.ElapsedMilliseconds;
                diagnostics.TopSampledParentPlans = activeParents.Count;
                diagnostics.TopSampledParentBytes = parentBytes;
                diagnostics.TopSampledGeometryBytes = geometryBytes;
                diagnostics.TopSampledRawKeyBytes = keyBytes;
                diagnostics.TopTestedKeyReferences = testedReferences;
                diagnostics.TopTestedLogicalKeyBytes = logicalTestedBytes;
                diagnostics.TopTestedDistinctKeyBytes = testedBytes;
                diagnostics.TopSampledContinuationBytes = profileBytes;
                diagnostics.TopSampledSubscriptions = subscribers;
                diagnostics.TopPinnedUnsubscribedGeometry = pinnedIdle;
                // Partial inventory, NOT a complete managed heap or process working-set estimate.
                var retained = parentBytes + geometryBytes + keyBytes + profileBytes + registered.EstimatedBytes + progressKeyBytes + workMetrics.PrefixLiveBytes;
                diagnostics.TopSampledRetainedBytes = retained;
                diagnostics.TopSampledRetainedPeakBytes = Math.Max(diagnostics.TopSampledRetainedPeakBytes, retained);
            }
            finally
            {
                memorySampleTicks += watch.ElapsedTicks;
                diagnostics.TopMemorySamplingMilliseconds = memorySampleTicks * 1000 / Stopwatch.Frequency;
            }
        }
        internal void CaptureMemoryForTest() { lastMemorySample = -5000; SampleMemory(); }
    }
}
