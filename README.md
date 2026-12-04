# 通用离线三维混合码垛平台

算法包、异步任务服务和 Qt Quick 3D Viewer。来自 2026-11-03 实际工作区提取，保留已认可的几何、搜索、质量及路径规则。通用包版本 3.1.0，NDJSON 协议 3，结果模式 1.0。

## 项目集合

点击项目名进入对应分支的根目录。

| 项目 | 适用场景 | 版本与文档 |
|---|---|---|
| [通用离线三维混合码垛平台](https://github.com/A00LEI/General-Palletizing-Platform/tree/codex/generic-platform) | Python 算法、异步任务服务、Qt Quick 3D Viewer | 3.1.0 · [使用说明](#本机使用) |
| [佳佳卫龙纸箱混码](https://github.com/A00LEI/General-Palletizing-Platform/tree/codex/project-jiajia-weilong) | 多 SKU 整单混码、三维回放和双工位生产调度，集成 PLC、视觉、机器人和 RCS | 算法与 Viewer 3.0.0 · [安装与启动](https://github.com/A00LEI/General-Palletizing-Platform/blob/codex/project-jiajia-weilong/README.md#安装与启动) |
| [半托与叠罗汉离线混码](https://github.com/A00LEI/General-Palletizing-Platform/tree/codex/project-arhat-mixed) | C# 整单规划半托和叠罗汉两个工位，提供 .NET Framework 4.8 接入示例与 WPF Viewer | 5.4.2 · [验收记录](https://github.com/A00LEI/General-Palletizing-Platform/blob/6a3bf4bffba8cf30e147ecc253021c7b5f502579/docs/acceptance.md) |

## 目录

| 目录 | 用途 |
|---|---|
| algorithm | 无 GUI 依赖的算法、公共数据契约、服务、可选履约预处理 |
| viewer | 订单编辑、参数、试算、结果导入导出、三维回放 |
| configs | 服务配置；默认回环端口 19000，与原项目隔离 |
| examples | 匿名订单和 Python/服务调用示例 |
| tests | 通用单元测试、流程测试、匿名固定订单与质量反例 |
| docs | 技术基线、规则目录、接口、决策与验收 |
| scripts | 启动入口 |
| tools | 回归与审计工具 |
| runtime | 设置、任务、结果、缓存、日志、私有来源证据；不提交 Git |

## 本机使用

本次已创建 `.venv`（Python 3.9.17），安装当前两个包及 PySide6 6.10.2。双击 `scripts/start_viewer.vbs` 可启动新平台 Viewer。此轮实施只运行隔离测试，没有启动日常使用的 19000 服务。正常打开 Viewer 后会核验并准备自己的服务；不会停止其他服务。

双击 `scripts/manage_service.vbs` 打开“算法服务管理”，点击“打开服务”“关闭服务”或“重启服务”。算法代码更新后使用“重启服务”，完成后 Viewer 会重新核验连接。关闭和重启会拒绝排队或运行中的任务；打开或关闭管理窗口本身不会改变服务状态。此入口支持当前 Windows 本机环境，详细边界见 [服务维护决策](docs/decisions/006-service-management.md)。

PowerShell 在本目录执行：

```powershell
.\.venv\Scripts\python.exe -B -m palletizing_viewer.main --data-dir .
.\.venv\Scripts\python.exe -B examples/library_call.py
.\.venv\Scripts\python.exe -B -m pytest -q
```

新环境使用 Python 3.9，先安装 `requirements-dev.txt`（开发测试工具），再安装 `viewer/requirements.txt` 与 `python -m pip install --no-build-isolation -e ./algorithm -e ./viewer`。仅调用算法可只安装 `algorithm/requirements.txt` 和 `./algorithm`，运行依赖只有 openpyxl 及其依赖。安装后的 Viewer 通过 `--data-dir` 指定独立数据目录。当前仅验证 Windows x64。

## 阅读顺序

1. [提取与夹具迁移决策](docs/decisions/001-extraction.md)
2. [技术基线](docs/baseline/technical-baseline.md)
3. [规则目录](docs/rules/catalog.md)
4. [接口与调用](docs/interfaces/api.md)
5. [验收记录](docs/acceptance/acceptance.md)
6. [复现步骤与原生画面](docs/acceptance/reproduction.md)

这不是任意规则编程器。新增项目优先使用已有参数；新增姿态、承压、重量动力学或设备模型需要独立扩展与验证。此轮没有生成部署包。

## 后续项目

通用平台维护分支为 `codex/generic-platform`。新项目可从选定的基线提交派生 `codex/project-项目代号` 分支，在分支根目录维护该项目的源码和使用说明，并在首页项目集合中登记入口。通用改进经完整回归后再纳入基线，设备通讯和客户业务放在该项目的适配层。原项目与本仓库没有 Git 目录、运行数据或服务进程的共享关系。
