**简体中文** | [English](README.en.md)

# GeminiDock

[![macOS CI](https://github.com/hejingzhouai/geminidock/actions/workflows/ci.yml/badge.svg)](https://github.com/hejingzhouai/geminidock/actions/workflows/ci.yml)
[![Platform: macOS 13+](https://img.shields.io/badge/macOS-13%2B%20(Apple%20Silicon%20%26%20Intel)-000000?logo=apple&logoColor=white)](docs/setup.md)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20(零第三方依赖)-3776AB?logo=python&logoColor=white)](docs/setup.md)
[![Swift AX Helper](https://img.shields.io/badge/Swift-原生%20AX%20API-F05138?logo=swift&logoColor=white)](docs/reference.md)
[![MCP Ready](https://img.shields.io/badge/MCP-Stdio%20Server-10B981)](docs/agents.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

把 macOS 本机原生 **`/Applications/Gemini.app`（任务 / Task 模式）** 封装成纯后台、零弹窗的命令行工具与标准 MCP 子代理服务——让你的 **Antigravity**、**Codex（CLI 与 ChatGPT 桌面端）**、**Claude Code** 或 **Cursor** 可以直接在后台把编码、重构、写测试、仓内调研等独立任务派给 Gemini App 执行，自动回收 `result.md` 并在同一对话内追问，全程不抢前台、不盖窗口、不动鼠标键盘。

---

## 工作原理

```mermaid
flowchart LR
    A["宿主主 Agent<br/>(Antigravity / Codex / Claude Code / Cursor)"] -->|"MCP stdio (dispatch / followup / status)<br/>或 CLI (gemini-app-run)"| B["gemini-app-run<br/>(Python 3.9+, 零依赖,<br/>fcntl 公平锁 + 会话槽位租约)"]
    B -->|"JSON IPC"| C["gemini-ax-helper<br/>(原生 Swift AX API,<br/>0 抢焦点 / 0 弹窗)"]
    C -->|"侧边栏 AXPress + AXValue"| D["/Applications/Gemini.app<br/>(任务模式, 已连项目父目录)"]
    D -->|"读 brief.md,<br/>写 result.md + DONE"| E["<项目目录>/.gemini-task/<id>/<br/>brief.md & result.md"]
    E -->|"本机轮询验收"| B
    B -->|"返回 result.md 与 conv_id"| A
```

---

## 核心特性

- **真后台、零弹窗、零打断**：通过原生 Swift 辅助功能助手（`AXUIElement`）配合预建的 **复用会话池（`conv_pool.json`）** 驱动 Gemini App——绝不抬升窗口（无 `AXRaise` / `activate`）、不弹 `ConnectedFolderNSMenu`、不动鼠标键盘、不改系统剪贴板。
- **四重防串话护栏**：
  1. `dispatch.lock` 下原子租用 `conv_id` 并绑定存活进程 PID，异常退出自动回收。
  2. 实时检查侧边栏「进行中 / 需要注意」状态与正文 `stop_button`，绝不打断在跑任务或借用用户私聊。
  3. 完整规范路径消歧，区分同名目录（如 `~/work` 与 `~/Projects/work`）。
  4. 独立 `.gemini-task/<task_id>/` 交接目录 + 强制新任务隔离声明。
- **多件并发**：仅 UI 投递瞬间串行持锁，发完即刻释放并各自轮询 `result.md`，多件任务在 Gemini 服务端并发运行。
- **长任务自愈**：自动点击标准工具运行确认卡（`要运行吗` / `Do you want to run`）；检测到提前停顿且末行无 `DONE` 时自动续跑；检测到响应明显变慢时自动重启恢复。
- **全形态 Mac 深度兼容**：
  - 同时支持 **Apple Silicon（M1–M4+ `arm64`）** 与 **Intel（`x86_64`）** Mac，本机 `swiftc` 原子编译，彻底规避下载包 Gatekeeper 拦截。
  - 原生兼容 **macOS 系统自带 `/usr/bin/python3`（3.9+）** 与 Homebrew Python 3.10–3.15，**零第三方 Python 依赖**。
  - 同时兼容 **简体中文** 与 **英文** 界面语言的 Gemini App。
  - 内置一键接入脚本（`scripts/setup-agent.sh`）与 20 项全链路体检工具（`scripts/doctor.sh`）。

---

## 环境前提

| 条件 | 说明 |
| :--- | :--- |
| **系统** | macOS 13 (Ventura) 及以上（兼容 Apple Silicon 与 Intel） |
| **Gemini 桌面版** | 已安装并登录 `/Applications/Gemini.app`，且账号已开通 **任务（Task）模式** |
| **Python** | macOS 自带 `/usr/bin/python3`（3.9+）或 Homebrew Python 3，无需安装任何 pip 包 |
| **Xcode CLI Tools** | Apple Silicon 强烈建议安装（本机编译可彻底避免 Gatekeeper 拦截）；**Intel Mac 必装**（`xcode-select --install`） |
| **Node.js 18+** | 可选，仅在需要配置本地 `desktop-commander` HTTP MCP 网关（`setup-mcp.sh`）时需要 |

---

## 四步快速上手

### 第 1 步：下载并安装核心程序

```bash
git clone https://github.com/hejingzhouai/geminidock.git
cd geminidock
bash install.sh --add-path
```

> [!TIP]
> `install.sh` 会把核心文件安装到 `~/.local/share/geminidock`，使用本机 `swiftc` 按你的 CPU 架构全新编译 `gemini-ax-helper`（天然无 `com.apple.quarantine` 隔离标记），并创建 `~/.local/bin/geminidock` 与 `~/.local/bin/gemini-app-run` 两条命令软链（完全等价）。即使你是通过浏览器 / 飞书 / 微信下载的压缩包，只要本机有 `swiftc`，就不会遇到「Apple 无法验证恶意软件」的拦截弹窗。

### 第 2 步：一键接入你的宿主 Agent

一条命令完成 MCP 配置、Skill 安装与规则写入（修改已有配置文件前自动生成 `.bak` 备份，支持重复幂等执行）：

```bash
# 自动检测并一次性接入本机所有已安装宿主（Antigravity / Codex / Claude Code / Cursor）：
bash scripts/setup-agent.sh --agent all

# 或按需单独接入：
bash scripts/setup-agent.sh --agent antigravity
bash scripts/setup-agent.sh --agent codex
bash scripts/setup-agent.sh --agent claude
bash scripts/setup-agent.sh --agent cursor
```

执行完成后，**按 `⌘Q` 完全退出并重新打开**对应的宿主应用（Antigravity / ChatGPT 桌面端 / Cursor），让新的 `gemini-app` MCP 生效。

> [!NOTE]
> `setup-agent.sh` 会把通用 Skill 装到 `~/.agents/skills/gemini-app/SKILL.md`（并为 Codex 建软链），**刻意不放入 `~/.gemini/config/skills/`**——因为 Gemini App 自身会读取 `~/.gemini/config/skills/`，放在那里会导致 Gemini App 误读「派活给自己」的 Skill。

### 第 3 步：授予 macOS 辅助功能权限（仅需一次）

打开 **系统设置 → 隐私与安全性 → 辅助功能**（或在终端直接运行 `open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"`），添加并开启以下开关：

1. **`~/.local/share/geminidock/gemini-ax-helper`**
   *快捷技巧*：终端运行 `open -R ~/.local/share/geminidock/gemini-ax-helper`，直接把 Finder 里选中的文件拖进「辅助功能」列表即可。
2. **实际发起调用的宿主应用**（用到哪个勾哪个）：
   - **Antigravity**：`/Applications/Antigravity.app`
   - **Codex（ChatGPT 桌面端）**：`/Applications/ChatGPT.app`
   - **终端里跑 Codex CLI / Claude Code**：`Warp.app` / `iTerm.app` / `Terminal.app` / `Visual Studio Code.app`
   - **Cursor**：`/Applications/Cursor.app`

> [!IMPORTANT]
> **高发踩坑（应用更新后旧签名失效）**：如果宿主应用（如 `Antigravity.app`）本来就在「辅助功能」列表里且开关已打开，但体检仍报退出码 `10`，这是因为应用升级后代码签名变化导致 macOS TCC 拒绝了旧记录。请选中该应用点左下角 **`-` 删除**，再点 **`+` 重新添加**并打开开关，立刻生效。

### 第 4 步：连接项目父目录、预建槽位并一键体检

1. 打开 `/Applications/Gemini.app` → **设置 → 任务 → 关联的文件夹**，添加你的顶层项目父目录（例如 `~/projects` 或 `~/work`）。连一次父目录后，下面所有子仓库都会自动命中，无需逐个连接。
2. 预建 2 个后台复用会话槽位，并运行 20 项全链路体检：

```bash
gemini-app-run prepare-pool --dir ~/projects --count 2
bash scripts/doctor.sh
```

看到 **`体检汇总: PASS=... WARN=0 FAIL=0`** 即表示全部配置就绪！

---

## 日常使用

### 方式 A：通过 MCP 口头指挥（推荐，Antigravity / Codex / Claude Code / Cursor 通用）

直接在主 Agent 对话框里说即可：

- *「让 Gemini App 去 `/Users/me/projects/my-app` 帮我给 `src/parser.py` 补齐单元测试并跑通，做完给我总结。」*
- *「在刚才那个 Gemini App 对话里追问一下，再补上空输入的边界测试。」*
- *「查一下 Gemini App 现在有没有在跑的任务。」*

`gemini-app` MCP 暴露 3 个工具：

| MCP 工具 | 参数 | 用途 |
| :--- | :--- | :--- |
| `dispatch` | `dir`, `brief_text`, `timeout`（分钟，默认 `15`） | 派发新任务并等待完成，返回 `{ result_path, conv_id, result }` |
| `followup` | `conv_id`, `dir`, `text`, `timeout` | 在同一对话 `conv_id` 内追问续做 |
| `status` | `all`（布尔值，默认 `false`） | 查看当前在跑与历史任务状态 |

### 方式 B：通过 CLI 直接调用（`gemini-app-run`）

```bash
# 1. 派一件活并等待结果（退出码 0 时 stdout 最后一行打印 result.md 绝对路径）
gemini-app-run --dir ~/projects/my-app --brief examples/brief-template.md --timeout 20

# 2. 在同一对话里追问
gemini-app-run --dir ~/projects/my-app --conv-id <conv_id> --brief /tmp/followup.md

# 3. 查状态 / 查槽位 / 查挂载 / 环境自检
gemini-app-run status --all
gemini-app-run pool-status
gemini-app-run resolve-mount --dir ~/projects/my-app
gemini-app-run check
```

---

## 联网与宿主机命令（可选）

- **联网检索与读网页**：Gemini App 任务模式已默认自带 `google:search` 与 `google:browse`，做资料调研无需额外配置即可直接联网。
- **本机 `desktop-commander` HTTP MCP 网关**：如需在宿主机常驻一个 `http://127.0.0.1:18765/mcp` 网关（已内置 17 工具 Schema 清洗，彻底修复 Gemini App `RegisterDevice code=13`，并自动生成 `dc-bridge.sh` stdio 桥接脚本），运行：

```bash
bash setup-mcp.sh
```

> [!NOTE]
> 关于 Gemini App v1.153+ 任务模式下自定义本地 MCP 的实测边界（`enableLocalMcpDirectTools`）以及主/子代理最佳分工方案，请查看 [docs/network-mcp.md](docs/network-mcp.md)。

---

## 常见问题与排障

| 现象 / 退出码 | 根因 | 解决方法 |
| :--- | :--- | :--- |
| **退出码 `10`**（缺少辅助功能权限） | 宿主应用或 `gemini-ax-helper` 未获 macOS TCC 授权，或宿主升级后旧授权失效 | 运行 `bash scripts/doctor.sh` 查看精确的当前宿主应用名，在「辅助功能」里添加；若已在列表里请先点 **`-` 删除再重加**，必要时 `⌘Q` 重启宿主应用。 |
| **系统弹窗「Apple 无法验证 gemini-ax-helper」** | 下载的压缩包预编译副本带 `com.apple.quarantine` 标记 | 运行 `xcode-select --install` 后重跑 `bash install.sh`，本机 `swiftc` 全新编译即可彻底消除。 |
| **退出码 `13`**（目录未连 / 无空闲槽位） | 项目目录不在 Gemini 已连接父目录内，或尚未预建槽位 | 先在 Gemini App「设置 → 任务 → 关联的文件夹」添加父目录，再运行 `gemini-app-run prepare-pool --dir <父目录> --count 2`。 |
| **退出码 `15`**（助手编译/运行失败） | Intel Mac 未装 `swiftc`，或二进制架构不匹配 | 执行 `xcode-select --install` 后重跑 `bash install.sh`。 |
| **GUI 宿主拉不起 `gemini-app` MCP** | GUI 应用默认最小 `PATH` 找不到 Homebrew Python，或系统 Python 3.9 语法不兼容 | 本仓库已原生兼容 Python 3.9+ 并自动注入完整 `PATH`；重新执行 `bash scripts/setup-agent.sh --agent <宿主>` 即可。 |
| **关联 `desktop-commander` 后日志报 `RegisterDevice code=13`** | 原始 25 工具（55KB）含 `$schema`/`anyOf`/空 `{}` 触发 Google 服务端校验报错 | 使用本仓库升级后的 `bash setup-mcp.sh`（清洗为 17 个标准工具、~9.6KB），在 Gemini App「自定义 → 连接器」移除旧项后重新关联即可看到 `Device registered successfully`。 |
| **退出码 `16` / `17` / `124`**（未写完 / 超时） | 对话提前停止无 `DONE` 或超过 `--timeout` | 先读已生成的 `result.md`，通过 `gemini-app-run status --all` 拿到 `conv_id` 后用 `--conv-id` 追问续跑。 |
| **跑久了 App 变慢** | 侧边栏对话过多或长会话内存积累 | `gemini-app-run` 会在耗时明显升高时自动重启恢复；平时也可手动重启 Gemini App 并清理旧对话。 |

---

## 安全与隐私边界

- **纯本地运行**：无遥测、不上传配置、不外传密钥。运行时状态仅保存在 `/tmp/gemini-app-run-state` 与 `<项目>/.gemini-task/`。
- **尊重 macOS 系统边界**：绝不绕过 macOS TCC 权限或 Gemini App 的 Security-Scoped Bookmark，辅助功能授权与文件夹连接均须用户本人在系统/App 界面中显式批准。
- **限定范围的自动确认**：仅在已租用的自动化任务会话中自动点击标准工具运行确认卡（`要运行吗` / `Do you want to run`），不会乱点其他系统弹窗或无关按钮。
- **仅限回环监听**：可选 `desktop-commander` 网关严格监听 `127.0.0.1`，并受 `0600` 权限的 32 字节随机 Bearer Key 保护。

---

## 详细文档导航

- [docs/setup.md](docs/setup.md) — macOS 完整安装手册（Apple Silicon / Intel、Gatekeeper、各宿主 TCC 权限矩阵、升级与卸载）
- [docs/agents.md](docs/agents.md) — Antigravity、Codex（CLI & ChatGPT 桌面端）、Claude Code、Cursor 接入与避坑指南
- [docs/network-mcp.md](docs/network-mcp.md) — 联网能力、`desktop-commander` 网关、Schema 清洗与 Gemini App v1.153+ 说明
- [docs/reference.md](docs/reference.md) — 全部 CLI 子命令、退出码、环境变量、MCP Schema 与零弹窗架构原理
- [examples/](examples/) — 开箱即用的任务书模板与各宿主 MCP 配置示例
- [CHANGELOG.md](CHANGELOG.md) — 版本变更日志

## 卸载

```bash
bash uninstall.sh          # 卸载核心程序、软链与可选 LaunchAgent
bash uninstall.sh --all    # 同时清理各宿主 Agent 中的 gemini-app MCP 与 Skill 配置
```

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
