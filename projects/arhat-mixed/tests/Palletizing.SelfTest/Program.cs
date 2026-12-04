using ClosedXML.Excel;
using Palletizing.Core;
using Palletizing.Testing;

var tests = new (string Name, Action Run)[]
{
    ("Fixed layer retention", FixedPriorityTests.Production),
    ("Fixed layer reservations", FixedPriorityTests.Reservations),
    ("Plan objective", FixedPriorityTests.Objective),
    ("Mixed SKU pillars", CrossSkuPillarTests.Run),
    ("Mixed SKU top", CrossSkuTopTests.Run),
    ("Production options", ReleasePoliciesTests.Run),
    ("Centered gripper", CenterGeometryTests.Run),
    ("Low-first quality", LowFirstQualityTests.Run),
    ("Structured search", StructuredSearchTests.Run),
    ("Footprint cache", FootprintPackingTests.Run),
    ("Top combinations", TopCombinationTests.Run),
    ("Geometry validation", LayerGeometryValidatorTests.Run),
    ("Pallet occupancy", PalletOccupancyTests.Run),
    ("Contact area", CoverageSweepTests.Run),
    ("Excel template and JSON planning", TestTemplate)
};
foreach (var test in tests)
{
    test.Run();
    Console.WriteLine($"PASS {test.Name}");
}
Console.WriteLine($"{tests.Length} checks passed.");
return 0;

static void TestTemplate()
{
    var template = Path.Combine(AppContext.BaseDirectory, "码垛订单输入模板.xlsx");
    var temp = Path.Combine(Path.GetTempPath(), $"arhat-{Guid.NewGuid():N}.xlsx");
    try
    {
        using (var workbook = new XLWorkbook(template))
        {
            var input = workbook.Worksheet("订单输入");
            if (!input.Cell("A2").IsEmpty() || !input.Cell("B2").IsEmpty())
                throw new InvalidDataException("Expected an empty input row.");
            var sample = workbook.Worksheet("示例订单");
            for (int row = 2; row <= 3; row++)
                for (int column = 1; column <= 9; column++)
                    input.Cell(row, column).Value = sample.Cell(row, column).Value;
            workbook.SaveAs(temp);
        }
        var order = ExcelOrderAdapter.Read(temp);
        var example = JsonOrderAdapter.Read(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "order.json")));
        if (JsonOrderAdapter.Write(order) != JsonOrderAdapter.Write(example))
            throw new InvalidDataException("Excel and JSON example inputs differ.");
        var plan = new OrderPlanner().Plan(order);
        if (!plan.IsExecutable || !plan.Summary.ConservationOk || plan.Summary.HalfPalletCartons != 12 ||
            plan.Summary.ArhatCartons != 6 || plan.Summary.PlannedCartons != 18)
            throw new InvalidDataException("Unexpected example allocation or incomplete plan.");
    }
    finally
    {
        if (File.Exists(temp)) File.Delete(temp);
    }
}
