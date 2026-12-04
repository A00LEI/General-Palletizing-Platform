using System;

namespace Palletizing.Core;

/// <summary>Fixed-size local bit rows. No per-bit BigInteger allocation or global remapping.</summary>
internal sealed class BitRows
{
    internal readonly ulong[] Data;
    internal readonly int Words;
    internal BitRows(int rows, int columns)
    {
        Words = (columns + 63) / 64;
        Data = new ulong[rows * Words];
    }
    internal void Set(int row, int bit) => Data[row * Words + (bit >> 6)] |= 1UL << (bit & 63);
    internal bool Contains(int row, int bit) => (Data[row * Words + (bit >> 6)] & (1UL << (bit & 63))) != 0;
    internal bool Intersects(int row, ulong[] mask)
    {
        var start = row * Words;
        for (var w = 0; w < Words; w++) if ((Data[start + w] & mask[w]) != 0) return true;
        return false;
    }
}

internal sealed class PathMatrix
{
    internal readonly BitRows Blockers;
    internal readonly int Boxes, Nodes;
    internal long PairChecks;
    internal PathMatrix(int boxes, int nodes)
    { Boxes = boxes; Nodes = nodes; Blockers = new BitRows(boxes * 9, nodes); }
    internal long Bytes => Blockers.Data.LongLength * 8 + 128;
}
