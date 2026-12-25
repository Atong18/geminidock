# GeminiDock for Windows

让 Antigravity、Claude Code、Codex、Cursor 等主 Agent 把独立的活派给你的 **Gemini 桌面端**或 **gemini.google.com 网页端**，在后台写代码、补测试、改文档。改动由本机程序写回项目并运行验收命令，不合格就退回去改。

## 安装

需要 **Windows 10/11**、**Python 3.10 以上**，以及已登录的 Gemini 桌面端，或已登录 Gemini 的 Chrome / Edge。没有其他依赖。

Windows 版在 `windows` 分支，克隆时要带上 `-b windows`：

```powershell
git clone -b windows https://github.com/Atong18/geminidock.git
cd geminidock\windows
.\build.ps1                         # 用系统自带的 C# 编译器生成 bin\uia-bridge.exe
.\geminidock.cmd check              # 检查窗口、登录和任务模式，不发送消息
.\geminidock.cmd accounts           # 可选：识别浏览器里的账号，之后自动分配
.\geminidock.cmd setup antigravity  # 或 claude-code / codex / cursor / claude-desktop
```

**这一步不能省**：不运行 `setup`，主 Agent 里就没有这个工具，说什么都不会触发。`setup` 会保留原有设置，改配置文件前先备份。完成后必须重启宿主，已经开着的 agy 或 Claude Code 会话不会自动加载。其他宿主用 `setup print` 打印配置，自己粘贴。

接好后可以让主 Agent 列一下它的 MCP 工具，看有没有 `geminidock`；agy 也可以运行 `agy mcp list` 查看。目前在 agy 和 Claude Code 里实测可用；Codex、Cursor、Claude Desktop 按各自的标准配置写入，还没实测。

## 怎么触发

**用平常的话说就行，不需要输入 `/geminidock` 或 `@`。** 这个 MCP 服务只提供工具，由主 Agent 自己调用，没有斜杠命令，也没有 `@` 资源。

话里点名 `geminidock` 最稳，免得主 Agent 自己动手。下面几句可以直接照抄：

- **派活**：用 geminidock 让 Gemini 给 `src/parser.py` 补单元测试，跑通后告诉我。
- **限定范围和验收**：用 geminidock 让 Gemini 修复 `src/auth.py` 的超时问题，只允许改 `src/` 和 `tests/`，验收跑 `python -m pytest -q tests/test_auth.py`。
- **几件一起派**：用 geminidock 把这三个模块的测试分别派给 Gemini，同时跑。
- **指定账号**：用 geminidock 的 `web:Profile 3` 账号，让 Gemini 补全 `docs/api.md` 的接口说明。
- **返工**：用 geminidock 在刚才那个任务里追问，再补上空输入和非法字符的测试。
- **撤销**：用 geminidock 撤销刚才那个任务的改动。

第一次调用时，宿主可能会问你是否允许使用这个工具，允许即可。背景、目标、范围和验收标准由主 Agent 整理成任务书，你说得越具体，结果越准。

## 多账号

**浏览器里登录了就能用，自动分配，套餐高的优先。** 第一次要运行一条命令，让它认识这些账号：

```powershell
.\geminidock.cmd accounts
```

它会逐个打开 Chrome 的每个用户，读出套餐、当前模型和能不能用，看完就关掉自己打开的窗口，不发送消息；你正在用的、写了草稿的或没能关掉的会留着，并告诉你是哪些。每个账号约 10 秒，期间窗口会闪一下。结果类似这样，可用的在前，再按套餐从高到低：

```text
app               Ultra   ab***@gmail.com  模型 Carbon  可用
web:Profile 3     Pro     cd***@gmail.com  模型 Gemini Neon  可用
web:Default       Free    ef***@gmail.com  模型 Auto  可用
```

**分配规则**（没有点名账号的任务）：

1. 按 Ultra → Pro → Plus 的顺序选，同档选最空闲的。**免费账号和没读到套餐的账号不用**，点名也会被拒绝。
2. 每个账号同一时间只跑 1 个任务，免得一个窗口里来回切对话；同一个账号开了几个窗口也只算一份（只写 `web` 时不知道是谁，除外）。高档账号满了，新任务才用下一档；都满了就按先后排队。
3. 选中的账号没登录、弹出确认窗口或打不开，而且消息还没发出，就换下一个，并在结果的 `skipped_accounts` 里说明。卡住的账号先不接新任务；停在它上面等你处理的任务恢复后，它也跟着恢复，否则一小时后再试，或重新扫描立即恢复。
4. 任务开始后一直留在原账号，追问也一样。遇到额度限制会报失败，**不会为了绕过限额自动换号**。
5. 发送前会核对登录的还是不是扫描时的账号。换了账号就先不用它，重新扫描后才会参与分配。所有账号都用不了时会拒绝派活并说明原因，不会改用已停用的账号。

