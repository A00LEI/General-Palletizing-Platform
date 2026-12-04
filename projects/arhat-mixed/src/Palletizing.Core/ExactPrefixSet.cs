using System;
using System.Collections.Generic;

namespace Palletizing.Core;

/// <summary>Lossless ordinal UTF-16 radix set. No hashes as identity, eviction, or candidate pruning.</summary>
internal sealed class ExactPrefixSet
{
    private sealed class Node
    {
        internal string Text;
        internal bool Terminal;
        internal Dictionary<char, Node>? Children;
        internal Node(string text, bool terminal) { Text = text; Terminal = terminal; }
    }
    private readonly Node root = new Node("", false);
    internal int Count { get; private set; }
    // Approximate nodes/edges/string storage, not a measured managed-heap size.
    internal long EstimatedBytes { get; private set; } = 80;
    private void Edge(Node parent, Node child)
    {
        if (parent.Children == null) { parent.Children = new Dictionary<char, Node>(); EstimatedBytes += 128; }
        parent.Children.Add(child.Text[0], child); EstimatedBytes += 32;
    }
    private Node New(string text, bool terminal)
    { EstimatedBytes += 80 + 2L * text.Length; return new Node(text, terminal); }
    internal bool Add(string key)
    {
        if (key == null) throw new ArgumentNullException(nameof(key));
        var node = root; var offset = 0;
        while (offset < key.Length)
        {
            if (node.Children == null || !node.Children.TryGetValue(key[offset], out var child))
            { Edge(node, New(key.Substring(offset), true)); Count++; return true; }
            var common = 0;
            while (common < child.Text.Length && offset + common < key.Length && child.Text[common] == key[offset + common]) common++;
            if (common == child.Text.Length) { node = child; offset += common; continue; }
            // Substring owns its characters: never retain a full original key through a slice.
            var prefix = New(child.Text.Substring(0, common), false);
            node.Children[key[offset]] = prefix;
            child.Text = child.Text.Substring(common); EstimatedBytes -= 2L * common;
            Edge(prefix, child);
            offset += common;
            if (offset == key.Length) prefix.Terminal = true;
            else Edge(prefix, New(key.Substring(offset), true));
            Count++; return true;
        }
        if (node.Terminal) return false;
        node.Terminal = true; Count++; return true;
    }
}
