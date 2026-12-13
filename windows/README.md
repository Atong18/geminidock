# GeminiDock for Windows

把 Windows 上的 **Gemini 桌面端**或 **gemini.google.com 网页端**变成后台子代理。Antigravity、Claude Code、Codex、Cursor 等主 Agent 通过 MCP 或命令行派活，本机程序负责送任务书、盯进度、写入改动、跑验收命令，不合格就退回原对话返工。

这是 [GeminiDock](https://github.com/hejingzhouai/geminidock)（macOS）的 Windows 移植。沿用了它的任务目录、末行 `DONE` 约定、会话绑定和自动续跑思路，执行引擎按 Windows 的情况重写。后台操作 Gemini 窗口的做法参考了 [geminidock-win](https://github.com/PAImouxing/geminidock-win)。

## 安装

需要 Windows 10/11、Python 3.10 以上，以及已登录的 Gemini 桌面端，或已登录 Gemini 的 Chrome / Edge。没有其他依赖。

```powershell
cd windows
.\build.ps1                                # 用系统自带的 C# 编译器生成 bin\uia-bridge.exe
.\geminidock.cmd check                     # 检查窗口、登录和任务模式，不发消息
.\geminidock.cmd setup antigravity         # 或 claude-code / codex / cursor / claude-desktop / print
```

`setup` 修改已有配置前会先备份，完成后重启宿主即可。

## 使用

在主 Agent 里直接说「让 Gemini 给 `src/parser.py` 补单元测试，跑通后告诉我」。命令行也可以：

```powershell
.\geminidock.cmd template > brief.md       # 任务书模板：背景、目标、范围、验收标准
.\geminidock.cmd dispatch --dir D:\proj --brief brief.md --file "src/parser.py" --allow "src/**" --allow "tests/**" --check "python -m pytest -q"
.\geminidock.cmd followup <任务ID> "再补上空输入的测试"
.\geminidock.cmd status
.\geminidock.cmd revert <任务ID>           # 把改过的文件恢复到任务开始前
```

| MCP 工具 | 用途 |
| :--- | :--- |
| `dispatch` | 派新任务，立即返回 `task_id`。缺少背景、目标、范围或验收标准会被退回 |
| `wait` / `status` | 等待结束，查看进度 |
| `followup` | 在原对话里追问或要求返工 |
| `cancel` / `revert` | 取消任务，撤销改动 |
| `check` | 检查环境 |

## 它怎么工作

**Gemini 看不到这台电脑。** 任务书、项目文件列表和你指定的文件会随消息发给 Gemini，它也可以索要更多文件。它按固定格式回传改动，本机程序核对后写入项目。因此不需要公网隧道，App 和网页用同一套流程。`.env`、私钥、凭据类文件不会发送，也不会被写入；验收命令的输出会回传给 Gemini，其中的密钥类环境变量值和常见令牌会先抹掉。

**不串会话。** 每条消息开头带任务 ID 和轮次，回复里要有对应的 `GDOCK-DONE` 结束行才算完成。任务绑定 Gemini 的对话 ID，每次读取和发送前先核对，不一致就切回去，切不回去就停下来提示。填好任务书到点击发送之间，如果窗口被切到别的对话，会清掉填写的内容，稍后再发。

**不重复分发。** 相同目录、相同任务书在进行中只会有一份。点击发送前先记录，中途崩溃后先去最近的对话里找那条消息，确认没发出才会重发；无法确认时会请你看一眼，不会自己再发一次。

**改动要么全写入，要么全不写。** 每轮改动先存成计划再写入。中途写不进去（例如文件被占用）会撤回本轮已写的部分；写到一半崩溃，接续时按计划补完，不会重复套用。

**持续监督。** 每个任务有独立的后台进程，宿主关掉也不受影响。进程意外退出后，其他任务或任何一次查询都会把它接上。Gemini 中途停下会催它继续，最多 2 次；改动写不进去或验收不过会退回修改，最多 3 轮。

**不打扰你。** 全程不抢焦点、不动鼠标键盘和剪贴板。窗口被遮住或最小化时 Chromium 会停止绘制，所以每次操作的一两秒里，窗口会停到屏幕最右侧只露 2 像素，随后恢复原来的位置和层级。你正在用 Gemini 窗口，或输入框里有没发出的内容时，它会等着。

**需要你处理的事不代劳。** 登录、条款、确认弹窗会让任务进入 `needs_human`，你处理完自动继续，等待时间不计入时限。

## 多 Agent 和多账号

多个 Agent 可以同时接入，任务统一排队。每个窗口默认同时跑 2 个任务，改同一目录的任务依次执行。

账号由派发时的 `surface` 指定，不会自动轮换：

| `surface` | 含义 |
| :--- | :--- |
| `auto` | 装了桌面端就用桌面端，否则用网页端 |
| `app` | 桌面端当前登录的账号 |
| `web` | Chrome / Edge 最近使用的用户 |
| `web:Profile 2` | 指定的浏览器用户，目录名见 `chrome://version` 的「个人资料路径」 |

不同账号有各自的窗口和队列，可以同时跑。追问时发现窗口换了账号会停下来提示。

## 限制

- 任务模式思考较久，小任务通常要一两分钟；`mode=chat` 更快。
- 单条消息默认上限 10 万字符，单个文件上限 200 KB，不支持二进制文件。
- 网页端第一次打开窗口时会在前台闪一下。请不要把 Gemini 窗口放到别的虚拟桌面。
- 部分账号的网页是 Gemini 实验性新界面，输入框不接受后台填写，`check` 会提示换账号或用桌面端。
- 桌面端的「关联本地文件夹」还没有对所有账号开放，目前没有使用它。
- 界面文字支持简体中文、繁体中文和英文。Gemini 改版可能需要更新 `gdock/page.py`。

## 环境变量

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `GEMINIDOCK_PARALLEL` | `2` | 每个窗口同时进行的任务数 |
| `GEMINIDOCK_PROMPT_CHARS` | `100000` | 单条消息的字符上限 |
| `GEMINIDOCK_BROWSER` | 自动查找 | 浏览器程序路径 |
| `GEMINIDOCK_STATE_DIR` | `%LOCALAPPDATA%\geminidock` | 任务状态目录 |

## 开发

```powershell
python -m unittest discover -s tests       # 用模拟的 Gemini 窗口，不需要登录
```

`uia_bridge.cs` 只提供读取窗口、点击、填写等基本操作；`page.py` 识别界面，`gemini.py` 操作窗口，`protocol.py` 定义收发格式，`workspace.py` 读写项目，`engine.py` 监督任务，`store.py` 保存状态。
