# GeminiDock for Windows

让 Antigravity、Claude Code、Codex、Cursor 等主 Agent 把独立任务派给已登录的 Gemini 桌面端或 `gemini.google.com` 网页端，在后台写代码、补测试、改文档。改动由本机程序写回项目并运行验收命令，未通过时自动退回修改。

[安装与首次配置](#安装与首次配置) · [日常使用](#日常使用) · [桌面端与网页端工作方式](#桌面端与网页端工作方式) · [账号与运行配置](#账号与运行配置) · [模型与思考强度](#模型与思考强度) · [隐私与发送边界](#隐私与发送边界) · [工具与命令行参考](#工具与命令行参考) · [常见情况排查](#常见情况排查) · [工作原理与限制](#工作原理与限制)

![工作流程](assets/how-it-works.svg)

## 安装与首次配置

需要 Windows 10/11、Python 3.10 以上，以及已登录的 Gemini 桌面端，或已登录 Gemini 的 Chrome / Edge。不需要安装第三方 Python 包，也不需要 API Key。

Windows 版代码在 `windows` 分支，克隆时带上 `-b windows`：

```powershell
git clone -b windows https://github.com/Atong18/geminidock.git
cd geminidock\windows
.\build.ps1                         # 用系统自带的 C# 编译器生成 bin\uia-bridge.exe
.\geminidock.cmd check              # 检查窗口、登录状态和任务模式，不发送消息
.\geminidock.cmd accounts           # 可选：识别浏览器里的账号套餐，之后自动分配
.\geminidock.cmd setup antigravity  # 或 claude-code / codex / cursor / claude-desktop
```

**`setup` 这一步不能省，完成后必须重启宿主。** 不运行 `setup`，主 Agent 看不到这个工具，无法触发调用。`setup` 修改配置文件前会先生成 `.bak` 备份，并保留原有设置（包括你手动给 `geminidock` 添加的环境变量）；已经打开的 Antigravity（agy）或 Claude Code 会话不会自动加载新配置。其他宿主可运行 `.\geminidock.cmd setup print` 打印配置后自行粘贴。

如果使用 Gemini 桌面端执行任务，建议在桌面端关联一次常用代码目录：打开 Gemini 桌面端的「设置 → 任务 → 已关联的文件夹」，点「添加文件夹」，选择平时存放项目的父目录（如 `D:\code`）。这一步只能由本人操作一次；只要关联过任意一个文件夹，后续位于电脑其他路径的项目也会自动通过工作副本运行，无需逐个添加。

重启宿主后，可让主 Agent 列出当前可用的 MCP 工具，确认包含 `geminidock`；Antigravity 用户也可在终端运行 `agy mcp list` 查看。目前已在 Antigravity（agy）和 Claude Code 实测可用；Codex、Cursor、Claude Desktop 按各自的标准配置格式写入，尚未逐一实测。

## 日常使用

在主 Agent 对话中直接用自然语言描述任务即可，不需要在宿主对话框里输入 `/geminidock` 或 `@`。该 MCP 服务仅提供工具接口由主 Agent 调用，不包含宿主斜杠命令或 `@` 资源（PowerShell 终端里的 `/geminidock` 是本地交互配置命令，见下文）。

描述时点名 `geminidock` 最稳妥，避免主 Agent 自行在本地直接改代码。以下说法可直接使用：

- **派发任务**：用 geminidock 让 Gemini 给 `src/parser.py` 补单元测试，跑通后告诉我。
- **限定范围和验收**：用 geminidock 让 Gemini 修复 `src/auth.py` 的超时问题，只允许改 `src/` 和 `tests/`，验收跑 `python -m pytest -q tests/test_auth.py`。
- **拆开并行派发**：用 geminidock 把这三个模块的测试分别派给 Gemini，同时跑。每份是一条单独的对话，上下文互不干扰；主 Agent 也会按情况自己拆。
- **指定账号**：用 geminidock 的 `web:Profile 3` 账号，让 Gemini 补全 `docs/api.md` 的接口说明。
- **指定模型**：用 geminidock 指定 `Helium` 模型，让 Gemini 整理 `docs/api.md` 的参数表格。
- **指定任务名**：用 geminidock 派个任务，名称叫「修复登录超时」，……（不指定也会自动取名）。
- **追问与返工**：用 geminidock 在刚才那个任务里追问，再补上空输入和非法字符的测试。
- **撤销改动**：用 geminidock 撤销刚才那个任务的改动。

首次调用时宿主可能询问是否允许运行该工具，确认允许即可。Gemini 看不到你与主 Agent 的对话历史，背景、目标、范围和验收标准全部由主 Agent 整理进任务书（缺项或出现「如上所述」「刚才提到的」等指代词会被拦截提醒），要求写得越明确，执行结果越准确。

### 让主 Agent 的对话保持干净

主 Agent 的上下文主要不是被 geminidock 的返回占满的，而是派完活以后自己又把同一件事做了一遍、把成品整篇读回来，或者反复查进度。geminidock 从两头控制：

- **返回得少**：等待时只给一句进度，结束时只给摘要、验收结果和改动文件，完整报告留在 `result_path`。
- **说明里写明分工**：查资料、读大文件、写成稿、改代码都交给 Gemini；等待时在后台运行 `geminidock.py wait <task_id> …`，做完再被叫醒，不轮询；验收写成 `checks` 由本机跑，要改用 `followup`。

一条对话里已经堆了很多内容时，下一件不相关的活换一条新对话再派。

### 会话自动改名

每个任务都有一个任务名（`title`），主 Agent 未指定时自动截取目标的第一句话（最长 30 字）。发出的消息以任务名开头，例如「修复购物车合计（任务 0102-030405-a1b2c3-1）：帮我改一下这个项目……」。Gemini 完成首轮回复后，程序会将该条对话重命名为任务名，方便在侧边栏区分。每条对话只重命名一次，之后你手动修改的名称不会被覆盖。

## 桌面端与网页端工作方式

### 桌面端文件夹直改与自动工作副本

![桌面端关联文件夹与工作副本](assets/folder-workcopy.svg)

派发到桌面端的任务直接利用 Gemini 自带的「已关联的文件夹」读写本地项目，不在对话框内粘贴代码全文。输入框只发送一句路径指引，例如：

> 修复登录超时：先看 .gemini-task/0102-030405-a1b2c3/brief.md，按里面写的改这个项目。改完把结果写到同一个文件夹的 report-1.md。

任务书（`brief.md`）、返工说明（`round-2.md` 等）和交付报告（`report-1.md` 等）均存放在 `.gemini-task/<任务ID>/` 下（目录内自动生成 `.gitignore`，不影响 `git status`）。每次派发时，程序自动切换到任务模式、按完整路径挂载包含该项目的已关联文件夹（同名或父子嵌套目录不会混淆，上次挂载的其他目录会先清除），发送消息并在首轮结束后将对话重命名为任务名。

只要在 Gemini 桌面端「设置 → 任务 → 已关联的文件夹」里手动添加过一个目录（未关联任何目录时任务会暂停提示，添加后自动恢复），后续分两种情况自动处理：

- **项目位于已关联目录内**：Gemini 直接在原项目目录读写修改。
- **项目位于电脑其他路径**：程序自动在最外层的已关联目录下创建 `geminidock-work\<项目名>-<编号>` 工作副本供 Gemini 修改，完成后将改动同步回原项目并清理副本。密钥凭据类文件和超过 20 MB 的单文件不会拷入副本，副本总容量上限为 300 MB，优先拷入任务指定的文件。超出允许范围的改动、或运行期间你在原项目修改过的文件不会覆盖回原项目，会在结果报告中列出，Gemini 修改的版本保留在任务目录的 `left-out` 下。副本意外丢失时不会误判为删除原项目文件。

若 Gemini 要在联网的远程电脑上运行代码，会弹出授权框。默认停下来等你点；想自动同意，在交互配置里把「远程运行」改成「自动同意」，或运行 `geminidock settings --remote on`（`off` 改回）。它只在 geminidock 发起的对话里点「在此对话中允许」。开启后，对话里的项目内容可能被带到那台能联网的电脑上。主 Agent 不能通过 MCP 改这一项。

若 Gemini 在对话中弹出卡片请求搜索整台电脑，程序不会替你授权，而是直接回复指明项目所在的已关联文件夹位置并要求继续执行。

桌面端关联文件夹功能需要 Windows 11 24H2 以上版本和个人 Google 账号；欧洲经济区、英国、瑞士和尼日利亚暂不支持。关联记录按登录账号保存，桌面端切换账号后需重新关联一次。不支持该功能的环境会回退到与网页端相同的方式，将任务书与文件内容放入消息发送。

- **改动可随时撤销**：每次发送消息前先在项目外保存快照，每轮结束后对比实际变更文件并生成 `.gemini-task\<任务ID>\changes.patch`，可通过 `revert` 还原。超过 20 MB 的文件和被 `.gitignore` 忽略的文件不保存快照；若整个项目本身位于外层仓库忽略的目录（如 `tmp/` 下），仍正常保存快照并支持撤销。
- **范围外的变动只报告不覆盖**：指定了允许修改的路径（`allow`）时，范围外发生变化的文件仅在报告中列出，不会回滚或修改，避免覆盖你同时编辑的内容。

### 网页端独立窗口与新界面扩展

网页端无法直接访问本地磁盘，程序会通过浏览器（优先使用 Chrome，未安装时使用 Edge；可通过 `GEMINIDOCK_BROWSER` 指定路径）为对应账号打开独立窗口，将任务书、项目文件列表（最多 400 条）和附带文本文件发送给 Gemini，再按固定代码块格式解析回复、写入项目并运行验收命令。单条消息默认上限 10 万字符，单个文件上限 200 KB，不支持二进制文件；Gemini 需要补充查看其他文件时可在回复中声明索要，由本机自动补发（最多 5 轮）。

Google 正在为部分账号推送新版网页界面，其输入框会撤销后台直接写入的文本。这类账号安装一次内置的 `GeminiDock Helper` 扩展即可正常使用。安装后，超过 400 字的消息会自动打包为 `.md` 附件上传，上传完成后再触发发送，输入框内只保留一句提示，例如：

> 修复购物车合计（任务 0102-030405-a1b2c3-1）：帮我改一下这个项目，要求和文件都在附件里，按附件里说的格式回答。

上次中断残留在输入框内的任务附件会先自动清理；你手动添加的附件不会被移除。

在 `/geminidock` 交互配置的「默认账号」里选中需安装扩展的账号，按提示可打开该账号的 Chrome 窗口并复制扩展路径。手动安装共 3 步：

1. 打开该账号所在的 Chrome 用户窗口，地址栏输入 `chrome://extensions`，开启右上角「开发者模式」。
2. 点击「加载已解压的扩展程序」，选择仓库下的 `windows\extension` 目录。
3. 关闭已打开的 Gemini 窗口，运行 `.\geminidock.cmd accounts --rescan`。

该扩展仅在 `gemini.google.com` 运行，不申请浏览器权限、不联网、不存储数据，也不自动点击发送，只负责将 GeminiDock 写入隐藏中转框的内容填入输入框或转为页面附件。更新 GeminiDock 代码后，需在 `chrome://extensions` 页面点击该扩展的「重新加载」。每个使用新版网页界面的 Chrome 用户各装一次，旧版界面账号无需安装；未安装前自动分配会跳过该账号。

## 账号与运行配置

### 终端交互配置

![终端交互配置](assets/settings-tui.svg)

先将快捷命令写入 PowerShell 配置文件（只需执行一次）：

```powershell
.\geminidock.cmd setup powershell
```

之后在新开的 PowerShell（支持 Windows PowerShell 5.1 和 PowerShell 7）中运行 `geminidock` 或 `/geminidock` 打开交互配置界面。更改对后续新任务及排队中尚未发出的任务立即生效：

```text
GeminiDock

就绪 · 当前使用 abc@gmail.com（网页端）

  默认账号    abc@gmail.com
› 运行位置    [仅网页]  仅桌面端  网页优先  桌面优先
  账号切换    [固定单号]  故障时换  多号轮换
  并发策略    [单号运行]  多号并行
  同时任务    1 个  2 个  [3 个]  5 个  8 个
  默认模型    [Carbon/Neon]  仅 Carbon  仅 Neon  仅 Helium
  免费账号    [禁用]  允许
  远程运行    [每次询问]  自动同意
  账号开关    已启用 13 个
  重新扫描
  退出

仅网页：在浏览器独立窗口运行，不占用桌面端

↑↓ 移动   ←→ 切换（立即生效）   Enter 进入   Esc 退出
```

- **默认账号**：绑定的是 Google 账号本身而非固定窗口，不设置时显示为「自动（高套餐优先）」；若原窗口切换了其他账号登录，不会继续往该窗口派发。选中当前不可用的账号按 Enter，可按引导安装扩展或重新检测。
- **运行位置**：可选 `仅网页`、`仅桌面端`（默认）、`网页优先`、`桌面优先`。默认不打开任何浏览器窗口，派发时点名网页端也会改用桌面端；要用网页端，自己运行 `geminidock settings --where auto`，主 Agent 不能通过 MCP 改这一项。浏览器独立窗口与桌面端互不干扰；桌面端同一时间只能登录单个账号，若你日常在桌面端使用其他账号，选「仅网页」即可避开桌面端。设为「仅桌面端」配合「固定单号」时，若桌面端临时切到其他账号，任务会排队等待（每 30 秒检测一次），切回默认账号后自动恢复，无需重新扫描。
- **账号切换** 与 **并发策略**：建议保持「固定单号」（或「故障时换」）与「单号运行」。Google 官方支持在开发者论坛说明过，单机多账号同时发起请求在平台防滥用系统看来与多号轮换刷量难以区分，可能触发账号风控停用；「多号轮换」与「多号并行」均有此类风险。

也可不打开交互界面，直接通过命令行修改：`geminidock use abc`（支持邮箱片段、浏览器用户名、`web:Profile 2` 或 `app`）、`geminidock use auto`（恢复自动选择），或 `geminidock settings --rotate turns --where web`；也可直接对主 Agent 说「以后默认用 abc 这个账号」。完整邮箱地址仅在你本机终端显示，返回给主 Agent 的信息均做脱敏打码。

命令定义写入两个版本 PowerShell 的 `profile.ps1` 中 `# >>> geminidock >>>` 与 `# <<< geminidock <<<` 之间（写入前自动备份），移除时删除该段即可。若当前 PowerShell 策略禁止运行脚本，按终端提示先执行 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`。

### 多账号扫描与分配规则

![多账号分配与运行保护](assets/account-routing.svg)

浏览器各用户目录中已登录的付费账号均可参与分配。首次使用前运行一次扫描命令识别各账号套餐与可用状态：

```powershell
.\geminidock.cmd accounts
```

程序会逐个打开浏览器用户窗口读取套餐、当前模型与可用状态，读取后自动关闭新打开的窗口，不发送任何消息；你正在操作、留有草稿或附件、以及未能自动关闭的窗口会保留并在输出末尾列出。单个账号扫描耗时约 10 秒。输出结果按可用状态与套餐等级从高到低排列：

```text
app               Ultra   ab***@gmail.com  模型 Carbon  可用
web:Profile 3     Pro     cd***@gmail.com  模型 Gemini Neon  可用
web:Default       Free    ef***@gmail.com  模型 Auto  可用
```

未点名具体账号的任务，先遵循交互配置中的偏好，再按以下 5 条规则调度与保护：

1. **按套餐等级挑选**：优先级为 `Ultra → Pro → Plus`，同档选最空闲的（「多号轮换」下选最久未使用的）。免费账号和未读出套餐的账号默认禁用，直接点名也会被拒绝；可在交互配置中将「免费账号」改为「允许」。同一 Google 账号同时登录在桌面端和浏览器时只计为一份，默认优先使用浏览器独立窗口，不占用桌面端。单个浏览器用户内登录多个 Google 账号时，仅使用其中的默认账号。
2. **同时任务数与目录互斥**：桌面端用关联文件夹时，单个账号默认同时运行 3 个任务，可在交互配置的「同时任务」里改（Google 的上限是 15 个）；并行时主要看任务文件夹里的报告，每个对话约一分钟才打开看一次。网页端仍是一次 1 个，避免单窗口内频繁切换对话；同一账号打开多个窗口也只算一份（仅指定 `surface=web` 未指明具体用户目录时除外）。启用「多号并行」时，高档账号占满才使用下一档；默认「单号运行」一次只用一个账号，要用别的账号的任务排队。修改同一项目目录（或存在父子包含关系的目录）的任务，只有各自填了 `allow` 且范围互不重叠，或都是 `apply=false` 时才会同时运行，否则自动排队。
3. **故障跳过、1 小时冷却与 3 分钟窗口避让**：选中的账号未登录、弹出确认框或无法加载，且首条消息尚未发出时，自动改派下一个可用账号，并在结果的 `skipped_accounts` 中记录原因。异常账号暂停接新任务：停在该账号等待人工处理的任务恢复后随之恢复，否则冷却 1 小时后再试，或重新扫描立即恢复。你正在操作的窗口（前台活跃、输入框留有草稿或附件）也会自动让开：未发出的任务改派其他账号，且 3 分钟内新任务避开该窗口；无其他可用账号时才原地等待。窗口内你自己的对话仍在生成时，程序会等其结束后再新建对话。电脑锁屏时浏览器停止渲染，任务自动暂停且不计入超时，解锁后原号继续。
4. **会话绑定、3 分钟无响应刷新与限额保护**：首条消息发出后，任务及后续追问全程绑定原账号与原对话。触发额度或频率上限时直接报 `rate_limited` 失败，**不会为了绕过限额自动换号**。生成期间页面连续 3 分钟无任何进展（包含任务模式步骤变化）时自动刷新重开对话（后续刷新间隔按倍数递增）：回答仍在继续生成则接着等待；若对话未保存（常见于网络或代理闪断）则自动重发一次。若点击发送后始终无响应，或 Gemini 仅返回报错提示，只在本账号换新窗口或要求重做一次；仍失败则报错并让该账号冷却 1 小时，不会将同一条消息转给其他账号重试。
5. **操作前核对登录人与停用隔离**：每次操作页面与发送消息前均先核对当前登录账号。若窗口切换为以前扫描过的其他可用账号，直接继续使用（同步更新套餐并清除旧账号的模型锁定记录）；若切换为未扫描过的账号，或在别处已停用的账号，则跳过不用，重新扫描后才纳入分配。所有账号均不可用时直接拒绝派发并列出原因，不会启用已停用的账号。

**添加或刷新账号**：在 Chrome 右上角新建用户并登录 `gemini.google.com`，运行 `.\geminidock.cmd accounts --rescan`；未扫描过的账号不参与自动分配，变更套餐后同样通过该命令刷新。也可直接对主 Agent 说「重新扫描 Gemini 账号」。

**停用或恢复账号**：运行 `.\geminidock.cmd accounts --disable "web:Profile 9"`，恢复使用 `--enable`，排队中尚未发出的任务也会立即避开已停用入口。停用按窗口入口记录：同一 Google 账号在桌面端和多个浏览器用户中均已登录时，需分别停用。建议停用工作账号或共用浏览器用户，避免项目文件发往对应账号。

**单次指定账号**：派发时指定「用 `web:Profile 3`」或「用桌面端」，对应 `surface` 取值如下：

| `surface` | 对应入口 |
| :--- | :--- |
| `auto`（默认） | 按交互配置和套餐等级自动分配。默认只用桌面端 |
| `app` | 桌面端当前登录的账号，同一时间只有一个 |
| `web` | 浏览器最近一次使用的用户窗口 |
| `web:Profile 3` | 指定的浏览器用户目录；默认用户写 `web:Default` |

## 模型与思考强度

- **默认模型与按任务指定**：每次发送前默认先切换为 `Carbon`，当前账号不支持 `Carbon` 时回退 `Neon`，并自动选择模型菜单中最高的思考档位（有「高 / High / 极高 / Max」则选最高档；无该档位时照常发送，并在日志和 `result.md` 中注明）。除在交互配置修改全局「默认模型」（如 `Carbon/Neon`、`仅 Carbon`、`仅 Neon`、`仅 Helium`）外，也可在单次派发时用 `model` / `--model` 指定模型或逗号分隔的备选顺序（如 `Helium`、`Hydrogen` 或 `Carbon,Neon`；优先级：单任务 `model` > 交互配置 > 环境变量 `GEMINIDOCK_MODELS`）。切换后会核对页面当前模型，未切换成功或候选模型全部锁定时不发送消息。Pro 账号点击 `Carbon` 弹出升级提示时，程序自动点击「Not now / 以后再说」关闭提示、记录该账号锁定 `Carbon` 并改用 `Neon`，后续不再重复点击。切换模型会改变该账号在 Gemini 界面中的当前默认模型。
- **桌面端任务模式思考强度补丁**：官方 Windows Gemini 桌面端的任务模式默认固定低思考强度，不显示档位选择菜单。可按需运行以下命令解锁低、中、高三档并默认选中高档：

  ```powershell
  geminidock thinking status
  geminidock thinking on
  geminidock thinking off
  ```

  桌面端仍有活跃任务运行时会拒绝修改，避免中断任务；GeminiDock 不会自动打补丁，桌面端版本自动更新后重跑一次 `geminidock thinking on` 即可恢复。备份路径、实现方式及该目录单独采用的 GPL-3.0-or-later 许可说明见 [thinking/README.md](thinking/README.md)。
- **弹窗处理与首次任务模式确认**：升级提示、关联扩展推荐等常规弹窗，在窗口无人操作时由程序自动点击「以后再说」或「不关联」关闭；你正在操作该窗口时不会介入。每个账号首次使用任务模式弹出的「Hand off tasks to Gemini」确认框涉及第三方调用说明，程序默认不代点同意：任务转为 `needs_human` 状态并闪烁对应窗口的任务栏图标，本人点击「Continue / 继续」后任务自动继续（等待时间不计入超时）。如需程序自动代点确认，可在宿主 MCP 配置中为 `geminidock` 添加环境变量 `GEMINIDOCK_ACCEPT_TASK_CONSENT=1`，后续重跑 `setup` 会保留已有环境变量。

## 隐私与发送边界

**桌面端（项目在已关联文件夹内）**：Gemini 桌面端可直接读取已关联文件夹内的全部内容（包括 `.env` 和各类密钥文件），GeminiDock 在进程外无法拦截。包含敏感凭据的项目不要直接放入已关联目录，或派发前先移出敏感文件。

**桌面端（项目在已关联文件夹外，走工作副本）**：仅拷入 `geminidock-work` 副本的文件对 Gemini 可见，密钥凭据类文件、`.git` 目录与超过 20 MB 的大文件不会拷入。

**网页端**：

- **会发送**：任务书、项目内相对路径文件列表（最多 400 条）、指定附带的文本文件（单文件上限 200 KB，单条消息默认上限 10 万字符），以及 Gemini 主动索要的项目内文本文件。
- **不发送，也不允许写入**：`.env`（及 `.env.*`）、`.netrc`、`.npmrc`、`.pypirc`、`id_rsa` / `id_ed25519` 等私钥、`.pem` / `.key` / `.p12` / `.pfx` / `.kdbx` / `.ppk` 证书密钥、`credentials`（及 `credentials.json`）、`secret.*` / `secrets.*` 等凭据文件，以及 `.git` 目录、`.gemini-task` 目录和二进制文件。
- **验收输出自动脱敏**：本机运行验收命令的终端输出回传给 Gemini 排错前，会自动抹除名称含 `TOKEN`、`SECRET`、`PASSW`、`API_KEY`、`CREDENTIAL`、`_PAT`、`_KEY` 的环境变量值（8 位及以上），以及常见平台令牌（`ghp_`、`github_pat_`、`sk-`、`AKIA`、`AIza`、`xoxb-` 等）和 `PRIVATE KEY` 私钥文本块。
- 直接硬编码在普通源码文件中的密钥无法按文件名识别，附带代码文件前请自行核查。

## 工具与命令行参考

### MCP 工具

| MCP 工具 | 参数（粗体为必填） | 用途 |
| :--- | :--- | :--- |
| `dispatch` | **`dir`**, **`background`**, **`goal`**, **`scope`**, **`acceptance`**, `title`, `constraints`, `files`, `allow`, `checks`, `surface`, `mode`, `model`, `apply`, `timeout_min` | 派发新任务并立即返回 `task_id`。缺少四项必填任务书内容会被退回；`mode` 可选 `task`（默认）或 `chat`；`apply=false` 只存提案不改项目；`timeout_min` 默认 `40` 分钟，到时限时 Gemini 还在做会继续等，最多再等同样长的时间 |
| `wait` | **`task_id`**, `timeout_sec` | 等待任务结束或进入 `needs_human`，`task_id` 可用逗号写几个；单次默认等待 `45` 秒（最大 `600` 秒），未结束时返回当前进度，再次调用即可。`result` 是摘要，全文在 `result_path` |
| `status` | `task_id` | 查看指定任务的详细进度与结果路径；不填 `task_id` 则列出最近 `10` 个任务 |
| `followup` | **`task_id`**, **`text`**, `files`, `checks` | 任务结束后，在原 Gemini 对话里追问或要求返工；可附带最新文件或替换验收命令 |
| `cancel` | **`task_id`** | 取消任务并停止 Gemini 生成；已完整写入的轮次保留（写到一半的撤回），可用 `revert` 撤销 |
| `revert` | **`task_id`** | 将该任务修改过的文件全部恢复到任务开始前的内容（进行中的任务需先 `cancel`） |
| `accounts` | `rescan`, `enable`, `disable` | 列出账号的套餐、模型、可用状态和运行中任务数；首次或 `rescan=true` 时逐个扫描浏览器用户（单次最多 `45` 秒，未扫完返回 `remaining`），也可启用或停用指定入口 |
| `settings` | `default`, `rotate`, `together`, `parallel`, `model`, `free` | 查看或修改全局配置（不传参数只查看）：默认账号、运行位置、账号切换策略、并发策略、桌面端同时任务数、默认模型、是否允许免费账号 |
| `check` | `surface` | 检查 `uia-bridge.exe`、指定入口的窗口、登录状态、套餐、当前模型与任务模式，不发送消息 |

### CLI 子命令

不经过主 Agent，直接在 PowerShell 运行 `.\geminidock.cmd`（执行过 `setup powershell` 后可直接用 `geminidock`）同样可完成全部操作：

| 子命令 | 主要参数与选项 | 用途 |
| :--- | :--- | :--- |
| 无参数 / `menu` | 无 | 在交互终端打开配置界面；非交互环境输出当前配置概览 |
| `setup` | `antigravity` \| `claude-code` \| `codex` \| `cursor` \| `claude-desktop` \| `powershell` \| `print` | 将 MCP 服务写入对应宿主配置、向 PowerShell 注入 `geminidock` 与 `/geminidock` 命令，或打印 JSON 配置 |
| `check` | `[--surface SURFACE]` | 检查环境、窗口、登录与任务模式，不发送消息 |
| `accounts` | `[--rescan]` `[--enable SURFACE]` `[--disable SURFACE]` | 查看可用账号列表；重扫所有入口，或启用、停用指定入口（可重复传参） |
| `use` | `<账号 \| auto>` | 设置默认账号（支持邮箱片段、用户名、`web:Profile 2`、`app`），`auto` 恢复自动选择 |
| `settings` | `[--default 账号]` `[--where auto\|app-first\|web\|app]` `[--rotate first\|turns\|only]` `[--together on\|off]` `[--parallel N]` `[--model 模型]` `[--free on\|off]` | 查看或修改全局配置 |
| `thinking` | `<status \| on \| off>` `[--backup-dir DIR]` | 查看、开启或还原桌面端任务模式的高思考强度补丁 |
| `template` | 无 | 打印标准任务书 Markdown 模板 |
| `dispatch` | `--dir DIR` `--brief FILE\|-` `[--file GLOB]` `[--allow GLOB]` `[--check CMD]` `[--surface SURFACE]` `[--title TITLE]` `[--mode task\|chat]` `[--model MODEL]` `[--timeout MIN]` `[--no-apply]` `[--no-wait]` | 派发新任务（`--file` / `--allow` / `--check` 可重复；默认前台等待完成，加 `--no-wait` 立即返回） |
| `followup` | `<task_id>` `<text \| @file>` `[--file GLOB]` `[--check CMD]` `[--no-wait]` | 在原对话追问或返工，`@文件名` 表示从文件读取追问内容 |
| `wait` | `<task_id> [<task_id> …]` | 等这些任务全部结束，或有一个需要人工处理。在终端里显示进度；由 Agent 在后台运行时只输出结果摘要 |
| `status` | `[task_id]` | 打印单个任务或最近 10 个任务的 JSON 状态 |
| `cancel` | `<task_id>` | 取消正在排队或运行的任务 |
| `revert` | `<task_id>` | 撤销已完成或已取消任务写入的文件改动 |
| `mcp` | 无 | 以 stdio MCP 服务端模式运行（供宿主进程调用） |

命令行独立派发与验收示例：

```powershell
.\geminidock.cmd template > brief.md       # 生成任务书模板
.\geminidock.cmd dispatch --dir D:\proj --brief brief.md --file "src/parser.py" --allow "src/**" --allow "tests/**" --check "python -m pytest -q"
.\geminidock.cmd followup <任务ID> "再补上空输入的测试"
.\geminidock.cmd status
.\geminidock.cmd revert <任务ID>
```

### 环境变量

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `GEMINIDOCK_PARALLEL` | 不设 | 单个账号同一时间允许并行的任务数，网页端和桌面端都算；不设时桌面端照「同时任务」，网页端为 1 |
| `GEMINIDOCK_ACCEPT_TASK_CONSENT` | 不设置 | 设为 `1` 时，自动代点每个账号首次使用任务模式时的确认说明 |
| `GEMINIDOCK_PROMPT_CHARS` | `100000` | 网页端单条消息的字符数上限 |
| `GEMINIDOCK_BROWSER` | 自动查找 | 浏览器可执行文件路径（未设置时优先查找 Chrome，未安装时查找 Edge） |
| `GEMINIDOCK_MODELS` | `Carbon,Neon` | 默认候选模型与备选顺序，靠前的优先（交互配置指定了默认模型时以交互配置为准，单任务 `model` 参数优先级最高）；设为空字符串则不切换模型 |
| `GEMINIDOCK_ALLOW_FREE` | 不设置 | 设为 `1` 时允许使用免费账号，与交互配置中开启「免费账号：允许」一致 |
| `GEMINIDOCK_STATE_DIR` | `%LOCALAPPDATA%\geminidock` | 任务数据库、改动前快照与思考补丁原版备份的存放目录 |
| `GEMINIDOCK_BRIDGE` | `windows\bin\uia-bridge.exe` | 自定义 UIA 窗口操作辅助程序的路径 |

## 常见情况排查

| 现象 | 怎么处理 |
| :--- | :--- |
| 状态是 `needs_human` | 对应 Gemini 窗口的任务栏图标会闪烁。按提示登录、点击确认、切回原账号，或手动打开指定对话。处理后任务自动继续，等待时间不计入超时 |
| 提示没有「任务 / Task」模式 | 该账号未开通任务模式。取消当前任务，改用 `mode=chat` 重新派发 |
| 提示正在使用窗口，或输入框留有未发出内容 / 附件 | 切离该窗口，或将输入框内的草稿、附件发出或清空，任务自动恢复 |
| 提示新版网页界面需安装扩展 | 按上文「网页端独立窗口与新界面扩展」安装 `windows\extension`。未安装前自动分配会跳过该账号 |
| 提示「电脑锁屏了」 | 锁屏期间浏览器暂停渲染页面。解锁后任务自动继续，等待时间不计入超时，也不会切换账号 |
| 账号列表显示「页面未加载」或「页面没有加载出来」 | 在对应浏览器用户中手动打开 `gemini.google.com` 确认可正常对话后，再运行 `accounts --rescan` |
| 一直处于「排队中」 | 可用账号均已有任务在运行，或另一任务正在修改同一目录，等待前置任务完成即可 |
| 验收未通过，或改动无法写入 | 程序会自动将报错发回给 Gemini 返工，最多 3 轮；仍未通过则标为 `failed`，后续可用 `followup` 继续追问或 `revert` 撤销。首次发送前会先在未改动的项目上跑一遍验收命令建立基线，原本就失败的测试会事先告知 Gemini，仅新增失败才会打回（任务书明确要求修复的测试除外） |
| 提示 Gemini 拒绝执行任务 | Gemini 偶发回复「我只是一个语言模型」等套话。程序会补充说明这是常规代码修改任务并重试两次，仍拒绝才报失败；可调整描述措辞，或改用任务模式（`mode=task`）重派 |
| 提示 Gemini 无响应，或仅返回出错提示 | 可能是网络中断、Google 服务异常，或该账号受到限制。先手动在 Gemini 发一句话验证：能正常回复，就在 `geminidock` 交互配置里选中该账号执行「重新检测」；无法回复则稍等，并查看 [Google 的状态页](https://www.google.com/appsstatus/dashboard/) 与邮箱通知 |
| 提示额度或频率受限 | 等待该账号额度恢复后用 `followup` 追问继续，或指定其他可用账号重新派发 |
| 结果注明「这次没能用高档」 | 该账号的模型菜单中没有高思考档位；若因桌面端自动升级覆盖了补丁，重新运行 `geminidock thinking on` 即可 |
| 输入 `/geminidock` 提示命令不存在 | 当前终端是在执行 `setup powershell` 之前打开的，新开一个 PowerShell 窗口即可 |
| 提示缺少 `uia-bridge.exe` | 进入 `windows` 目录运行 `.\build.ps1` |

## 让 Gemini 用你的技能和工具

Gemini 桌面端的任务模式看不到你的技能和 MCP，它在本机运行的命令也在沙箱里，不能联网。派发时写上 `skills` 和 `tools`，它就能用：

- **技能**（`skills`）：把技能文件夹里能读的文件复制进任务文件夹，密钥、运行记录和备份不带。在 `~/.gemini/config/skills`、`~/.gemini/config/plugins/*/skills`、`~/.gemini/skills`、`~/.claude/skills`、`~/.codex/skills` 里找，也可以用环境变量 `GEMINIDOCK_SKILLS` 加别的位置。
- **工具**（`tools`）：命令行程序，或已经在 Antigravity、Claude Code 里配置好的 MCP。要先由你放行，主 Agent 不能通过 MCP 改：

```powershell
geminidock tool allow mytool -- python C:/tools/mytool.py
```

```powershell
geminidock tool mcp context7
```

`--only a,b` 只放行其中几个子命令或功能，`geminidock tool` 列出放行了哪些，`geminidock tool remove <名字>` 收回，对正在跑的任务也立即生效。

放行前要知道：工具在沙箱外面用你的账号运行，返回的内容会进入 Gemini 的对话。能运行任意命令的工具，geminidock 拦不住它删除或修改东西，只在说明里要求 Gemini 不要删。本机文件只能用项目文件夹里的。每次调用记在任务文件夹的 `tool-calls.jsonl`。只支持桌面端的任务模式；要登录授权的网络 MCP 用不了。

## 工作原理与限制

### 工作原理与运行保证

桌面端由 Gemini 直接在已关联文件夹（或自动工作副本）内读取任务书、修改文件并写出报告，本机程序负责发送路径指引消息、等待报告生成、对比文件变更并执行验收命令。网页端不接触本地文件系统，由本机程序将任务书与相关文件打包为消息（或 `.md` 附件）发出，再按固定标记块解析回复、写入项目并执行验收。两条通道均通过 Windows UI Automation 驱动本机窗口，无需公网隧道，也不抓包或提取 Cookie。

- **不串会话**：每条消息携带任务 ID 与轮次标记，任务绑定专属的 Gemini 对话 ID 和登录账号，读写与发送前均做校验。填入内容准备发送前，若窗口被切到其他对话，会先清空刚填入的内容，稍后重试。
- **不重复派发**：同一目录、同一任务书在活跃状态只保留一份实例。点击发送前先记录状态库，进程崩溃重启后先检索最近 12 条对话定位已发消息；无法确认是否已发出时转为 `needs_human` 交由人工确认，不会盲目重发。
- **网页端改动原子写入**：每轮文件变更先在任务目录生成暂存计划再落盘写入。遇到文件被其他进程占用时回滚本轮已写部分；写入中途进程意外退出时，接续进程按暂存计划补齐。
- **独立后台进程监督**：每个任务由独立后台 worker 进程托管，关闭主 Agent 宿主不影响执行。监督进程意外退出（心跳超过 45 秒未更新）后，其他任务或任意一次 `status` / `wait` 查询会自动拉起新进程接续（最多自动接续 5 次）。
- **技能和本机工具**：见[让 Gemini 用你的技能和工具](#让-gemini-用你的技能和工具)。工具由任务的后台进程在本机运行，Gemini 只是在任务文件夹里放一张请求、再读回结果，没有开放任何端口。
- **Gemini 在做就不打断**：任务默认没有时限，Gemini 还在生成时不催、不停、不刷新。只有下面几种情况才动手：连续几次看到它已经停下却没交结果，发消息请它接着做（最多 5 次）；它说现在回答不了，隔 1、2、5、10、20、30 分钟再请它继续；断网时什么都不发，恢复后再看；消息发出 3 分钟没有任何反应，重新打开对话，确认没送到才重发；「该休息了」这类提醒直接关掉。已经开始做但 30 分钟没有任何变化时，会重新打开一次对话，不会停止它。看不到窗口，或桌面端打不开新对话时，任务转为 `needs_human` 并继续重试，不会判失败；两小时仍不行才结束。
- **不占用键鼠与剪贴板**：全程后台调用控件接口，不移动鼠标、不模拟全局键盘输入、不读写剪贴板。窗口被遮挡或最小化时，仅在操作的一两秒内停靠至屏幕最右侧露出 2 像素触发渲染，操作完毕立即归位。

### 已知限制

- 任务模式思考耗时较长，小型任务通常也需一两分钟；简单修改用 `mode=chat` 更快。
- 网页端单条消息默认上限 10 万字符，单个文件上限 200 KB，不支持读写二进制文件；单条验收命令最长运行 15 分钟。
- 网页端首次拉起新窗口时会在前台短暂出现并立即归还焦点。请勿将 Gemini 窗口移至其他 Windows 虚拟桌面。
- 界面控件识别支持简体中文、繁体中文和英文。Gemini 页面改版后可能需要更新 `gdock/page.py`。

### 开发测试与来源

在 `windows` 目录下运行离线测试套件（使用内置模拟窗口，不触碰真实桌面，无需登录账号）：

```powershell
python -m unittest discover -s tests
```

代码结构：`uia_bridge.cs` 提供窗口快照、点击、填写、滚动等底层 UIA 操作；`extension/` 为新版网页界面使用的无权限填写扩展；`gdock/` 下 `page.py` 负责识别界面控件，`gemini.py` 驱动窗口会话，`folders.py` 读取桌面端已关联文件夹记录，`accounts.py` 管理多账号扫描、调度与偏好，`menu.py` 实现终端交互配置界面，`protocol.py` 定义消息与回复解析协议，`workspace.py` 处理项目读写、工作副本与验收脱敏，`engine.py` 监督任务状态流转，`store.py` 维护 SQLite 状态库，`setup.py` 写入各宿主与 PowerShell 配置。`thinking/` 为可选的桌面端思考强度补丁，改编自 [0-V-linuxdo/GGPP](https://github.com/0-V-linuxdo/GGPP)，单独采用 GPL-3.0-or-later 许可。

本项目是 [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)（macOS）的 Windows 移植版，沿用了它的任务目录约定、会话绑定与自动续跑思路，执行引擎针对 Windows 重写；后台操作窗口的做法参考了 [PAImouxing/geminidock-win](https://github.com/PAImouxing/geminidock-win)。历次改动记录见 [../CHANGELOG.md](../CHANGELOG.md)，仓库主许可证见 [../LICENSE](../LICENSE)。
