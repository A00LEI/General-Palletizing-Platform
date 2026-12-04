using System.Text.Json;
using System.Text.Json.Serialization;
using Palletizing.Core;

namespace Palletizing.Testing;

public static class JsonOrderAdapter
{
    public static JsonSerializerOptions Options { get; } = CreateOptions();

    public static OrderPlanRequest Read(string json)
    {
        try
        {
            return JsonSerializer.Deserialize<OrderPlanRequest>(json, Options)
                   ?? throw new InputFormatException("JSON内容为空");
        }
        catch (JsonException ex)
        {
            throw new InputFormatException($"JSON格式错误：{ex.Message}");
        }
    }

    public static string Write<T>(T value) => JsonSerializer.Serialize(value, Options);

    public static OrderPlanResult Plan(OrderPlanRequest order, PlannerOptions? options = null)
    {
        try { return new OrderPlanner(options ?? new PlannerOptions()).Plan(order); }
        catch (Exception ex)
        {
            return new OrderPlanResult
            {
                OrderId = order?.OrderId ?? string.Empty,
                Status = PlanStatus.NoFeasiblePlan,
                Errors = new List<PlanIssue> { new() { Code = "UnexpectedError", Message = ex.Message } }
            };
        }
    }

    private static JsonSerializerOptions CreateOptions()
    {
        var options = new JsonSerializerOptions
        {
            PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
            PropertyNameCaseInsensitive = true,
            UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow,
            WriteIndented = true
        };
        options.Converters.Add(new JsonStringEnumConverter());
        return options;
    }
}
