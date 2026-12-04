# 佳佳卫龙纸箱混码项目

本分支根目录包含可独立安装的 Windows x64 定制项目。它包含离线整单算法、异步服务、带生产跟随功能的 Viewer，以及负责双工位和 PLC、视觉、机器人、RCS 通讯的 Host。

| 目录 | 用途 |
|---|---|
| algorithm/ | 定制算法源码、JSON 服务及本机演示配置 |
| viewer/ | Qt Quick 3D Viewer，试算、导入、回放及跟随 Host |
| host/ | 定制 Host、设备协议、调度、模拟器及 Host 测试 |
| examples/ | 合成订单、库调用，以及生成本机 Host 配置的脚本 |
| tests/ | 可由合成数据复现的算法、服务、Viewer 测试 |
| deployment/ | 算法服务的启动与管理脚本 |
| docs/schemas/ | 请求与结果的 JSON Schema |
| runtime/ | 安装后产生的设置、订单、任务、结果和缓存 |

## 通用基线和定制范围

项目分支基于通用默认分支提交 [e01cda2](https://github.com/A00LEI/General-Palletizing-Platform/commit/e01cda243d67f147639bcee89e6b798871e6b8c1)。共同算法来源可追溯到通用平台的提取提交 [ffe5edc](https://github.com/A00LEI/General-Palletizing-Platform/commit/ffe5edc)。本分支的首次项目快照来自原定制项目的本地源码。

本目录的算法与 Viewer 包为 3.0.0，算法策略为 completed_candidate_lifecycle_v7，质量规则为 complete-quality-v1.3，NDJSON 协议为 3，规划结果格式为 1.0。分支基线上的通用包为 3.1.0。请分别安装到专用虚拟环境，避免同名包互相覆盖。

- 算法保留项目自己的 packing.py、platform_completion.py 搜索实现，并保留 models.py、service.py、client.py、runtime_identity.py 的夹具模型、Excel 订单目录和服务接口行为。通用平台在提取后发展了独立支撑面搜索和末尾合垛，定制算法仍采用本项目当前源码。
- Viewer 的 host_link.py、live_status.py、qt_app.py 支持读取 Host 的生产状态并联动显示。
- host/pallet_host/ 是现场集成层，源码版本为 host-20261105-height-r3，工作台使用 24 字段机器人协议，包含重量和本次放置前的最高箱面 Z 值。现场版本和报文须按部署实际版本配套。
- 仓库样例使用合成数据和回环地址。RCS 地址、模板及站点为模拟占位值，PLC 模拟配置适用于本机。设备连接、接口参数和物料映射通过 Host 设置管理并存入本机 runtime。Viewer 参数保存在本地 viewer/ui_settings.json。

## 安装与启动

在 Windows x64 上使用 Python 3.9。首次获取项目时，在 PowerShell 中执行以下命令。

```powershell
git clone --single-branch --branch codex/project-jiajia-weilong https://github.com/A00LEI/General-Palletizing-Platform.git
cd General-Palletizing-Platform
```

以下命令均在克隆后的仓库根目录执行。

```powershell
py -3.9 -m venv .runtime
.\.runtime\Scripts\python.exe -m pip install -r requirements.txt
.\.runtime\Scripts\python.exe -m pip check
```

以合成订单执行一次规划，结果写入 runtime/results/example.json。

```powershell
.\.runtime\Scripts\python.exe examples/plan_order.py
```

算法服务默认监听 127.0.0.1:9000。端口如已被其他实例占用，先核对运行实例。Viewer 和 Host 支持复用由本项目配置启动的服务。

```powershell
.\.runtime\Scripts\python.exe deployment/service_control.py start --config algorithm/service_config.json
```

在另一终端从本项目目录运行需要的界面。Host 在“通讯设置”中按需手动连接设备。可用 Viewer 打开上面的 example.json 查看垛型。

```powershell
.\.runtime\Scripts\python.exe viewer/run_viewer.py
.\.runtime\Scripts\python.exe host/run_workbench.py
```

可预先生成回环配置模板。该命令要求目标文件尚不存在，避免覆盖已有设置。

```powershell
.\.runtime\Scripts\python.exe examples/write_host_templates.py
```

## 测试

```powershell
.\.runtime\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:QT_QPA_PLATFORM = 'offscreen'
.\.runtime\Scripts\python.exe -m pytest --confcutdir . -q
```

测试使用临时数据与本机回环服务。少量 Hsl SDK 依赖测试在缺少 SDK 时跳过，可通过 PALLET_TEST_HSL_DLL 指定自行准备的 DLL。依赖真实订单、内部基准工具、历史报告或旧快捷方式的用例留在原项目。公开用例覆盖合成订单的规划结果校验、算法服务、Viewer，以及双工位下发 24 字段报文和执行回执。
