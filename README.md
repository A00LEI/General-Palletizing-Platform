# 半托与叠罗汉离线混码算法 · C# 5.4.2

输入一张已扣除整托数量的订单，输出两个工位的分配、整单 SKU 呼叫顺序、箱位、中间托盘和执行步骤。上位机通过 `Palletizing.Core.dll` 调用算法。

本分支根目录就是 C# 项目。使用 Visual Studio 可直接打开 [Palletizing.Refactor.slnx](Palletizing.Refactor.slnx)。选择通用 Python 平台或其他实现，请返回[仓库首页的项目集合](https://github.com/A00LEI/General-Palletizing-Platform#项目集合)。

## 运行示例

在 Windows 上安装支持 `.slnx` 的 .NET SDK、.NET 8 桌面运行时和 .NET Framework 4.8 开发环境。在本目录运行以下 PowerShell 命令。

```powershell
dotnet build Palletizing.Refactor.slnx -c Release
dotnet run --no-build -c Release --project tests/Palletizing.SelfTest
dotnet run --no-build -c Release --project src/Palletizing.Cli -- plan --input samples/order.json --output result.json
dotnet run --no-build -c Release --project src/Palletizing.Viewer
```

打开 Viewer，导入 [合成订单](samples/order.json)，计算完成后可逐箱查看过渡点、箱位和任务顺序。Excel 用户可复制 [模板](templates/码垛订单输入模板.xlsx)，把“示例订单”中的两行复制到“订单输入”页。两种输入均应得到半托 12 箱、叠罗汉 6 箱。完整结果可参考 [示例输出](samples/example-plan.json)。

## 目录和接入

| 路径 | 用途 |
|---|---|
| `src/Palletizing.Core` | .NET Standard 2.0 核心算法，供 .NET Framework 4.8 等上位机直接引用 |
| `src/Palletizing.Testing`、`src/Palletizing.Cli` | 本地 JSON / Excel 适配和命令行入口，每次读取一张订单 |
| `src/Palletizing.Viewer` | .NET 8 WPF 订单编辑和三维回放，使用参数化托盘模型 |
| `tests/Palletizing.SelfTest`、`tests/Palletizing.Net48Smoke` | 公开回归测试与上位机调用示例 |
| `templates`、`samples` | 可填写的 Excel 模板、合成输入及预期输出 |

上位机在 `src/Palletizing.Core/bin/Release/netstandard2.0/` 取 `Palletizing.Core.dll`。分支记录完整的核心源码，公开版使用合成示例和可随源码运行的测试。算法与现场交付版本的对照结果见[验收记录](docs/acceptance.md)。

[算法决策与范围](docs/rules.md) · [上位机接口与坐标](docs/integration.md)
