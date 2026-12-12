# 变更日志 (Changelog)

本项目所有重要变更均记录于此。

## [1.1.0] - 2026-12-12

### 新增
- **一键多宿主接入脚本**（`scripts/setup-agent.sh`）：幂等接入 Antigravity、Codex（CLI & ChatGPT 桌面端）、Claude Code 与 Cursor，自动备份 `.bak` 并锁定绝对路径 `python3` 与完整 `PATH`。
- **20 项全链路体检工具**（`scripts/doctor.sh`）：自动检测 macOS 版本、CPU 架构、Python/`swiftc`、Gatekeeper 隔离属性、Gemini.app 状态、当前宿主应用 TCC 权限、已连目录、会话复用池、各宿主 MCP 实时握手以及可选 `desktop-commander` 网关。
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
