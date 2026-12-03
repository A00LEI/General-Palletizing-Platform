# 公共接口与调用

单位为 mm、角度为度，托盘用户坐标为右手系，Z 向上。输入箱体正立，允许绕 Z 轴 0°/90°。两个输出位姿均表示纸箱上表面中心，六维顺序为 x,y,z,Rx,Ry,Rz，姿态相同。不能把位姿 z 当成箱底高度。

## Python

```python
from palletizing_algorithm import (
    PalletSpec, Order, GripperSpec, PlanningSettings,
    analyze_order, plan_order, validate_result, result_to_contract, load_result,
)

pallet = PalletSpec(1200, 1000, 1500)
orders = [Order("SKU-A", 300, 200, 180, 6)]
settings = PlanningSettings(
    support_ratio=0.9, box_gap=10, worker_count=1,
    transition_height_factor=1.2, transition_horizontal_factor=0.8,
    time_limit_seconds=None, max_search_nodes=None,
)
tool = GripperSpec(200, 150, 5, 20, 40)
result = plan_order(pallet, orders, settings=settings, gripper=tool)
assert not validate_result(result)
payload = result_to_contract(result)
assert not validate_result(load_result(payload))
```

Windows 并行规划的调用脚本需要 `if __name__ == '__main__':` 保护。完整示例见 examples/library_call.py。`analyze_order` 只做单层/整层偏好预分析，不产生完整执行方案。`load_result` 保留历史结果事实；读取成功不表示旧结果通过现行验收，仍需 `validate_result`。该接口验证硬约束，不把任意导入垛型自动认定为质量已获认可；结构底线和完整质量比较由规划器另行执行。

`hybrid` 规划在启用紧凑化时会尝试有界的相邻垛合并。发生平层余箱合垛时，可在结果 `quality.decision_summary` 中以 `capped_deck_merge` 识别该候选来源。

独立支撑面和下一 SKU 空间前瞻在原完整流程结束后补充有界后缀候选，可在 `quality.decision_summary` 中以 `independent_support_suffix` 识别接受来源，不增加请求参数或结果字段。是否采用悬出、朝向及放置顺序取决于配置支撑阈值、实际几何、路径及完整质量比较；没有同 SKU 同向的新增约束。完整订单回归仍以 `time_limit_seconds=null`、`max_search_nodes=null` 运行。

可选 `material_master` 是纯输入预处理：按每型号满垛数量拆分直接履约和待码数量。默认不启用，不提供库存查询或运输控制；结果保留拆分字段。纸箱重量、机械臂速度及设备报文均不属于此接口。

## JSON 请求

见 examples/order.json 和 ../schemas/plan-request.schema.json。根字段 `pallet/cartons/gripper/settings`。推荐显式填写所有会影响物理结果的参数；默认值差异见技术基线。

固定夹具：`geometry_mode="fixed"`，基准长宽及余量不随箱体改变。

箱体覆盖包络：`geometry_mode="carton_cover"`，在当前旋转方向上，本体为 `max(箱尺寸, 基准尺寸)`；安全包络为 `max(箱尺寸, 基准尺寸+2×余量)`。不意味着任何设备执行动作。旧 `variable_minimum` 字面值可经兼容解析映射为同一模型，新的结果统一输出 `carton_cover`。未识别模型直接拒绝，不能回落到 fixed。

结果模式包含订单、有效参数、单层分析、终止原因、垛指标、逐箱顺序、尺寸、旋转、直接支撑和承载链支撑、`transition_pose/placement_pose`。逐箱 `size` 是旋转后沿托盘坐标轴的尺寸，`orders` 保存规格原始尺寸。新结果不写 `suction_pose`；历史读取器兼容旧字段。库调用不自动写文件。

## 异步服务

服务启动：`python -B -m palletizing_algorithm --config configs/service.json`。这条命令供使用者主动执行；不是本轮提取中的现场操作。默认回环 19000，UTF-8 NDJSON，一行一个 JSON，以换行终止。

