# 公开源码快照验收 · 5.4.2

首次导入以通用仓库提交 `97280b1c54a8436216c78df351420fbd3842275d` 为 Git 起点。C# 算法来自独立的 5.4.2 交付源码。原交付核心 DLL 的 SHA-256 是 `DAA2A6BD3CA5273FE7DCEF7FB155D9406F32DEF5005FF9A04494CA09F015C1ED`。该摘要用于识别历史二进制。

2026-12-04 在 Windows、.NET SDK 10.0.401 下从公开目录构建六个项目。Release 构建通过，0 个警告、0 个错误。

| 验证 | 结果 |
|---|---|
| 公开 SelfTest | 15 组通过，包括固定整层保护、混合 SKU 四柱、真实支撑、夹具路径、顶部组合、顺序搜索和 Excel/JSON 等价性 |
| .NET Framework 4.8 示例 | 默认配置及带旧策略字段的调用均成功，各完成 14 箱 |
| WPF Viewer | `--self-test` 退出码 0，检查托盘事件、朝向坐标、箱体着色、过渡段与夹具显示并初始化窗口 |
| 合成订单 CLI | 18 箱全部规划，半托 12 箱和叠罗汉 6 箱，1 个叠罗汉总垛，共用 2 张物理托盘，路径验证通过 |
| 与原交付 CLI 对照 | 同一合成订单、默认参数。两个结果的分配、叫料顺序、半托及叠罗汉几何、任务步骤、汇总、质量指标和配置摘要逐项一致 |

公开的样例和测试与本库一起运行。历史交付清单中的 86 项回归属于既有版本的验收记录，本次公开自测单列计数。Viewer 采用源码已有的参数化托盘绘制方式。模板的“订单输入”页为空，“示例订单”页与 JSON 样例一致。

从项目目录复现附加检查：

```powershell
& '.\tests\Palletizing.Net48Smoke\bin\Release\net48\Palletizing.Net48Smoke.exe'
$p = Start-Process '.\src\Palletizing.Viewer\bin\Release\net8.0-windows\Palletizing.Viewer.exe' -ArgumentList '--self-test' -PassThru -Wait
$p.ExitCode
```
