using ClosedXML.Excel;
using Palletizing.Core;

namespace Palletizing.Testing;

public static class ExcelOrderAdapter
{
    private static readonly string[] OrderHeaders =
    {
        "订单号", "型号", "数量", "长(mm)", "宽(mm)", "高(mm)", "重量(g)", "每层箱数", "可作支撑柱"
    };

    public static OrderPlanRequest Read(string path)
    {
        using var workbook = new XLWorkbook(path);
        var orderSheet = GetRequiredSheet(workbook, "订单输入");
        var orderColumns = ReadHeaders(orderSheet, OrderHeaders);
        var rows = DataRows(orderSheet).Where(row =>
            Text(row.Cell(orderColumns["订单号"])).Length > 0 || Text(row.Cell(orderColumns["型号"])).Length > 0).ToList();
        if (rows.Count == 0) throw new InputFormatException("订单输入工作表中没有商品明细");
        var orderId = Text(rows[0].Cell(orderColumns["订单号"]));
        if (orderId.Length == 0) Fail(rows[0].Cell(orderColumns["订单号"]), "订单号不能为空");
        var request = new OrderPlanRequest { OrderId = orderId };

        foreach (var row in rows)
        {
            var rowOrderId = Text(row.Cell(orderColumns["订单号"]));
            var sku = Text(row.Cell(orderColumns["型号"]));
            if (rowOrderId.Length == 0 && sku.Length == 0) continue;
            if (rowOrderId.Length == 0) Fail(row.Cell(orderColumns["订单号"]), "订单号不能为空");
            if (!string.Equals(rowOrderId, orderId, StringComparison.Ordinal))
                Fail(row.Cell(orderColumns["订单号"]), "一个Excel文件只能包含一个订单");
            if (sku.Length == 0) Fail(row.Cell(orderColumns["型号"]), "型号不能为空");
            request.Lines.Add(new OrderLine
            {
                Sku = sku,
                Quantity = PositiveInt(row.Cell(orderColumns["数量"])),
                Length = PositiveInt(row.Cell(orderColumns["长(mm)"])),
                Width = PositiveInt(row.Cell(orderColumns["宽(mm)"])),
                Height = PositiveInt(row.Cell(orderColumns["高(mm)"])),
                Weight = NonNegativeInt(row.Cell(orderColumns["重量(g)"])),
                UnitsPerTier = PositiveInt(row.Cell(orderColumns["每层箱数"])),
                CanSupportIntermediatePallet = Boolean(row.Cell(orderColumns["可作支撑柱"]))
            });
        }

        if (request.Lines.Count == 0) throw new InputFormatException($"订单 {request.OrderId} 没有商品明细");
        return request;
    }

    public static void WriteOrder(string path, OrderPlanRequest order)
    {
        using var workbook = new XLWorkbook();
        var orderSheet = workbook.Worksheets.Add("订单输入");
        var helpSheet = workbook.Worksheets.Add("填写说明");
        WriteHeaders(orderSheet, OrderHeaders.Concat(new[] { "预检查结果" }).ToArray());
        var rowNo = 2;
        foreach (var line in order.Lines)
        {
            object[] values = { order.OrderId, line.Sku, line.Quantity, line.Length, line.Width, line.Height, line.Weight,
                line.UnitsPerTier, YesNo(line.CanSupportIntermediatePallet), "" };
            orderSheet.Cell(rowNo++, 1).InsertData(new[] { values });
        }
        helpSheet.Cell("A1").Value = "请优先使用项目 templates 目录中的正式模板；本文件由测试工具导出。";
        foreach (var sheet in workbook.Worksheets)
        {
            sheet.SheetView.FreezeRows(1);
            sheet.Columns().AdjustToContents();
        }
        workbook.SaveAs(path);
    }

    private static IXLWorksheet GetRequiredSheet(XLWorkbook workbook, string name) =>
        workbook.TryGetWorksheet(name, out var sheet) ? sheet : throw new InputFormatException($"缺少工作表：{name}");

    private static Dictionary<string, int> ReadHeaders(IXLWorksheet sheet, IEnumerable<string> required)
    {
        var map = sheet.Row(1).CellsUsed().ToDictionary(c => Text(c), c => c.Address.ColumnNumber, StringComparer.OrdinalIgnoreCase);
        foreach (var header in required)
            if (!map.ContainsKey(header)) throw new InputFormatException($"{sheet.Name}!1:1 缺少必填列：{header}");
        return map;
    }

    private static IEnumerable<IXLRow> DataRows(IXLWorksheet sheet)
    {
        var last = sheet.LastRowUsed()?.RowNumber() ?? 1;
        for (var row = 2; row <= last; row++) yield return sheet.Row(row);
    }

    private static string Text(IXLCell cell) => cell.GetFormattedString().Trim();

    private static int PositiveInt(IXLCell cell, int defaultValue = 0)
    {
        if (cell.IsEmpty() && defaultValue > 0) return defaultValue;
        var value = Integer(cell);
        if (value <= 0) Fail(cell, "必须是大于0的整数");
        return value;
    }

    private static int NonNegativeInt(IXLCell cell)
    {
        if (cell.IsEmpty()) return 0;
        var value = Integer(cell);
        if (value < 0) Fail(cell, "必须是非负整数");
        return value;
    }

    private static int Integer(IXLCell cell)
    {
        if (!cell.TryGetValue<double>(out var number) || Math.Abs(number - Math.Round(number)) > 0.0001)
            Fail(cell, "必须是整数");
        return (int)Math.Round(number);
    }

    private static bool Boolean(IXLCell cell)
    {
        var value = Text(cell).ToLowerInvariant();
        if (value is "是" or "true" or "1" or "yes") return true;
        if (value is "否" or "false" or "0" or "no") return false;
        Fail(cell, "必须填写是或否");
        return false;
    }

    private static void Fail(IXLCell cell, string message) =>
        throw new InputFormatException($"{cell.Worksheet.Name}!{cell.Address}: {message}");

    private static string YesNo(bool value) => value ? "是" : "否";

    private static void WriteHeaders(IXLWorksheet sheet, IReadOnlyList<string> headers)
    {
        for (var i = 0; i < headers.Count; i++) sheet.Cell(1, i + 1).Value = headers[i];
        var header = sheet.Range(1, 1, 1, headers.Count);
        header.Style.Fill.BackgroundColor = XLColor.FromHtml("#1677FF");
        header.Style.Font.FontColor = XLColor.White;
        header.Style.Font.Bold = true;
    }
}
