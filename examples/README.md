# 示例与配置片段

开箱即用的任务书模板与各宿主 Agent MCP 配置片段：

- [`brief-template.md`](brief-template.md) — 高信噪比任务书模板（适用于 `gemini-app-run --brief` 或 MCP `dispatch`）
- [`antigravity-mcp.json`](antigravity-mcp.json) — Antigravity 配置片段（`~/.gemini/config/mcp_config.json`）
- [`codex-config.toml`](codex-config.toml) — Codex 配置片段（`~/.codex/config.toml`）
- [`cursor-mcp.json`](cursor-mcp.json) — Cursor 配置片段（`~/.cursor/mcp.json`）

> 提示：无需手动复制粘贴，直接运行 `bash scripts/setup-agent.sh --agent all` 即可自动探测本机 Python 路径并写入配置。
