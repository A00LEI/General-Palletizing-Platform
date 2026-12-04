using System.Text.Json;
using Palletizing.Core;
using Palletizing.Testing;

internal static class ReleasePoliciesTests
{
    private static void Check(bool value, string message) { if (!value) throw new Exception(message); }
    internal static void Run()
    {
        var defaults = new PlannerOptions();
        Check(defaults.SearchStrategy==PlannerSearchStrategy.Structured && defaults.QualityPolicy==QualityPolicy.LowFirst &&
            defaults.TopPlacementPolicy==TopPlacementPolicy.SpaceCompact && !defaults.HistoricalComparison,"生产默认固定启用全部新策略");
        var legacy = JsonSerializer.Deserialize<PlannerOptions>("""
            {"searchStrategy":"LegacyExplore","qualityPolicy":"Legacy","topPlacementPolicy":"OriginFirst",
             "approachEnabled":false,"topQualityEnabled":false,"topLayerMergeEnabled":false,
             "gripper":{"length":150,"width":120,"height":60,"contactHeight":30,"clearanceXY":2,"clearanceZ":1}}
            """,JsonOrderAdapter.Options)!;
        Check(!legacy.HistoricalComparison,"旧JSON不能启用内部历史对照");
        var request=new OrderPlanRequest { OrderId="RELEASE-5.4",Lines=new() {
            new(){Sku="001",Quantity=4,Length=300,Width=250,Height=100,UnitsPerTier=8} } };
        var result=new OrderPlanner(legacy).Plan(request);
        Check(result.Success && result.IsExecutable && result.Summary.ConservationOk,"旧调用字段保留但实际生产安全规划开启");
        var context=result.PlanningContext!;
        Check(context.SearchStrategy==PlannerSearchStrategy.Structured && context.QualityPolicy==QualityPolicy.LowFirst &&
            context.TopPlacementPolicy==TopPlacementPolicy.SpaceCompact && context.ApproachEnabled && context.TopQualityEnabled &&
            context.TopLayerMergeEnabled,"结果记录实际策略而非请求的失效开关");
        Check(context.Gripper!.ContactHeight==30 && context.Gripper.ClearanceXY==2 && context.Gripper.ClearanceZ==1,"不得归一化现场物理参数");
        Check(result.Warnings.Any(w=>w.Code=="ProductionPoliciesFixed"),"兼容归一化不得静默");
        var history=JsonSerializer.Deserialize<OrderPlanResult>(JsonOrderAdapter.Write(new OrderPlanResult {
            PlanningContext=new(){SearchStrategy=PlannerSearchStrategy.LegacyExplore,QualityPolicy=QualityPolicy.Legacy,
                TopPlacementPolicy=TopPlacementPolicy.OriginFirst} }),JsonOrderAdapter.Options)!;
        Check(history.PlanningContext!.SearchStrategy==PlannerSearchStrategy.LegacyExplore,"读取旧结果不可用新配置冒充原认证配置");
        var normal=new OrderPlanner().Plan(request);
        Check(normal.Success&&!normal.Warnings.Any(w=>w.Code=="ProductionPoliciesFixed"),"新调用无需旧配置提示");
        legacy.Gripper=null;
        Check(new OrderPlanner(legacy).Plan(request).Status==PlanStatus.ValidationFailed,"缺少夹具不能借旧开关绕过安全参数校验");
    }
}
