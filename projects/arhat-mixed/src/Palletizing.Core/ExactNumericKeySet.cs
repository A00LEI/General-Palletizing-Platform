using System;
using System.Collections.Generic;

namespace Palletizing.Core;

// Lossless encoding of the existing numeric layout key, not a geometry normalization.
// Four decimal/delimiter characters fit in one UTF-16 code unit. Padding has its own
// nibble, and non-numeric input uses a separate verbatim namespace, preserving all
// ordinal string identities (including unusual culture / negative-value strings).
internal sealed class ExactNumericKeySet
{
    private readonly HashSet<string> keys = new HashSet<string>(StringComparer.Ordinal);
    internal int Count => keys.Count;
    internal long EstimatedBytes { get; private set; }
    internal static string Encode(string key)
    {
        if (key == null) throw new ArgumentNullException(nameof(key));
        var packed = new char[1 + (key.Length + 3) / 4];
        for (var start = 0; start < key.Length; start += 4)
        {
            var word = 0;
            for (var offset = 0; offset < 4; offset++)
            {
                var index = start + offset;
                var value = 15; // Padding is not a character in the packed alphabet.
                if (index < key.Length)
                {
                    var c = key[index];
                    if (c >= '0' && c <= '9') value = c - '0';
                    else if (c == ',') value = 10;
                    else if (c == ';') value = 11;
                    else if (c == '|') value = 12;
                    else if (c == '-') value = 13;
                    else return "\u0001" + key;
                }
                word = (word << 4) | value;
            }
            packed[1 + start / 4] = (char)word;
        }
        return new string(packed); // Leading zero distinguishes packed and verbatim keys.
    }
    internal bool Add(string key)
    {
        var encoded = Encode(key);
        if (!keys.Add(encoded)) return false;
        EstimatedBytes += 64L + 2L * encoded.Length;
        return true;
    }
}
