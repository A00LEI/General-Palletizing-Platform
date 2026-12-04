using Palletizing.Testing;
using Palletizing.Core;
using System.Text.Json;

if (args.Length == 0 || args[0] is "-h" or "--help")
{
    Help();
    return 0;
}

try
{
    if (string.Equals(args[0], "compare-quality", StringComparison.OrdinalIgnoreCase))
    {
        var candidatePath = Value(args, "--input") ?? throw new InputFormatException("缺少 --input 新结果JSON");
        var baselinePath = Value(args, "--baseline") ?? throw new InputFormatException("缺少 --baseline 旧结果JSON");
        var reportPath = Value(args, "--output") ?? throw new InputFormatException("缺少 --output");
        if (reportPath != "-" && File.Exists(reportPath)) throw new InputFormatException("质量报告已存在，拒绝覆盖");
        var candidate = ReadQualityInput(candidatePath); var baseline = ReadQualityInput(baselinePath);
        var review = QualityComparison.Compare(candidate.Result, candidate.Pallet, baseline.Result, baseline.Pallet);
        var report = JsonOrderAdapter.Write(review);
        if (reportPath == "-") await Console.Out.WriteAsync(report);
        else await File.WriteAllTextAsync(reportPath, report);
        return 0; // Report generated; NOT a production acceptance or safety certificate.
    }
    if (!string.Equals(args[0], "plan", StringComparison.OrdinalIgnoreCase))
        throw new InputFormatException("只支持 plan、compare-quality 命令");
    var input = Value(args, "--input") ?? throw new InputFormatException("缺少 --input");
    var output = Value(args, "--output") ?? throw new InputFormatException("缺少 --output");
    var order = input == "-" ? JsonOrderAdapter.Read(await Console.In.ReadToEndAsync()) : InputLoader.ReadFile(input);
    var settingsPath = Value(args, "--settings");
    var settings = settingsPath == null ? new PlannerOptions() :
        JsonSerializer.Deserialize<PlannerOptions>(await File.ReadAllTextAsync(settingsPath), JsonOrderAdapter.Options)
        ?? throw new InputFormatException("配置文件不能为空");
    if (args.Contains("--legacy")) throw new InputFormatException("5.4交付版已移除--legacy对照入口，生产新策略始终开启。");
    using var cancellation = new CancellationTokenSource();
    Console.CancelKeyPress += (_, e) => { e.Cancel = true; cancellation.Cancel(); };
    settings.CancellationToken = cancellation.Token;
    var result = JsonOrderAdapter.Plan(order, settings);
    var json = JsonOrderAdapter.Write(result);
    if (output == "-") await Console.Out.WriteAsync(json);
    else await File.WriteAllTextAsync(output, json);
    return result.Success ? 0 : 2;
}
catch (InputFormatException ex)
{
    Console.Error.WriteLine(JsonOrderAdapter.Write(new { error = "InputFormatError", message = ex.Message }));
    return 3;
}
catch (Exception ex)
{
    Console.Error.WriteLine(JsonOrderAdapter.Write(new { error = "UnexpectedError", message = ex.Message }));
    return 4;
}

static string? Value(string[] values, string name)
{
    var index = Array.FindIndex(values, value => string.Equals(value, name, StringComparison.OrdinalIgnoreCase));
    return index >= 0 && index + 1 < values.Length ? values[index + 1] : null;
}

static (OrderPlanResult Result, PalletSpecification Pallet) ReadQualityInput(string path)
{
    var json = File.ReadAllText(path);
    var result = JsonSerializer.Deserialize<OrderPlanResult>(json, JsonOrderAdapter.Options)
        ?? throw new InputFormatException("结果文件不能为空");
    using var document = JsonDocument.Parse(json);
    if (result.PlanningContext != null && document.RootElement.TryGetProperty("planningContext", out var context) &&
        context.TryGetProperty("pallet", out var pallet) && Complete(pallet)) return (result, result.PlanningContext.Pallet);
    if (!File.Exists(path + ".input.json")) throw new InputFormatException("历史结果缺少实际托盘配置：需要PlanningContext或对应.input.json快照，不能默用当前配置");
    using var snapshot = JsonDocument.Parse(File.ReadAllText(path + ".input.json"));
    if (!snapshot.RootElement.TryGetProperty("options", out var settings) || !settings.TryGetProperty("pallet", out var recorded) || !Complete(recorded))
        throw new InputFormatException("历史快照未完整记录托盘长宽、限高和中间托盘高度，拒绝代入默认值");
    var options = JsonSerializer.Deserialize<PlannerOptions>(settings.GetRawText(), JsonOrderAdapter.Options)
        ?? throw new InputFormatException("历史参数快照不能为空");
    return (result, options.Pallet);
    static bool Complete(JsonElement p) => p.ValueKind == JsonValueKind.Object &&
        new[] { "length", "width", "maxStackHeight", "intermediatePalletHeight" }.All(name => p.TryGetProperty(name, out _));
}

static void Help()
{
    Console.WriteLine("Palletizing.Cli plan --input order.json|order.xlsx|- --output result.json|- --settings planner-settings.json");
    Console.WriteLine("Palletizing.Cli compare-quality --input new-result.json --baseline old-result.json --output quality-review.json|-");
    Console.WriteLine("质量对照成功仅表示报告已生成；TradeOffNeedsReview表示指标有取舍，不代表自动验收通过。");
    Console.WriteLine("5.4固定启用新版搜索/评分/选位及全部生产路径和顶部优化；须核对实际夹具配置。Ctrl+C取消并保留已验证方案。");
    Console.WriteLine("每个输入文件只允许一张订单；退出码：0=成功，2=规划失败，3=输入错误，4=未预期错误");
}