**添加账号**：在 Chrome 右上角头像里新建一个用户，登录 `gemini.google.com`，再运行 `.\geminidock.cmd accounts --rescan`，没扫描过的账号不会参与分配。换了套餐也这样刷新。这些也可以直接对主 Agent 说，例如「重新扫描 Gemini 账号」。

**不想让某个账号参与**：`.\geminidock.cmd accounts --disable "web:Profile 9"`，恢复用 `--enable`。已经排队但还没发出的任务也会避开它。停用的是这个入口：同一个 Google 账号在桌面端和几个浏览器用户里都登录了，要分别停用。工作账号或家人的账号建议停用，否则项目文件可能会发到那里。

**点名账号**：派活时说「用 `web:Profile 3`」，或说「用桌面端」。对应的 `surface` 取值：

| `surface` | 用哪个账号 |
| :--- | :--- |
| `auto`（默认） | 自动分配。没运行过 `accounts` 时，装了桌面端就用桌面端，否则用网页端 |
| `app` | 桌面端当前登录的账号，一次只有一个 |
| `web` | 浏览器最近使用的用户 |
| `web:Profile 3` | 指定的浏览器用户；默认用户写 `web:Default` |

其他要知道的：

- **模型**：每次发送前都会把模型切到 Carbon，用不了 Carbon 才用 Neon，并选最高的思考等级。切换后会核对，没切成就不发送。Pro 账号选 Carbon 会弹出升级广告，程序点「Not now」拒绝并改用 Neon，以后不再去点。这会改变该账号在 Gemini 里的默认模型。
- **弹窗**：升级广告、关联应用之类的推荐，程序会点「以后再说」或「不关联」关掉，你正在用那个窗口时不动。每个账号**第一次用任务模式**时弹出的「Hand off tasks to Gemini」说明，涉及把信息交给第三方，默认不替你同意：任务会停下，那个窗口的任务栏按钮闪烁，你点「Continue / 继续」后自动接着做。想让程序替你点，在宿主的 MCP 配置里给 geminidock 加环境变量 `GEMINIDOCK_ACCEPT_TASK_CONSENT=1`，重新运行 `setup` 不会抹掉它。
- **不打断你的对话**：窗口里你自己的对话还在生成时，程序会等它结束再开新对话；换了登录账号会在动页面之前发现。
- 桌面端和某个浏览器用户是同一个 Google 账号时，只算一个。
- 同一个浏览器用户里登录了多个 Google 账号时，只会用其中的默认账号。
- 装了 Chrome 就用 Chrome，没装才用 Edge。想改用 Edge，设置环境变量 `GEMINIDOCK_BROWSER`。

## 常见情况

| 现象 | 怎么处理 |
| :--- | :--- |
| 状态是 `needs_human` | 那个 Gemini 窗口的任务栏按钮会闪烁。按提示处理：登录、点确认、切回原账号，或打开指定的对话。处理完任务自动继续，等待时间不计入时限 |
| 提示没有「任务 / Task」模式 | 这个账号没有开通。取消任务，再用 `mode=chat` 重新派 |
| 提示你正在使用窗口，或输入框里有没发出的内容 | 切到别的窗口，把没发出的内容发出或清空，任务自动继续 |
| 提示「Gemini 实验性新界面」 | 这个账号的网页不接受后台填写，改用桌面端或别的账号 |
| 账号列表里显示「页面没有加载出来」 | 在那个 Chrome 用户里手动打开 `gemini.google.com` 看看，能正常对话后再 `accounts --rescan` |
| 一直「排队中」 | 可用的账号都已有任务在跑，或有任务正在改同一目录，等前面的完成 |
| 验收不过，或改动写不进去 | 会自动退回修改，最多 3 轮；仍不合格就标为 `failed`，可以追问继续改，也可以撤销。发送前会先在原样的项目上跑一遍验收命令，原本就失败的测试会告诉 Gemini，只有新增的失败才退回；任务书里点名要修的测试除外 |
| 提示额度或频率受限 | 等额度恢复后追问继续，或换个账号重新派 |
| 提示缺少 `uia-bridge.exe` | 在 `windows` 目录运行 `.\build.ps1` |

## 哪些内容会发给 Gemini

- **会发送**：任务书、项目文件列表（最多 400 条）、附上的文件，以及 Gemini 索要的项目内文本文件。
- **不发送，也不写入**：`.env`、私钥、`credentials`、`secrets.*` 等密钥凭据类文件，以及 `.git` 目录。
- **验收命令的输出会回传**，其中密钥类环境变量的值、常见令牌和私钥会先抹掉。
- 写在普通源码里的密钥不会被识别，附文件前请自己留意。

