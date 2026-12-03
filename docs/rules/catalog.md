# 规则目录

规则编号稳定，不随函数拆分重排。相对代码位置均在 algorithm/src/palletizing_algorithm。硬约束不可被质量分抵消；质量底线是现行完整方案准入策略，不等同物理安全定理。

| 编号 | 业务目的 / 属性 | 阶段与来源 | 验证依据 |
|---|---|---|---|
| G01 | 数量、SKU、箱号身份完整；硬 | models / packing.validate_result / quality.identity_matches | algorithm_v3、complete_quality、匿名完整订单 |
| G02 | 托盘边界、最大高度、不穿透；硬 | packing；PalletSpec、box_gap | packing、approach_v3 |
| G03 | 正立、水平 0°/90°；硬 | Order.orientations | layer_blocks、packing |
| G04 | 直接支撑率达到配置阈值；硬 | calculate_support；support_ratio，默认0.9 | structure_refinement、approach_v3；含不足阈值反例 |
| G05 | 严格施工高度 top≥max(previous bottom)；硬 | construction；始终开启 | strict_only、construction_height、完整订单重放 |
| G06 | 整单 SKU 连续、支撑拓扑可执行；硬 | packing / approach / repacking | algorithm_v3、repacking |
| G07 | 过渡/放置姿态一致，两点为上表面中心；硬 | approach；高度、水平系数 | approach_v3、Viewer transition 测试 |
| G08 | 侧向挤压方向判定、已有箱体连续扫掠；硬 | approach；squeeze_risk_clearance / GripperSpec | approach_v3、通用包络角部反例 |
| G09 | 既有进入段路径可行；硬 | structural.open_entry_certificate | 匿名完整订单、platform_exchange |
| G10 | fixed / carton_cover 真实联合包络；硬 | models.GripperSpec / approach；geometry_mode | tool_envelopes、generic_platform |
| Q01 | 悬空孤立高柱结构底线；完整方案准入 | quality.check_floor / candidate completion | quality_height、complete_quality 的坏顶端反例 |
| Q02 | 通过底线后少垛优先；软排序 | quality.score_plans | 完整8单、跨垛比较 |
| Q03 | 顶端暴露/支撑与侧面空隙合并为有效高度；软 | quality._shape_metrics_cached | 150/100箱正反例；不强求100%支撑 |
| Q04 | 真实孔洞、接触、上部集中与支撑质量；软 | structural.material_score / quality | space_rework、coordinated_compaction |
| Q05 | 合理居中、稳定破同分；软 | quality.normalize_plan / _center_metrics | normalization_golden、upper_balance |
| S01 | 混合方向单层分析与同尺寸分组；候选策略 | analysis / layer_blocks；full_layer_coverage_threshold | layer_blocks、foundation_layers |
| S02 | 完整保底及整 SKU 多形态完成；搜索策略 | packing / platform_completion / residual_space | candidate_completion、space_rework |
| S03 | 箱群、同 SKU 及后续布局事务重排；搜索策略 | assemblies / structural / planning_windows | structure_refinement、planning_windows |
| S04 | 完成候选统一收敛比较，替换后重新检查受影响范围；策略 | candidate_completion / platform_completion / quality | candidate_lifecycle、platform_exchange |
| S05 | 可选预算与取消；执行控制 | packing / planner；默认不限 | algorithm_v3、algorithm_service_v3 |
| S06 | 平层上的单个余箱可移向支撑面角部，释放连续支撑面以整批合垛；候选策略 | platform_completion；同规格共面前垛、末尾两垛，沿用 G01–G10 和 Q01 | platform_exchange、匿名合垛输入及完整八单 |
| S07 | 保留独立支撑面的部分支撑悬出位置；下层余量的完整形态按下一 SKU 实际同高度连续放置容量参与束选择，不优选同朝向；候选策略 | platform_completion；最多四步同高度前瞻，沿用完整质量及 G01–G10 | independent_support、space_rework、匿名完整订单回归 |

完整候选字典序依次为：结构违规数、垛数、调整后高度总和与最大值、实际高度总和与最大值、材料孔洞指标、上部暴露、接触指标、偏心标志、平均直接/承载链支撑、居中指标、稳定几何键。先经过硬约束重放，才能比较。公式与常量不在本次提取中修改。

承载链支撑为质量和回退指标；没有新增承压或重量模型。中心处于内部缝隙不再构成独立硬拒绝。高覆盖率整层打底是候选偏好，不允许覆盖整单结构和高度取舍。质量正反样本在 tests/fixtures/quality_v1_3；其历史策略号不代表当前策略号。

Viewer 的参数展示策略不改变上述算法规则。新规划的垂直落箱净空与挤压风险间距均为 30 mm、节点预算为 null，不显示对应编辑项；历史结果回放仍使用原值。测试订单的随机范围为内部配置，参见 [接口说明](../interfaces/api.md) 与 [Viewer 决策](../decisions/005-viewer-controls-and-samples.md)。

运行维护约定：自动服务准备不执行关闭/重启；显式“算法服务管理”按钮只维护身份已核验的本机实例。关闭前暂停主进程接单并读取原子任务记录，有排队/运行任务或无法核实时恢复并拒绝关闭；不取消任务、不批量结束 Python 进程。见 [服务维护决策](../decisions/006-service-management.md)，验证依据为 `test_service_control` 与 `test_service_manager`。