| 请求 type | 其他字段 | 返回 |
|---|---|---|
| ping | protocol_version=3 | pong，运行实例、源码和配置摘要 |
| submit_plan | request_id，plan | task_accepted，完整任务记录 |
| get_task | task_id | task_status，状态及进度 |
| get_result | task_id | task_result，完成后的完整结果 |
| cancel_task | task_id | task_status，cancelled |

每次请求带 `protocol_version:3`。没有分垛提前发布。状态为 queued/running/succeeded/failed/cancelled。请求号和输入摘要一致则复用；相同请求号不同输入返回 request_conflict。进度用于显示，不代表单调的搜索质量证明。

```json
{"protocol_version":3,"type":"submit_plan","request_id":"demo-001","plan":{"pallet":{"length_mm":1200,"width_mm":1000,"max_height_mm":1500},"cartons":[{"sku":"SKU-A","length_mm":300,"width_mm":200,"height_mm":180,"quantity":6}],"settings":{"time_limit_seconds":null,"max_search_nodes":null}}}
```

也可显式提供服务器本地 `order_path`（Excel 路径），此时服务的 default_plan 提供托盘/参数。禁止省略订单来触发目录自动选单；生产订单历史重置接口已移除。远程客户建议传 JSON plan，避免路径和文件访问耦合。

完成任务及结果原子持久化；重启后可查询。未完成任务转为 failed/error.code=interrupted，调用方使用原请求号重新提交。取消的任务不能取得生产可用临时方案。错误返回 `type:error,error:{code,message}`；幂等冲突为 request_conflict，其他请求错误目前使用异常类型名，不承诺尚未实现的统一数字错误码。

服务适合可信本地/受控网络。当前协议不含鉴权、TLS 或机械设备安全联锁；不应把绑定到公网当作已支持的部署形式。

本机显式维护入口为 `scripts/manage_service.vbs`，也可执行 `python -B -m palletizing_viewer.service_manager --data-dir <平台根目录>`。窗口提供“打开服务”“关闭服务”“重启服务”和只读刷新；不新增 NDJSON 远程停服接口。按钮在后台线程中执行，操作期间禁止重复点击和关闭窗口；操作完成后关闭窗口不影响服务。打开会复用匹配实例，遇旧源码需点击重启；关闭/重启只针对经过 OS 和协议双重核验、配置未变且无未完成任务的本项目 Windows 实例。配置漂移、身份不明、端口不属于本实例、任务记录异常时拒绝操作。历史任务和结果保留，重启成功显示当前与运行源码摘要一致。

## Viewer

独立编辑/Excel 导入订单 → 参数设置与保存 → 服务准备成功 → 异步计算/取消 → 切垛/逐箱回放/选箱/SKU 高亮 → 结果 JSON/Excel 导出。可离线打开标准 JSON 回放，不要求重新计算。已移除跟随生产系统和设备控制。

Viewer 新规划不显示垂直落箱净空、挤压风险间距及节点上限编辑项，使用 `vertical_approach_clearance=30`、`squeeze_risk_clearance=30`、`max_search_nodes=null`。旧 Viewer 保存文件中的对应值不再使用或保存；公共 Python/JSON 参数仍可显式配置，导入结果的原始参数与路径也不改写。

“生成测试订单”每次随机生成不同于当前订单的新订单，启动时也使用随机样例。SKU 数量及尺寸范围是 Viewer 内部常量，不在界面开放；默认 3–8 种 SKU，长 200–600、宽 150–500、高 120–400 mm，尺寸步进 10 mm，每种 2–12 箱。固定种子的公共 `generate_orders` 接口保持确定性。

Viewer 的右手坐标映射为场景 `(x-L/2, z, W/2-y)`；过渡箱体中心还需减半个箱高。界面夹具展示为规划基准尺寸，不代表机械机构实际动作。三维、过渡虚影、夹具包络预览与算法几何验证分开，图像本身不是安全证书。
