namespace Palletizing.Core;

// Work-count round robin, not milliseconds or a candidate cutoff. Every nonempty lane is visited.
internal sealed class DiscoveryLaneWheel
{
    private static readonly int[] Wheel={0,0,1,2,0,1,3};
    private int cursor;
    internal int Length=>Wheel.Length;
    internal int Next(){var lane=Wheel[cursor];cursor=(cursor+1)%Wheel.Length;return lane;}
}
