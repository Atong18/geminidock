# 变更日志 (Changelog)

本项目所有重要变更均记录于此。

## [Windows 0.1.0] - 2026-12-12

### 新增
- **Windows 版**（`windows/`）。原因：原项目依赖 macOS 辅助功能接口和 Gemini.app，在 Windows 上无法运行。
- 同时支持 Gemini 桌面端和网页端，用同一套后台界面接口操作，不抢焦点。窗口被遮住或最小化时也能工作。
- 任务书必须包含背景、目标、范围、验收标准，让没有上下文的 Gemini 也能开工。
- 项目文件随消息发送，改动按固定格式回传，由本机写入、备份并运行验收命令，不合格自动退回修改。原因：Windows 桌面端的「关联本地文件夹」尚未对所有账号开放，这样做也不需要公网隧道。
- 任务绑定对话 ID 和账号；相同任务不重复派发；发送过程中崩溃会先核对再决定是否重发；监督进程退出后自动接续。
- 多个 Agent 共用一个队列；多账号通过 `web:<浏览器用户>` 指定，各自排队。
- MCP 服务、命令行、宿主接入命令，以及基于模拟窗口的测试和 Windows CI。

macOS 版代码没有改动。

### 文档（2026-12-13）
- 重写 `windows/README.md`：安装步骤提前，新增「怎么触发」「多账号」「常见情况」三节，写明发给 Gemini 的内容，原理细节折叠。原因：原文没说清要不要输入 `/geminidock` 或 `@`，也没有添加账号的步骤。

### 发布前审查修复（2026-12-13）
原因：Codex 三轮审查发现多处在崩溃、并发、电脑睡眠或文件被占用时会出错的路径。每一类都补了测试。
- **不串会话**：发送前、点击前、确认时都核对对话 ID 和账号；两个浏览器用户同时首次启动时，按窗口标识认领各自的窗口（Chrome 和 Edge），读不到标识就不认领；崩溃接续和停止生成前同样核对。
- **不重复发送**：崩溃后在最近 12 个对话里查找，首轮和追问都一样，无法确认时转为 `needs_human`，不再自动重发；并发追问互不覆盖；同一批文件的不同写法视为同一任务。
- **监督接续**：被接续的任务重新排队，不会和后来的任务同时改一个目录；中断和排队的时间不计入时限；电脑睡眠后醒来的旧进程不能直接继续，要重新排队；任务再多也都会被巡检到。
- **写入**：改动先存计划再写入，失败整体撤回，崩溃后不会重复套用；写入前和每次重试前核对文件没有被别人改过，撤不回的文件保留备份并列出；任务取消或超时时撤回只写了一半的改动，只撤已经动过的文件，也不会影响之后的轮次；同一文件的不同大小写或链接写法合并处理；拒绝嵌套的 `.git` 目录和 Windows 保留名；临时文件不再使用固定名称。
- **窗口和进程**：桥接程序被强制结束后，窗口仍会恢复原位，位置在移动前就已记录；写入管道有时限；验收命令留下后台程序时不再卡住；取消任务会中断正在运行的验收命令。
- **隐私**：验收输出回传前抹掉密钥类环境变量值和常见令牌；录制的测试数据去掉了响应标识和多余内容。
- **MCP**：校验参数，缺少 `dir` 时拒绝；非法请求不再让服务退出；未知工具和协议版本按规范返回；`timeout_sec=0` 生效。
- **宿主接入**：Codex 配置只替换自己的一段并保留用户在其中加的设置，改完核对其他设置不变；Claude Code 接入失败会恢复原设置；写入配置一步完成。
- **命令行**：需要人工处理时返回退出码 17，不再空转；任务目录用自带的 `.gitignore` 隐藏，不再改仓库的 `info/exclude`。
- **测试**：临时文件集中到一个目录，跑完自动删除。原因：之前每次运行都会在系统临时目录留下几十个文件夹。

## [1.1.1] - 2026-12-12

