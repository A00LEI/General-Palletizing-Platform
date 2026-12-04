using System;
using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>Byte-budgeted LRU for completed computations. Eviction changes recomputation, never candidate coverage.</summary>
internal sealed class CompletedCache<T> where T : class
{
    private sealed class Entry
    {
        internal Lazy<T> Value = null!;
        internal LinkedListNode<string>? Node;
        internal long Bytes;
    }
    private readonly Dictionary<string, Entry> values = new Dictionary<string, Entry>(StringComparer.Ordinal);
    private readonly LinkedList<string> lru = new LinkedList<string>();
    private readonly object gate = new object();
    private readonly long budget;
    private long bytes;
    private long evictions;
    internal CompletedCache(long budget) { this.budget = budget; }
    internal long Bytes { get { lock (gate) return bytes; } }
    internal long Evictions { get { lock (gate) return evictions; } }
    internal int Count { get { lock (gate) return values.Count; } }
    internal bool Remove(string key)
    {
        lock (gate)
        {
            if (!values.TryGetValue(key, out var entry) || entry.Node == null) return false;
            values.Remove(key); lru.Remove(entry.Node); bytes -= entry.Bytes; entry.Node = null;
            return true;
        }
    }
    internal bool TryGet(string key, out T value)
    {
        lock (gate)
        {
            // An in-flight Lazy is not a completed cache entry.
            if (values.TryGetValue(key, out var entry) && entry.Node != null)
            {
                lru.Remove(entry.Node); lru.AddLast(entry.Node);
                value = entry.Value.Value;
                return true;
            }
        }
        value = null!; return false;
    }
    internal void Put(string key, T value, long size)
    {
        var ready = new Lazy<T>(() => value);
        _ = ready.Value;
        lock (gate)
        {
            // Preserve another producer's in-flight computation.
            if (values.TryGetValue(key, out var existing))
            {
                if (existing.Node != null) { lru.Remove(existing.Node); lru.AddLast(existing.Node); }
                return;
            }
            var entry = new Entry { Value = ready, Bytes = Math.Max(0, size) + key.Length * 2L + 128 };
            entry.Node = lru.AddLast(key); values.Add(key, entry); bytes += entry.Bytes;
            Trim();
        }
    }
    private void Trim()
    {
        while (bytes > budget && lru.First != null)
        {
            var key = lru.First.Value; var victim = values[key];
            lru.RemoveFirst(); values.Remove(key); bytes -= victim.Bytes; victim.Node = null; evictions++;
        }
    }
    internal T Get(string key, Func<T> factory, Func<T, long> size, Func<bool> complete, out bool hit)
    {
        Entry entry;
        lock (gate)
        {
            hit = values.TryGetValue(key, out entry!);
            if (!hit) values.Add(key, entry = new Entry { Value = new Lazy<T>(factory) });
        }
        T result;
        try { result = entry.Value.Value; }
        catch
        {
            lock (gate)
                if (values.TryGetValue(key, out var current) && ReferenceEquals(current, entry)) values.Remove(key);
            throw; // A transient exception must not poison future calls through Lazy's cached exception.
        }
        lock (gate)
        {
            if (!complete())
            {
                if (values.TryGetValue(key, out var e) && ReferenceEquals(e, entry))
                {
                    values.Remove(key);
                    if (entry.Node != null) { lru.Remove(entry.Node); bytes -= entry.Bytes; entry.Node = null; }
                }
                return result;
            }
            if (entry.Node != null) { lru.Remove(entry.Node); lru.AddLast(entry.Node); }
            else if (values.TryGetValue(key, out var e) && ReferenceEquals(e, entry))
            {
                entry.Bytes = Math.Max(0, size(result)) + key.Length * 2L + 128;
                entry.Node = lru.AddLast(key); bytes += entry.Bytes;
            }
            Trim();
        }
        return result;
    }
}
