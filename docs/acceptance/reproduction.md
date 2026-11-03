# 验证资料与复现

在仓库根目录、Python 3.9 环境执行。以下命令只使用新平台数据；不连接原项目服务。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q
.\.venv\Scripts\python.exe -B examples/library_call.py
.\.venv\Scripts\python.exe -B tools/regress_orders.py
```

第一条覆盖单元、真实 TCP 和无头 Viewer 流程。第二条是公开库入口。第三条重新自动规划全部八份匿名输入，再与认可结果比较；不把见证或结果作为规划输入，预算均为 null。可用 `--case case_04` 单独诊断，不能把单单通过代替整套验收。输出写入新建的 runtime/regression 时间目录，不覆盖旧结果。此工具和 pytest 不依赖私有来源快照，复制或克隆仓库后仍可使用。

原生三维回归：`tools/verify_viewer.py` 使用 Direct3D 11 加载八单所有托盘，检查回放键盘并保存各场景自己的帧；不采集桌面或其他应用。离屏测试条件跳过的焦点项可显式设置 `QT_QPA_PLATFORM=windows`、`PALLETIZING_VIEWER_NATIVE_TEST=1`、`QSG_RHI_BACKEND=d3d11`，单独运行 test_viewer_keyboard_navigation 的 native 项。原生测试使用 Qt 事件循环等待渲染；测试中的 QTest.qWait 在本机曾阻塞渲染线程回调，不能据此修改算法或降低画面验收。

`tools/verify_launch.py` 测试真实 Viewer 入口自动准备服务并直接规划，使用 runtime/launch_validation 内独立配置及空闲回环端口，结束后只清理已核实身份的测试服务。它拒绝覆盖已存在的验证目录；重新验证时须为本次运行指定或修改独立目录，保留原证据。

本次严格提取对照使用 `tools/qualify.py --rounds 3`，依赖本机 runtime/extraction 内的私有冻结源码。三轮交替运行来源与通用实现，每个样本分别取中位数；集合和个案均按10%增量门槛评估。正式结果见 order_comparison.json。工具保留已完成轮次，不覆盖旧证据；不能在源码改变后把旧轮次与新轮次混合充当同一次验收。后续开发应冻结新的前后版本并新建独立运行目录，保留历史累计例外。

`tools/check_envelopes.py` 与 `tools/audit_extraction.py` 同样属于本次来源审计工具，需要私有快照。私有文件不提交 Git；通用测试中的包络公式、碰撞反例和受保护源码哈希不依赖这些文件。

阶段记录：来源与配置冻结完成 → 通用包络及公开读取器迁移完成 → Viewer 项目依赖移除完成 → 发现并修正旧 QRC 加载分支残留 → 算法独立安装/服务/Viewer 流程通过 → 八单三轮对照与原生图像核验通过。历史失败日志保存在 runtime，未计为通过项。

可复核的匿名原生帧：

![八份订单的全部托盘](images/all_pallets.png)

![单托36箱认可结果](images/case_08_p1.png)

这些是结果回放画面，不能代替硬约束重放和路径验证。单实例、设置、公共接口及模型变更记录分别见测试清单、技术基线和兼容性决策。