### 修复与改进
- **多账号已连接目录隔离**（PR #1）：无依赖解析 Gemini.app `account_config`（protobuf field 4 `active_user_alias`），按当前激活账号严格隔离读取 `<user_alias>_connected_folders_bookmarks`，支持 `GEMINI_APP_RUN_USER_ALIAS` / `GEMINI_APP_RUN_ACCOUNT_CONFIG` 环境变量覆盖，并在 `check`、`resolve-mount`、`doctor.sh` 中展示当前账号。
- **修正硬件与系统最低要求**：对齐官方 `/Applications/Gemini.app` 限制，明确仅支持 Apple Silicon (`arm64`) 与 macOS 15 (Sequoia)+；在 `install.sh` 与 `doctor.sh` 中加入架构与系统版本强校验。
- **补全核心文档与 FAQ**：在 `README.md` 与 `README.en.md` 新增工作原理与风控合规说明（明确非反代、不抓包）、模型思考强度限制与推荐分工表，并补齐合盖保活、多账号、默认模型切换、命令自动授权、并发与代理等高频 FAQ。
- **CI 稳定性与仓库卫生**：放宽 `test_conv_not_found_marks_app_state_lost_after_threshold` 的总超时窗口消除云端 Runner 抖动；将本地 `input/` 加入 `.gitignore`。

## [1.1.0] - 2026-12-12

### 新增
- **Agent 配置脚本**（`scripts/setup-agent.sh`）：自动配置 Antigravity、Codex（CLI & ChatGPT 桌面端）、Claude Code 与 Cursor，修改前自动备份 `.bak` 并锁定绝对路径 `python3` 与完整 `PATH`。
- **环境检查脚本**（`scripts/doctor.sh`）：检查 macOS 版本、CPU 架构、Python/`swiftc`、Gatekeeper 隔离属性、Gemini.app 状态、当前宿主应用 TCC 权限、已连目录、会话复用池、各宿主 MCP 实时握手以及可选 `desktop-commander` 网关。
- **一键干净卸载脚本**（`uninstall.sh`）：支持 `--dry-run` 与 `--all`。
- **GitHub Actions macOS CI**（`.github/workflows/ci.yml`）：自动校验 Swift 编译、Shell 语法与 Bash 3.2 UTF-8 安全、系统 Python 3.9 MCP 握手与全量单元测试。
- **完整中文优先文档体系**：默认中文 `README.md`、英文 `README.en.md`、四篇专题手册（`docs/setup.md`、`docs/agents.md`、`docs/network-mcp.md`、`docs/reference.md`）及 `examples/`。

### 修复
- **兼容 macOS 系统自带 Python 3.9**：为 `gemini-app-run`、`mcp_server.py`、`run_status.py` 补充 `from __future__ import annotations`，解决系统 `/usr/bin/python3`（3.9.6）报 `TypeError` 的问题。
- **修复 GUI 宿主极简 `PATH` 问题**：`mcp_server.py` 子进程自动补齐 `/opt/homebrew/bin`、`/usr/local/bin` 与 `~/.local/bin`。
- **跨架构（Apple Silicon / Intel）与 Gatekeeper 兼容**：`install.sh` 与 `gemini-app-run` 新增 `lipo -archs` 架构校验与临时文件原子重编，彻底规避下载包继承 `com.apple.quarantine` 弹窗。
- **修复 `ax_helper.swift` macOS 14+ 废弃警告**，实现 0 警告编译。
- **修复 macOS Bash 3.2 `set -u` 隐患**：修复 `install.sh` 中 `$CHECK_RC` 紧跟中文标点触发 `unbound variable` 的问题，并全量加固所有 Shell 脚本。
- **修复 `desktop-commander` 触发 `RegisterDevice code=13`**：在 `setup-mcp.sh` 内置 Schema 清洗包装器（17 核心工具、~9.6KB）并生成 `dc-bridge.sh`。

## [1.0.0] - 2026-12-11

### 新增
- 初始版本：零弹窗复用会话池派发引擎（`gemini-app-run`）、原生 Swift 辅助功能助手（`ax_helper.swift`）、stdio MCP 服务（`mcp_server.py`）、安装脚本（`install.sh`）与 `desktop-commander` 网关脚本（`setup-mcp.sh`）。
