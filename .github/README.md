# GeminiDock for Windows

[![Windows CI](https://github.com/Atong18/geminidock/actions/workflows/windows.yml/badge.svg?branch=windows)](https://github.com/Atong18/geminidock/actions/workflows/windows.yml)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B（零第三方依赖）-3776AB)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](../LICENSE)

**让 Claude Code、agy（Antigravity）等主 Agent，把独立的活派给你自己的 Gemini 在后台完成。** 这两个已实测；Codex、Cursor 按标准 MCP 配置接入，还没实测。

写测试、修 bug、改文档这类事，交给已登录的 Gemini 桌面端或网页端。改动自动写回项目并运行验收命令，不合格就退回去改，主 Agent 最后检查结果。

## 特点

- **桌面端、网页端都能用**：直接操作已登录的 Gemini 窗口，不需要 API Key，也不抓包、不提取 Cookie。
- **多账号自动分配**：自动读出每个账号的套餐，Ultra 优先，满了再用 Pro，免费账号不用。
- **只用最强的模型**：发送前切到 Carbon（没有才用 Neon）和最高思考等级，没切成就不发送。
- **任务书写得完整**：背景、目标、范围、验收标准缺一不可，没有上下文的 Gemini 也能开工。
- **自动验收和返工**：改动写入前先备份，验收不过会自动退回修改，也可以一键撤销。
- **不串会话、不重复派发**：每个任务绑定自己的对话和账号，中途崩溃会先核对再接着做。
- **不打扰你**：不动鼠标、键盘和剪贴板；你正在用 Gemini 窗口时会等你切走。

## 快速开始

需要 Windows 10/11、Python 3.10 以上，以及已登录的 Gemini 桌面端，或已登录 Gemini 的 Chrome / Edge。

```powershell
git clone -b windows https://github.com/Atong18/geminidock.git
cd geminidock\windows
.\build.ps1                         # 用系统自带的编译器生成辅助程序
.\geminidock.cmd check              # 检查 Gemini 能不能用，不发送消息
.\geminidock.cmd accounts           # 可选：识别浏览器里的账号，之后自动分配
.\geminidock.cmd setup claude-code  # 或 codex / cursor / antigravity / claude-desktop
```

**`setup` 这一步必须做**，做完要重启主 Agent，否则它根本看不到这个工具。之后用平常的话说就行，**不需要输入 `/` 命令或 `@`**：

> 用 geminidock 让 Gemini 给 `src/parser.py` 补单元测试，跑通后告诉我。

> 用 geminidock 把这三个模块的测试分别派给 Gemini，同时跑。

## 多账号怎么分配

每个 Chrome 用户登录一个 Google 账号，运行一次 `accounts`，它会列出能用的账号：

```text
app               Ultra   ab***@gmail.com  模型 Carbon  可用
web:Profile 3     Pro     cd***@gmail.com  模型 Gemini Neon  可用
web:Default       Free    ef***@gmail.com  模型 Auto  可用
```

之后没点名账号的任务自动选套餐最高的空闲账号，每个账号同一时间只跑 1 个，免费账号不参与。也可以点名账号，或停用不想参与的账号。遇到额度限制会如实报失败，**不会为了绕过限额自动换号**。

## 适合派什么

| 适合派给 Gemini | 建议留给主 Agent |
| :--- | :--- |
| 指定几个文件的小改动、bug 修复 | 跨很多文件的大重构、架构设计 |
| 补单元测试、类型标注、注释和文档 | 需要反复试错的复杂排障 |
| 阅读代码、整理结构 | 安装依赖、推送代码、登录服务器 |

## 更多

- **[完整说明](../windows/README.md)**：多账号规则、常见情况、哪些内容会发给 Gemini、命令行、工作原理、环境变量
- [更新日志](../CHANGELOG.md)
- [macOS 版说明](../README.md)

本项目是 [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)（macOS）的 Windows 移植，沿用了它的任务约定和会话绑定思路，执行引擎按 Windows 重写。与 Google 没有关联；Gemini 改版后可能需要更新，请按账号的正常额度使用。
