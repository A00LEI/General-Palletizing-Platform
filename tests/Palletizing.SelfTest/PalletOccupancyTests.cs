using Palletizing.Core;
using Palletizing.Testing;

internal static class PalletOccupancyTests
{
    internal static void Run()
    {
        var pallet = new PalletSpecification { Length = 100, Width = 100 };
        BoxPlacement Box(int x, int z) => new() { X = x, Y = 25, Z = z, Length = 50, Width = 50, Height = 100 };
        var band = PalletOccupancy.Measure(new[] { Box(25, 100), Box(50, 100) }, pallet).Single();
        if (band.Ratio != .375) throw new Exception("占用率必须求并集，不能重计重叠面积或把孔洞视作填充");
        var slices = PalletOccupancy.Measure(new[] { Box(25, 100), Box(25, 300) }, pallet);
        if (slices.Count != 3 || slices[0].Ratio != .25 || slices[1].Ratio != 0 || slices[2].Ratio != .25)
            throw new Exception("独柱不能获得100%托盘占用率，空高度带必须保留");
        if (PalletOccupancy.Measure(new[] { Box(0, 100) }, pallet).Single().Ratio != .125)
            throw new Exception("诊断结果超出托盘的部分不计入占用率");
    }
}
