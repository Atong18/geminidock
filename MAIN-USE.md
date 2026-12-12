# 把 Gemini App 当主力或增强联网能力（本地配置指南）

> 完整英文/进阶技术说明（含 Gemini App v1.153+ `RegisterDevice code=13` 修复原理与 Task 模式边界实测）见 [docs/network-mcp.md](docs/network-mcp.md)。

---

## 一、连本地文件夹（只能读写已连目录）

- **怎么连**：打开 `/Applications/Gemini.app` → **设置 → 任务 → 关联的文件夹**，添加你的顶层工作父目录（例如 `~/projects`、`~/work`）。
  - 验证命令：`gemini-app-run resolve-mount --dir ~/projects`
- **建议**：直接连顶级父目录，下面所有子仓库都会自动命中，不用逐个项目单独连。

---

## 二、联网检索与本机 `desktop-commander` 网关

- **默认已可联网检索**：Gemini App 任务模式内置 `google:search` 与 `google:browse`，做资料查询无需额外配置。
- **本机命令与联网网关（`setup-mcp.sh`）**：
  如需在宿主机通过 LaunchAgent 常驻 `http://127.0.0.1:18765/mcp` 网关（运行在你本人的 PATH、网络与钥匙串环境），装好 Node.js 18+ 后执行：
  ```bash
  bash setup-mcp.sh
  ```
  脚本会自动完成：
  1. 在 `~/.local/share/gemini-app-kit/mcp-gateway` 安装 `supergateway` 与 `@wonderwhy-er/desktop-commander`。
  2. 生成 `0600` 权限随机 Bearer Key（`apikey`）。
  3. 写入带 **JSON Schema 清洗** 的 `dc-nohint.mjs`（保留 17 个核心终端/文件工具、压缩至 ~9.6KB，剔除 `$schema` / `additionalProperties` / `anyOf` / 空 `{}`，彻底解决 Gemini App `RegisterDevice code=13` 报错）。
  4. 生成 `run-gateway.sh` 与 stdio 桥接脚本 `dc-bridge.sh`（可用于 Gemini App 主窗口「自定义 → 关联应用 → 连接器 → 自定义 → 本地 MCP」）。
  5. 注册常驻 LaunchAgent `~/Library/LaunchAgents/com.gemini-app.mcp-gateway.plist` 并自动做 HTTP 200 握手检查。
  6. 合并写入 `~/.gemini/config/mcp_config.json`（保留你原有的其他 MCP，自动留存 `.bak` 备份）。

> **重要实测说明（Gemini App v1.153+）**：即使 17 个工具注册成功（`Device registered successfully`），部分账号当前在 Task 模式下服务端开关 `enableLocalMcpDirectTools` 仍为 `false`，导致 Task 子代理暂不自动直出第三方本地 MCP。当前最稳的分工是：由 **Antigravity / Codex 主代理** 执行 `npm install` / `git push` / `gh` / `ssh` 等宿主机联网命令，把编码、重构、本地测试与网页搜索（`google:search`）派给 **Gemini App 子代理**。

---

## 三、规则与技能文件放哪里

- **给宿主 Agent（Antigravity / Codex）用的 `gemini-app` Skill**：放在 `~/.agents/skills/gemini-app/`（运行 `bash scripts/setup-agent.sh --agent all` 会自动处理），**不要**放到 `~/.gemini/config/skills/`，避免 Gemini App 自己误读导致套娃。
- **给 Gemini App 自己用的技能**：放 `~/.gemini/config/skills/`。
- **项目规则**：在具体项目根目录放 `GEMINI.md` 或 `AGENTS.md`。
