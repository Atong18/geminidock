# GeminiDock for Windows

[![Windows CI](https://github.com/Atong18/geminidock/actions/workflows/windows.yml/badge.svg?branch=windows)](https://github.com/Atong18/geminidock/actions/workflows/windows.yml)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B（零第三方依赖）-3776AB)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](../LICENSE)

让 Claude Code、Antigravity（agy）等主 Agent 把写测试、修 bug、改文档这类独立任务，派给本机已登录的 Gemini 桌面端或网页端在后台完成。目前已在 Claude Code 和 Antigravity 中实测可用；Codex、Cursor、Claude Desktop 按各自的标准 MCP 配置写入，尚未逐一实测。

主 Agent 把背景、目标、范围和验收标准整理成完整任务书交给 Gemini，本机程序在改动前留底、收回结果并运行验收命令，不合格就退回重改，最后由主 Agent 检查结果。直接操作本机已登录的官方窗口，不需要 API Key，也不抓包、不提取 Cookie。

![工作流程](../windows/assets/how-it-works.svg)

## 工作方式

- **桌面端直接修改本地目录**：在 Gemini 桌面端「设置 → 任务 → 已关联的文件夹」中只需添加过一个父目录（如 `D:\code`），本机任意位置的项目都能修改。项目在关联目录内就直接读写；项目在其他位置，程序自动在关联目录下建立 `geminidock-work\<项目名>-<编号>` 工作副本（跳过 `.env` 等密钥文件和超过 20 MB 的单文件，总计最多 300 MB），改完把允许范围内且期间未被改动的文件写回原项目并删除副本。输入框只发一句话指路 `.gemini-task/<任务ID>/brief.md`，不再往对话框粘贴大段代码。
- **网页端独立窗口与新界面附件**：在浏览器（优先 Chrome，未安装则用 Edge）中为指定账号开启独立窗口，不占用桌面端。遇到 Google 新版网页界面，安装一次自带的无权限扩展 `windows\extension`，超过 400 字的消息自动打包为 `.md` 附件发送，输入框里同样只留一句话。
- **基线对比验收与随时撤销**：发送前先在项目外留底，并在原项目上跑一遍验收命令记录基线；改完只有新增的失败才会退回重改（最多 3 轮，任务书点名要修的测试除外）。每次改动都会生成补丁，随时可用 `revert` 还原到任务开始前。
- **默认高档模型与对话自动命名**：发送前自动切换模型（默认 `Carbon/Neon`，即优先 Carbon、不可用时回退 Neon，也支持按任务指定 `Helium` 等），核对未切换成功则不发送；同时选择当前可用的最高思考等级（无「高」档时照常发送并在结果中注明）。每个任务带有任务名，首次回复完成后自动将对应的 Gemini 对话重命名为该任务名，便于在侧边栏区分。
- **后台运行、窗口避让与断流恢复**：全程后台操作控件，不动鼠标、键盘和剪贴板。正在使用的窗口会自动避让（未发出的任务转给其他账号，3 分钟内不再派入；无其他可用账号时才等待窗口空闲）；系统锁屏时自动暂停且不计入超时；页面 3 分钟无响应自动刷新重开，未送达的消息重发一次。每个任务绑定各自的对话 ID 和账号，进程重启后先核对历史记录再接续，不串会话、不重复派发。

![桌面端本地目录与工作副本](../windows/assets/folder-workcopy.svg)

## 快速开始

需要 Windows 10/11、Python 3.10 以上，以及已登录的 Gemini 桌面端，或已登录 `gemini.google.com` 的 Chrome / Edge。使用桌面端关联本地文件夹还需 Windows 11 24H2 以上和个人 Google 账号。

```powershell
git clone -b windows https://github.com/Atong18/geminidock.git
cd geminidock\windows
.\build.ps1                         # 用系统自带的 C# 编译器生成 bin\uia-bridge.exe
.\geminidock.cmd check              # 检查窗口、登录和任务模式，不发送消息
.\geminidock.cmd accounts           # 可选：扫描浏览器账号与套餐；桌面端用户去设置中关联一次代码目录
.\geminidock.cmd setup claude-code  # 接入宿主：antigravity / claude-code / codex / cursor / claude-desktop
```

`setup` 不能省略，执行后**必须重启主 Agent**，已打开的会话不会自动加载新工具（其他宿主可用 `.\geminidock.cmd setup print` 打印配置后手动粘贴）。

接入后直接用自然语言指派任务，无需输入斜杠命令或 `@`，句中点名 `geminidock` 即可：

- 单任务派发：`用 geminidock 让 Gemini 给 src/parser.py 补单元测试，跑通后告诉我。`
- 限定范围与验收：`用 geminidock 让 Gemini 修复 src/auth.py 的超时问题，只允许改 src/ 和 tests/，验收跑 python -m pytest -q tests/test_auth.py。`
- 多任务并行派发：`用 geminidock 把这三个模块的测试分别派给 Gemini，同时跑。`
- 原对话追问返工：`用 geminidock 在刚才那个任务里追问，再补上空输入和非法字符的测试。`
- 撤销改动：`用 geminidock 撤销刚才那个任务的改动。`

## 账号与运行配置

执行一次 `.\geminidock.cmd setup powershell` 后，在新开的 PowerShell 中输入 `geminidock` 或 `/geminidock` 打开交互配置，设置默认账号、运行位置、账号切换、并发策略、默认模型、免费账号与账号开关：

![终端交互配置](../windows/assets/settings-tui.svg)

多账号调度遵循以下规则：

- **套餐优先级与账号绑定**：默认账号设为 `自动（高套餐优先）` 时，按 `Ultra → Pro → Plus` 挑选空闲账号，`免费账号` 默认 `禁用`（可在配置中改为 `允许`）。默认账号绑定 Google 账号本身而非固定窗口，窗口切换为未识别账号后不再派入；工作账号或他人账号可用 `.\geminidock.cmd accounts --disable "web:Profile 9"` 停用。
- **推荐保持 `仅网页`、`固定单号`、`单号串行`**：`仅网页` 在浏览器独立窗口运行，不占用桌面端。Google 官方支持在开发者论坛说明过，同一台电脑上 `多号并行` 或 `多号轮换` 容易触发平台多号风控。
- **触发限额不自动换号**：任务启动后固定留在原账号（包括后续追问）。遇到额度或频率限制时直接报错，不会将同一任务换到其他账号重试。

## 桌面端任务模式的高思考强度

官方 Gemini 桌面端的任务模式默认固定为低思考强度，界面不提供档位选项。需要高思考档位时，可在桌面端无运行中任务时手动启用可选补丁：

```powershell
.\geminidock.cmd thinking on        # 解锁低、中、高三档并默认选高；off 用备份还原，status 查看状态
```

启用前会先将原版文件备份至 `%LOCALAPPDATA%\geminidock\gemini-original`，客户端更新后重新执行一次 `on` 即可。修改细节、数字签名变化及独立采用的 GPL-3.0-or-later 许可说明见 [桌面端思考强度说明](../windows/thinking/README.md)。

## 任务分工

| 适合派给 Gemini | 建议留给主 Agent |
| :--- | :--- |
| 指定几个文件的小改动、bug 修复 | 跨多文件的大重构、架构设计 |
| 补单元测试、类型标注、注释和文档 | 需要反复试错的复杂排障 |
| 阅读代码、梳理目录结构和日志 | 安装依赖、推送代码、登录服务器 |

## 更多说明

- **[Windows 完整使用说明](../windows/README.md)**：新界面扩展安装、常见情况排查、哪些内容会发给 Gemini、全部 MCP 工具与命令行参数、环境变量、工作原理
- [桌面端思考强度说明](../windows/thinking/README.md)
- [更新日志](../CHANGELOG.md)
- [macOS 版说明](../README.md)

本项目是 [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)（macOS）的 Windows 移植，沿用了它的任务约定和会话绑定思路，执行引擎按 Windows 重写；后台操作窗口的做法参考了 [PAImouxing/geminidock-win](https://github.com/PAImouxing/geminidock-win)，`windows/thinking/` 可选补丁改编自 [0-V-linuxdo/GGPP](https://github.com/0-V-linuxdo/GGPP)（该子目录单独采用 GPL-3.0-or-later，仓库其余部分为 [MIT](../LICENSE)）。本项目与 Google 没有关联；Gemini 改版后可能需要更新，请按账号的正常额度使用。
