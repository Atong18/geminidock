[简体中文](README.md) | **English**

# gemini-app-kit

[![macOS CI](https://github.com/hejingzhouai/gemini-app-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/hejingzhouai/gemini-app-kit/actions/workflows/ci.yml)
[![Platform: macOS 13+](https://img.shields.io/badge/macOS-13%2B%20(Apple%20Silicon%20%26%20Intel)-000000?logo=apple&logoColor=white)](docs/setup.md)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20(Zero%20Deps)-3776AB?logo=python&logoColor=white)](docs/setup.md)
[![Swift AX Helper](https://img.shields.io/badge/Swift-Native%20AX%20API-F05138?logo=swift&logoColor=white)](docs/reference.md)
[![MCP Ready](https://img.shields.io/badge/MCP-Stdio%20Server-10B981)](docs/agents.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Turn the native macOS **`/Applications/Gemini.app` (Task Mode)** into a zero-popup background CLI and MCP subagent — so **Antigravity**, **Codex (CLI & ChatGPT Desktop)**, **Claude Code**, or **Cursor** can delegate coding, refactoring, testing, and repo research to Gemini App in the background, collect `result.md`, and follow up inside the same conversation without stealing focus or interrupting your desktop.

---

## Architecture

```mermaid
flowchart LR
    A["Host Agent<br/>(Antigravity / Codex / Claude Code / Cursor)"] -->|"MCP stdio (dispatch / followup / status)<br/>or CLI (gemini-app-run)"| B["gemini-app-run<br/>(Python 3.9+, zero deps,<br/>fcntl fair lock + pool lease)"]
    B -->|"JSON IPC"| C["gemini-ax-helper<br/>(Native Swift AX API,<br/>0 focus steal / 0 popups)"]
    C -->|"Sidebar AXPress + AXValue"| D["/Applications/Gemini.app<br/>(Task Mode, mounted parent folder)"]
    D -->|"Reads brief.md,<br/>writes result.md + DONE"| E["<project>/.gemini-task/<id>/<br/>brief.md & result.md"]
    E -->|"Polled completion"| B
    B -->|"Returns result.md & conv_id"| A
```

---

## Quick Start (4 Steps)

```bash
# 1. Clone and install (compiles native Swift AX helper for Apple Silicon or Intel)
git clone https://github.com/hejingzhouai/gemini-app-kit.git
cd gemini-app-kit
bash install.sh --add-path

# 2. Wire up Antigravity / Codex / Claude Code / Cursor automatically
bash scripts/setup-agent.sh --agent all

# 3. Grant Accessibility permission in System Settings -> Privacy & Security -> Accessibility
#    Add ~/.local/share/gemini-app-kit/gemini-ax-helper AND your host app(s):
#    Antigravity.app / ChatGPT.app (Codex) / Warp.app / Terminal.app / Cursor.app
#    (If a host app was updated, remove it with '-' and re-add with '+')

# 4. Add your parent folder (e.g. ~/projects) in Gemini App Settings -> Tasks -> Connected Folders,
#    then pre-warm 2 reusable slots and verify:
gemini-app-run prepare-pool --dir ~/projects --count 2
bash scripts/doctor.sh
```

Restart your host app (`⌘Q` and reopen) to load the `gemini-app` MCP tools (`dispatch`, `followup`, `status`).

---

## Documentation

- [README.md](README.md) — 简体中文完整指南（默认）
- [docs/setup.md](docs/setup.md) — macOS 安装、Apple Silicon / Intel 兼容、Gatekeeper、TCC 权限矩阵与卸载指南
- [docs/agents.md](docs/agents.md) — Antigravity、Codex、Claude Code、Cursor 接入指南
- [docs/network-mcp.md](docs/network-mcp.md) — 联网能力、`desktop-commander` 网关与 Gemini App v1.153+ 说明
- [docs/reference.md](docs/reference.md) — CLI 命令、退出码、MCP Schema 与零弹窗架构原理
- [examples/](examples/) — 任务书模板与各宿主配置示例

## License

Released under the [MIT License](LICENSE).
