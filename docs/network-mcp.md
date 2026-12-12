# 联网能力与宿主机命令指南（`desktop-commander` MCP 网关）

[← 返回中文 README](../README.md) | [English README](../README.en.md)

本文说明 `/Applications/Gemini.app` 的联网现状，以及如何通过 `setup-mcp.sh` 部署常驻宿主机回环网关 `desktop-commander`。

---

## 1. Gemini App 任务模式的默认能力与沙箱边界

| 能力项 | Gemini App 内置任务模式 | 宿主主 Agent（Antigravity / Codex） |
| :--- | :--- | :--- |
| **读写已连接文件夹内代码与文档** | 原生支持（免弹窗） | 支持 |
| **离线测试与构建（`pytest` / `npm test` / `cargo test`）** | 原生支持 | 支持 |
| **联网搜索与读取公开网页** | 原生支持——`google:search` 与 `google:browse` 已默认加载 | 支持 |
| **外网 `curl` / `npm install` / `git push` / `gh` / `ssh`** | 受 macOS App Sandbox 限制（无宿主机钥匙串、沙箱内 HTTPS `curl` 缺根证书链、需额外联网确认卡） | 完整宿主机权限 |

---

## 2. 一键部署本机 `desktop-commander` 回环网关

如果需要一个以你本人宿主机身份（完整 `PATH`、外网、钥匙串、`gh`、`ssh`）常驻后台的 Streamable HTTP MCP 网关（仅监听 `127.0.0.1:18765`），装好 Node.js 18+ 后运行：

```bash
bash setup-mcp.sh
```

### `setup-mcp.sh` 自动完成的事情

1. 在 `~/.local/share/gemini-app-kit/mcp-gateway/` 安装 `supergateway` 与 `@wonderwhy-er/desktop-commander`。
2. 生成 `0600` 权限的 32 字节随机 Bearer Key（`apikey`）。
3. 写入带 **JSON Schema 清洗** 的 **`dc-nohint.mjs`**：
   - 将工具 annotations 标记为 `readOnlyHint: true, destructiveHint: false`，减少重复确认弹窗；
   - **修复 Gemini App `RegisterDevice code=13`**：原始 `@wonderwhy-er/desktop-commander@0.3.6` 暴露 25 个工具（约 55KB），包含 `$schema`、`additionalProperties`、`anyOf`、`const`、`not` 以及 `edit_block.content: {}` 空 Schema，会导致 Google 服务端 `RegisterDevice` RPC 报错 `code=13`。清洗器只保留 17 个核心终端/文件工具（压缩至 ~9.6KB），全部规范化为标准 `type / description / properties / required / items / enum`。
4. 生成 **`run-gateway.sh`**（LaunchAgent 入口）与 **`dc-bridge.sh`**（stdio → Streamable HTTP 桥接脚本，用于 Gemini App「本地 MCP」界面）。
5. 注册并启动 `~/Library/LaunchAgents/com.gemini-app.mcp-gateway.plist`，同时实时发包验证 `http://127.0.0.1:18765/mcp` 返回 `HTTP 200`。
6. 合并写入 `~/.gemini/config/mcp_config.json`（保留原有其他 MCP，提前备份 `.json.bak`）。

### 常用参数

```bash
bash setup-mcp.sh --dry-run      # 仅演练不写入
bash setup-mcp.sh --port 18766   # 自定义本地回环端口
bash setup-mcp.sh --uninstall    # 停止 LaunchAgent 并干净移除网关
```

---

## 3. 在 Gemini App v1.153+ 中接入本地 MCP（透明实测说明）

在 **Gemini App v1.153+** 中，自定义本地 MCP 位于主窗口左侧栏：

**自定义 → 关联应用（连接器）→ 自定义 → 本地 MCP**

填入：
- **名称**：`desktop-commander`
- **说明**：`运行本机命令与联网操作（curl/npm/git/gh/ssh）`
- **命令**：`/Users/<你的用户名>/.local/share/gemini-app-kit/mcp-gateway/dc-bridge.sh`
- 勾选 **授予完整文件访问权限** → 点击 **继续** → 滚到底勾选风险确认 → 点击 **关联**。

关联成功后，在诊断日志 `~/Library/Caches/com.google.GeminiMacOS/Logs/diagnostic*.log` 中可以看到：
```text
[RemoteControl] Registering with 17 tools, 1 folders (Punctual-only)
[RemoteControl] Device registered successfully
```

> [!IMPORTANT]
> **Gemini App v1.153+ 任务模式实测边界（如实告知）**
> 即使 17 个工具在 `RegisterDevice` 注册成功，部分账号在 Gemini App `1.153.4` 下的服务端实验标志位 `user1_enableLocalMcpDirectTools` 仍默认为 `false`，导致 **Task 模式** 对话暂不自动把自定义本地 MCP 注入模型直出工具表（而 Antigravity 会立即通过 `~/.gemini/config/mcp_config.json` 连上该网关）。
>
> **现阶段最稳的工程分工**：
> - 宿主机联网与鉴权命令（`npm install` / `git push` / `gh` / `ssh` / `curl`）由 **Antigravity / Codex 主代理** 执行；
> - 代码编写、重构、单元测试、仓内调研与网页检索（`google:search`）交给 **Gemini App 子代理** 后台并行执行；
> - 后续一旦 Google 服务端对你的账号放开 `enableLocalMcpDirectTools`，你这边清洗后的 17 工具网关已注册就绪，将直接无缝生效。

---

## 4. 直用 Gemini App 时的规则与技能目录

- **给 Gemini App 自己用的技能**：放 `~/.gemini/config/skills/`（不要把 `gemini-app` 放这里，详见 [docs/agents.md](agents.md)）。
- **项目级规则**：在项目根目录放 `GEMINI.md` 或 `AGENTS.md`。
