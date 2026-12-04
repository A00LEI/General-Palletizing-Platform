using System;
using System.Collections.Concurrent;
using System.Numerics;
using System.Threading;
using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>
/// 单张订单内复用标准化整垛的扫掠阻挡模板。键不含托盘号、SKU、纸箱ID和任务顺序，
/// 因而相同局部几何可跨型号排列候选复用；模板只保存几何关系，不缓存规划结论。
/// </summary>
internal sealed class ApproachCollisionMemo
{
    private const int MaxEntries = 16384;
    private readonly ConcurrentDictionary<string, Lazy<ApproachStackCollisionTemplate>> values =
        new ConcurrentDictionary<string, Lazy<ApproachStackCollisionTemplate>>(StringComparer.Ordinal);
    private readonly object trimGate = new object();
    private long hits;
    private long misses;
    private long resets;

    public long Hits => Interlocked.Read(ref hits);
    public long Misses => Interlocked.Read(ref misses);
    public long Resets => Interlocked.Read(ref resets);

    private sealed class MatrixEntry
    {
        internal readonly Lazy<PathMatrix?> Value;
        internal LinkedListNode<string>? Node;
        internal long Bytes;
        internal MatrixEntry(Func<PathMatrix?> factory) { Value = new Lazy<PathMatrix?>(factory); }
    }
    private readonly Dictionary<string, MatrixEntry> matrices = new Dictionary<string, MatrixEntry>(StringComparer.Ordinal);
    private readonly LinkedList<string> recent = new LinkedList<string>();
    private long matrixBytes, matrixBuilds, pairChecks, evictions;
    public long MatrixBuilds => Interlocked.Read(ref matrixBuilds);
    public long ActualPairChecks => Interlocked.Read(ref pairChecks);
    public long Evictions => Interlocked.Read(ref evictions);
    public long MatrixBytes => Interlocked.Read(ref matrixBytes);

    internal PathMatrix? GetMatrix(string key, Func<PathMatrix?> factory)
    {
        MatrixEntry entry;
        lock (trimGate)
        {
            if (matrices.TryGetValue(key, out entry!)) hits++;
            else { entry = new MatrixEntry(factory); matrices.Add(key, entry); misses++; }
        }
        var value = entry.Value.Value; // Never hold cache lock during geometry computation.
        lock (trimGate)
        {
            if (value == null)
            {
                if (matrices.TryGetValue(key, out var current) && ReferenceEquals(current, entry)) matrices.Remove(key);
                return null; // Interrupted matrix is not an infeasibility certificate.
            }
            if (entry.Node != null) { recent.Remove(entry.Node); recent.AddLast(entry.Node); }
            else if (matrices.TryGetValue(key, out var current) && ReferenceEquals(current, entry))
            {
                entry.Node = recent.AddLast(key);
                entry.Bytes = value.Bytes + key.Length * 2L + 128;
                matrixBytes += entry.Bytes; matrixBuilds++; pairChecks += value.PairChecks;
            }
            while (matrixBytes > 64L * 1024 * 1024 && recent.First != null)
            {
                var victimKey = recent.First.Value;
                var victim = matrices[victimKey];
                recent.RemoveFirst(); matrices.Remove(victimKey);
                matrixBytes -= victim.Bytes; victim.Node = null; evictions++;
            }
        }
        return value;
    }

    public ApproachStackCollisionTemplate GetOrCreate(string key,
        Func<ApproachStackCollisionTemplate> factory)
    {
        if (values.TryGetValue(key, out var cached))
        {
            Interlocked.Increment(ref hits);
            return cached.Value;
        }

        var created = new Lazy<ApproachStackCollisionTemplate>(factory,
            LazyThreadSafetyMode.ExecutionAndPublication);
        var actual = values.GetOrAdd(key, created);
        if (ReferenceEquals(actual, created)) Interlocked.Increment(ref misses);
        else Interlocked.Increment(ref hits);

        if (values.Count >= MaxEntries)
        {
            lock (trimGate)
            {
                if (values.Count >= MaxEntries)
                {
                    values.Clear();
                    Interlocked.Increment(ref resets);
                }
            }
        }
        return actual.Value;
    }
}

internal sealed class ApproachStackCollisionTemplate
{
    public BigInteger[][] BlockedBy { get; }
    public bool[][][] PlateBlocked { get; }
    public long PairChecks { get; }

    public ApproachStackCollisionTemplate(BigInteger[][] blockedBy, bool[][][] plateBlocked,
        long pairChecks)
    {
        BlockedBy = blockedBy;
        PlateBlocked = plateBlocked;
        PairChecks = pairChecks;
    }
}
