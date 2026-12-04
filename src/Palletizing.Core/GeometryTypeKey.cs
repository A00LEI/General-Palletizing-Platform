using System;

namespace Palletizing.Core;

// Geometric identity only. Allocation, UPT eligibility and SKU execution remain separate.
// Ordered input axes are intentional: swapping them may rotate a nonsquare gripper.
internal readonly struct GeometryTypeKey : IEquatable<GeometryTypeKey>
{
    internal readonly int Length, Width, Height;
    private GeometryTypeKey(int l, int w, int h) { Length=l; Width=w; Height=h; }
    internal static GeometryTypeKey From(OrderLine line) => new GeometryTypeKey(line.Length,line.Width,line.Height);
    internal static GeometryTypeKey From(BoxPlacement box) => new GeometryTypeKey(
        box.Orientation==2?box.Width:box.Length, box.Orientation==2?box.Length:box.Width, box.Height);
    public bool Equals(GeometryTypeKey other) => Length==other.Length && Width==other.Width && Height==other.Height;
    public override bool Equals(object? obj) => obj is GeometryTypeKey other && Equals(other);
    public override int GetHashCode() { unchecked { return (Length*397 ^ Width)*397 ^ Height; } }
}