## 工具和命令行

| MCP 工具 | 用途 |
| :--- | :--- |
| `dispatch` | 派新任务，立即返回 `task_id`。缺少背景、目标、范围或验收标准会被退回 |
| `wait` / `status` | 等待结束；查看一个任务或最近 10 个任务的进度 |
| `followup` | 任务结束后，在原对话里追问或要求返工 |
| `cancel` / `revert` | 取消任务；把改过的文件恢复到任务开始前 |
| `accounts` | 列出可用账号的套餐、模型和忙闲；重新扫描、停用或恢复某个账号 |
| `check` | 检查一个账号的窗口、登录和任务模式，不发送消息 |

不经过主 Agent，直接在 PowerShell 里用也可以：

```powershell
.\geminidock.cmd template > brief.md       # 任务书模板
.\geminidock.cmd dispatch --dir D:\proj --brief brief.md --file "src/parser.py" --allow "src/**" --allow "tests/**" --check "python -m pytest -q"
.\geminidock.cmd followup <任务ID> "再补上空输入的测试"
.\geminidock.cmd status
.\geminidock.cmd revert <任务ID>
```

## 工作原理

Gemini 看不到这台电脑。本机程序把任务书和需要的文件放进消息发过去，再按固定格式解析回复、写入项目、运行验收。因此不需要公网隧道，桌面端和网页端用同一套流程。

<details>
<summary>几项关键保证</summary>

- **不串会话**：每条消息带任务 ID 和轮次，任务绑定 Gemini 的对话 ID 和账号，读取和发送前都先核对。填好内容后窗口若被切到别的对话，会清掉自己填的内容，稍后再发。
- **不重复派发**：同一目录、同一任务书在进行中只保留一份。点击发送前先记录，崩溃后先去最近的对话里找那条消息；无法确认是否发出时请你看一眼，不会自己再发一次。
- **改动要么全写入，要么全不写**：每轮改动先存成计划再写入。文件被占用时撤回本轮已写的部分；写到一半崩溃，接续时按计划补完。
- **持续监督**：每个任务有独立的后台进程，关掉宿主不受影响。进程意外退出后，其他任务或任何一次查询都会把它接上。Gemini 中途停下会催它继续，最多 2 次。
- **不打扰你**：不动鼠标、键盘和剪贴板。窗口被遮住或最小化时，只在操作的一两秒里停到屏幕最右侧露出 2 像素，随后恢复原位。

</details>

## 限制

- 任务模式思考较久，小任务通常要一两分钟；`mode=chat` 更快。
- 单条消息默认上限 10 万字符，单个文件上限 200 KB，不支持二进制文件。
- 网页端第一次打开窗口时会在前台闪一下。请不要把 Gemini 窗口放到别的虚拟桌面。
- 桌面端的「关联本地文件夹」还没有对所有账号开放，目前没有使用它。
- 界面文字支持简体中文、繁体中文和英文。Gemini 改版后可能需要更新 `gdock/page.py`。

## 环境变量

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `GEMINIDOCK_PARALLEL` | `1` | 每个账号同时进行的任务数 |
| `GEMINIDOCK_ACCEPT_TASK_CONSENT` | 不设置 | 设为 `1` 时，替你同意每个账号第一次用任务模式时的说明 |
| `GEMINIDOCK_PROMPT_CHARS` | `100000` | 单条消息的字符上限 |
| `GEMINIDOCK_BROWSER` | 自动查找 | 浏览器程序路径 |
| `GEMINIDOCK_MODELS` | `Carbon,Neon` | 允许的模型，靠前的优先；设为空则不切换模型 |
| `GEMINIDOCK_ALLOW_FREE` | 不设置 | 设为 `1` 才允许使用免费账号 |
| `GEMINIDOCK_STATE_DIR` | `%LOCALAPPDATA%\geminidock` | 任务状态目录 |

## 开发与来源

```powershell
python -m unittest discover -s tests       # 用模拟的 Gemini 窗口，不需要登录
```

`uia_bridge.cs` 提供读取窗口、点击、填写等基本操作；`gdock/` 里 `page.py` 识别界面，`gemini.py` 操作窗口，`accounts.py` 识别和挑选账号，`protocol.py` 定义收发格式，`workspace.py` 读写项目，`engine.py` 监督任务，`store.py` 保存状态。

这是 [GeminiDock](https://github.com/hejingzhouai/geminidock)（macOS）的 Windows 移植，沿用了它的任务目录、`DONE` 约定、会话绑定和自动续跑思路，执行引擎按 Windows 的情况重写。后台操作窗口的做法参考了 [geminidock-win](https://github.com/PAImouxing/geminidock-win)。
