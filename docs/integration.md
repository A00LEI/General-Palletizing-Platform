# 上位机接入

引用 `Palletizing.Core.dll` 后，通过 `OrderPlanner.Plan` 同步规划整单。下面是可运行的合成示例，实际项目可在后台线程执行，并通过 `PlannerOptions.CancellationToken` 请求取消。

```csharp
using Palletizing.Core;

var request = new OrderPlanRequest { OrderId = "ARHAT-DEMO" };
request.Lines.Add(new OrderLine {
    Sku = "00101", Quantity = 14, Length = 510, Width = 340,
    Height = 120, Weight = 2400, UnitsPerTier = 6,
    CanSupportIntermediatePallet = true
});
var planner = new OrderPlanner(new PlannerOptions());
OrderPlanResult plan = planner.Plan(request);
```

- 订单字段为订单号、SKU、数量、长宽高、重量、每层箱数及承托资格。尺寸单位为 mm，重量单位为 g。托盘、夹具与搜索限制由 `PlannerOptions` 配置。CLI 可用 `--settings` 提供独立的配置 JSON。
- 常规自动执行应检查 `Success`、`IsExecutable`、`Summary.ConservationOk` 和 `Approach.Status`。将超时、取消、搜索截断及错误交给上位机的异常处理流程，读取 `Warnings`、`Errors` 和 `Search` 诊断。
- `Allocations` 给出每型号的两个工位数量。`SkuCallSequence` 给出来料顺序。`TaskSteps` 供两个工位协同处理，包含请求、半托码放、输送、逐箱放置、中间托盘、型号完成和订单完成步骤。
- 托盘左下角为 XY 原点，底托上表面为 Z=0。`X/Y/Z` 与 `ApproachPoint` 都是纸箱顶面中心，最终点使用毫米整数，过渡点可含小数。`Orientation=1` 表示原始水平朝向，`2` 表示平面旋转 90°。由上位机把纸箱参考点转换为机器人 TCP。
- `IsFixedPattern` 标记实际采用固定模板的层。`IsTopMerged` 标记已移除中间托盘的顶部合并单元。`StackLevel` 自 1 开始，`SupportedByPlacementIds` 指向其直接支撑箱。`PlanningContext` 记录本次配置，回放时可据此恢复夹具外廓。

[完整可编译的 net48 示例](../tests/Palletizing.Net48Smoke/Program.cs) · [核心契约](../src/Palletizing.Core/Contracts.cs)
