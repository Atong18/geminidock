# 变更日志 (Changelog)

本项目所有重要变更均记录于此。

### 优化：重写终端交互配置文案，升级 GitHub 首页、Windows 使用手册与架构配图（2026-12-29 04:43）
原因：原有 `menu.py` 终端菜单刻意堆砌大白话，带有生硬的伪口语感；同时仓库首页仍停在 0.1.0，`windows/README.md` 按开发顺序堆成长篇纯文字，缺少章节导航与结构图解。
- **终端交互配置**（`windows/gdock/menu.py`、`windows/tests/test_gdock.py`）：统一改为简洁规范的 CLI 配置文案（`默认账号`、`运行位置`、`账号切换`、`并发策略`、`默认模型`、`免费账号`、`账号开关` 及子页面提示），保持 70 列窄终端兼容并通过全部 190 项单元测试。
- **仓库首页与使用手册**（`.github/README.md`、`windows/README.md`、`windows/thinking/README.md`）：按 0.2.0 实际能力重新编排安装配置、日常使用、桌面端关联目录与自动工作副本、新版网页界面扩展、账号与运行配置、模型与思考强度、隐私边界及 MCP / CLI / 环境变量速查表，同步对齐新版终端配置术语。
- **架构与界面配图**（`windows/assets/`）：新增极简中性灰风格的整体工作流程（`how-it-works.svg`）、桌面端关联目录与工作副本对比（`folder-workcopy.svg`）、PowerShell 终端交互配置（`settings-tui.svg`）、多账号分配与运行保护（`account-routing.svg`）四张 SVG 配图。

### 新增：桌面端思考强度补丁，Windows 版升到 0.2.0（2026-12-29 04:20）
原因：官方桌面端的任务模式固定用低思考强度，用户要求把解锁它的项目一起带上。
- **`geminidock thinking status / on / off`**（`windows/thinking/`、`cli.py`）：解锁低、中、高三档并默认用高，`off` 还原。只在用户自己运行时才改桌面端；桌面端有任务没做完时不改。
- **来源**：注入脚本改编自 [0-V-linuxdo/GGPP](https://github.com/0-V-linuxdo/GGPP)，`windows/thinking/` 单独采用 GPL-3.0-or-later，附许可全文、出处和改动说明。
- **备份放在仓库外面**：原始文件存到 `%LOCALAPPDATA%\geminidock\gemini-original`，不会被提交；已经打过补丁的文件不会再被当成原版备份。
- **测试**：新增 2 项，共 190 项。

### 优化：默认用高思考强度，用不上时写明（2026-12-29 03:55）
原因：用户给桌面端任务模式解锁了低、中、高三档思考强度，要求默认用高。程序本来就选最高一档，但桌面端更新后这几档可能消失，那时会不声不响地退回普通档。
- **选完核对**（`gemini.py`、`engine.py`）：每次发送前选「高」；菜单里没有这一档时照常发送，日志和结果里写明。适配新菜单「Selected High …」这种写法，不再白等 5 秒。
- **测试**：新增 1 项，共 188 项。

### 修复：项目不在关联文件夹里也不用手动添加（2026-12-29 03:35）
原因：项目只要不在 Gemini 桌面端关联过的文件夹里，任务就停下来叫用户去添加，每换一个地方的项目都要点一次。
- **自动用工作副本**（`engine.py`、`workspace.py`、`folders.py`）：在已关联的文件夹里建 `geminidock-work\<项目名>-<编号>`，Gemini 在里面改，做完把改动带回原项目并删掉副本。密钥类和太大的文件不放进去；范围外的改动、期间被别人改过的文件不写回，列在结果里，Gemini 的版本留在 `left-out`。副本丢失时不会当成删除项目文件。只有一个文件夹都没关联时才会提示，且只用做一次。
- **说清文件夹在哪**（`protocol.py`、`engine.py`）：实测 Gemini 没认出已关联的文件夹，弹卡片问能不能搜索整台电脑。消息里现在写明是哪个文件夹；再遇到这种卡片不会替用户同意，直接告诉它位置、接着做。
- **被外层仓库忽略的项目**（`workspace.py`）：放在被忽略的 `tmp/` 之类目录下的项目，原来看不出 Gemini 改了什么，也不能撤销，现在正常。
- **中途停下那一轮的改动**（`engine.py`）：原来不计入改动列表、不能撤销，现在计入。
- **说明**（`README.md`、`mcp.py`）：告诉主 Agent 不要再叫用户去添加文件夹。
- **测试**：新增 12 项，共 187 项。

### 修复：桌面端关联文件夹在真机上跑通（2026-12-28 23:55）
原因：文件夹模式之前只在模拟窗口里测过。用户改用桌面端后实测，发现选文件夹的界面和帮助页写的不一样，另外几处也要跟上。
- **自动选文件夹**（`page.py`、`gemini.py`）：按钮显示的是当前文件夹名，列表每项带完整路径；现在按完整路径认，同名的或嵌套在里面的不会选错，上次选的是别的会先清掉，只把要用的那一个交给 Gemini。
- **长任务不再被误当成卡住**（`engine.py`、`page.py`）：任务模式几分钟里只显示步骤、不出正文，现在步骤变化也算有动静；刷新只是重新打开对话，不会按停止。
- **桌面端的对话也按任务名命名**（`page.py`、`gemini.py`）；残留的改名弹窗不再当成要用户确认。
- **切换账号后自己恢复**（`accounts.py`、`api.py`、`engine.py`）：桌面端切回默认账号时能自己认出来，不用重新扫描。
- **测试**：新增 3 项，共 175 项。

### 修复：发布前复核（2026-12-28 23:30）
原因：推送前完整审查本批改动，发现几处会误判或泄露的地方。
- **报错不带隐私内容**（`gemini.py`）：点击失败时附带的控件名只限普通按钮，不含对话标题和账号邮箱。
- **刷新后不误判丢失**（`engine.py`）：只有 Gemini 打开了别的页面，或对话里确实没有那条消息，才重发；页面只是没加载出内容时继续等，免得同一件活做两遍。重发后重新计时。
- **不关有附件的窗口**（`gemini.py`）：用户放了附件还没打字的窗口也算在用。
- **自动改名只在新界面做**（`gemini.py`），残留弹窗的处理不再多读一次页面。
- **取消后清理留底**（`api.py`），提示语跟上新菜单的名称（`accounts.py`、`README.md`）。
- **测试数据**：邮箱、对话编号和任务编号全部换成虚构的。
- **测试**：文件夹模式的测试适配写成短名称的临时目录（如 `RUNNER~1`），GitHub 的测试机就是这样，原来在那里有 6 项不通过。

### 新增：任务有名字，会话按它命名（2026-12-28 20:15）
原因：Gemini 自己起的会话名很笼统（如「代码修复报告」），用户分不清哪条对话是哪件活。
- **任务名**（`protocol.py`、`api.py`、`mcp.py`、`cli.py`、`engine.py`）：`dispatch` 新增 `title`（命令行 `--title`），不填取目标的第一句；消息以任务名开头，`status` 等结果里也带上。
- **自动改名**（`gemini.py`、`page.py`）：新界面上第一次答完后，通过对话菜单里的「Rename」改成任务名，只改一次；改名失败不影响任务，弹窗残留会在下次先关掉。
- **认得直接打开的对话窗口**（`gemini.py`）：Chrome 给这种窗口的标识里是对话编号的结尾，原来认不出，会白等 40 秒并留下空窗，导致关掉窗口后的追问和自动刷新在真机上失败。
- **套话式拒绝**（`engine.py`）：Gemini 偶尔只回「我只是一个语言模型……」。现在马上说明这是改代码的活、请它重做，最多两次，仍不行才报失败。
- **只按完整名称认发送键**（`page.py`）：新界面原来把名字以「Send」开头的按钮都当发送键。首页的推荐提示也可能这样开头（如「Send me a weekly digest」），实测点到过一次，启动的是那条提示而不是任务。停止键和关联文件夹的菜单也改成只认完整名称；模拟页面加入了会误导的推荐提示。
- **点击失败时写明是哪个按钮**（`bridge.py`、`gemini.py`）。
- **测试**：新增 3 项，共 172 项。

### 优化：设置菜单看得出当前值和可选项（2026-12-28 19:35）
原因：用户看菜单时分不清那行字是说明还是可选项，也看不出现在是网页还是应用。
- **主菜单**（`windows/gdock/menu.py`）：每行列出全部选项，方括号和高亮标出当前值，左右键直接切换；最上面一行写明能不能用、下一件活用哪个账号、在网页还是桌面应用。窗口太窄放不下时写明还有几个可选。
- **`geminidock settings`**：改成同样的写法，后面列出「还可以选」。

### 新增：新界面用附件发送，断流时自动刷新重发（2026-12-28 19:20）
原因：桌面端由用户自己用，geminidock 要在另一个账号的独立窗口里跑；把任务书和文件整段贴进输入框也太长。实跑时又遇到消息发出后一直「Thinking…」、服务端却没有这条对话。
- **一句话加附件**（`windows/extension/helper.js` 1.1.0、`gemini.py`、`page.py`、`protocol.py`）：新界面上超过 400 字的消息改成一个 `.md` 附件，输入框里只留一句中文；等附件上传完才发送。上次中断残留的附件会先移除，用户自己放的附件不动，等用户处理。
- **没有动静就刷新**（`engine.py`）：三分钟页面没有变化就重新打开对话；对话还在就继续等，不在就说明消息没送到，重发一次，再丢就报失败。
- **实测**：真实账号上从派发到验收 25 秒完成，同一条对话里追问也通过。
- **测试**：新增 3 项，共 169 项。

### 新增：桌面端直接在关联的文件夹里干活，消息只有一句话（2026-12-28 18:35）
原因：把任务书、文件和一套英文格式说明整段贴进输入框，又长又难读。桌面端已经能关联本地文件夹，做法参照源项目：任务书和结果都走文件，消息只说去哪里看。
- **文件夹模式**（新增 `windows/gdock/folders.py`，`engine.py`、`gemini.py`、`page.py`、`protocol.py`、`api.py`）：派到桌面端时切到任务模式、选好项目文件夹，只发一句话让 Gemini 去读 `brief.md`；返工、追问和报告也都是文件。用桌面端自己的记录判断文件夹有没有关联、对话有没有挂上。没关联时停下来提示用户添加，程序不替用户授权。
- **改动对比和撤销**（`workspace.py`）：每次发消息前在项目外留底，完成、失败或取消时对比出改动，照样生成补丁、可以 `revert`。允许范围外的变化只列出，不动。
- **开场白**（`protocol.py`）：网页端仍要把文件放进消息，开头改成「任务 编号：帮我改一下这个项目……」，结尾的完成标记同样改成中文；旧格式仍能识别。
- **默认账号认账号不认窗口**（`accounts.py`）：用户自己在桌面端用一个账号，geminidock 只用另一个。原来默认账号选的是某个窗口，那个窗口换了登录账号会跟着换；现在记住账号本身，换了人就不再使用。
- **测试**：新增 9 项，共 166 项。

### 新增：PowerShell 设置菜单、默认账号与轮换；修复没有回应时停住（2026-12-28 18:25）
原因：用户要在 PowerShell 里用类似 `/geminidock` 的命令选账号、选网页端或桌面应用、设轮换方式。解锁后的实机验证又发现几处会让任务停住的问题，一并修复。
- **设置菜单**（新增 `windows/gdock/menu.py`，`cli.py`、`setup.py`）：`geminidock` 或 `/geminidock` 打开菜单，可选默认账号、网页还是应用、轮换方式、模型、是否用免费账号，可开关账号、重新扫描；选了还不能用的账号会带着装扩展或重新检查。`setup powershell` 把命令写进两个版本 PowerShell 的 `profile.ps1`（先备份，重复运行只更新自己那一段）。另有 `use`、`settings` 两条命令。
- **设置接入分配**（`accounts.py`、`store.py`、`api.py`、`mcp.py`）：设置存在 `state.db`，命令行、菜单、MCP 新工具 `settings` 走同一处校验；轮流时选最久没用的账号；默认模型对没有指定模型的任务生效。邮箱只在用户自己的终端里完整显示。
- **没有回应时自己处理**（`engine.py`、`gemini.py`、`errors.py`）：实测旧窗口发出消息后 6 分钟没有任何回应，原来核对三次就停下来等人；现在换新窗口重发。Gemini 只回一句「出错了」时，原来反复催；现在重做一次，还不行就报失败并说明原因，账号休息一小时，不把同一条消息拿到别的账号去试。
- **默认一次只用一个账号**（`store.py`、`accounts.py`、`menu.py`、`mcp.py`）：源项目只用一个账号，并写明「请勿多开账号刷量」；Google 官方支持也说同一台电脑同时用多个账号和多号轮换无法区分。新增设置「同时用几个」（`--together`），默认关闭，别的任务排队。
- **认出新样式的升级弹窗**（`gemini.py`）：选 Carbon 后弹出的「解锁 Carbon」盖住整页，原来报 `pattern not supported` 并把账号误记为故障；现在点「以后再说」并改用下一个模型。
- **付费账号不再误读成免费**（`page.py`、`gemini.py`、`accounts.py`）：刚解锁时页面没画全，Ultra 被记成 Free。现在要看到「升级」按钮才算免费，否则保留原来的套餐。
- **新输入框清不空**（`gemini.py`、`extension/helper.js`）：往空文本框写空内容不会触发事件，改用空白表示清空。
- **测试**：新增 15 项，共 157 项；测试一律禁止接触真实桌面（原有一项在电脑没锁屏时会操作真的 Gemini 窗口）。

### 修复：换账号后停用、窗口假死，支持新网页界面（2026-12-28 11:10）
原因：用户反馈登录一个账号后工具就瘫痪，自己打开的账号窗口假死。在真实账号上复现后确认是五个独立问题。
- **换账号不再停用入口**（`windows/gdock/accounts.py`）：桌面端换成另一个 Ultra 账号后，因为和扫描时不同就一直不用，要手动重扫。现在换成扫描过的账号直接接着用；从没扫描过的、或在别处被停用的账号仍要重新扫描。套餐按 Google 账号记，以最近一次看到的为准（`web:Default` 一直按两周前的「免费」处理）；换了账号会清掉上一个账号的锁定模型。
- **让开用户正在用的窗口**（`accounts.py`、`windows/gdock/engine.py`）：原来会一直等用户切走。现在还没发出的任务转给别的账号，3 分钟内新任务也避开；同一个账号优先用浏览器独立窗口，不动桌面端。
- **锁屏时暂停**（`windows/uia_bridge.cs`、`windows/gdock/gemini.py`、`engine.py`、`errors.py`、`api.py`）：锁屏后浏览器停止绘制，新开的页面一直是空的，原来会反复重试、判任务失败并把好账号记成不可用。现在识别锁屏，暂停且不计时，解锁后继续。
- **没用的窗口自己关掉**（`gemini.py`、`engine.py`、`accounts.py`）：任务转走、没发出就结束、`check` 看完之后，关掉自己打开的窗口；用户正在用或写了草稿的不动。Windows 判定无响应的窗口关掉重开。读取失败时最多重试约 25 秒（原来可能近 3 分钟）。
- **支持新网页界面**（`windows/extension/`、`windows/gdock/page.py`、`gemini.py`）：部分账号的新界面用 Lexical 输入框，会撤销后台填入的内容；操作结果还要等下一个动作才显示，等多久都没用。新增一个不联网、无权限的小扩展负责填写；每次读取前补一个无副作用的动作让结果显示出来；识别新界面的对话、代码块、模型菜单和任务切换。填完逐行核对，换行丢失就不发送。
- **给主 Agent 的说明**（`windows/gdock/mcp.py`）：账号问题先自己处理（重扫、换可用账号并事后说明），不停下来让用户挑。
- **测试**：新增 9 项，包括按实际结构模拟的新界面完整流程；断言里写死的「桌面端排第一」按新规则更新。

### 修复（第二轮复核）：直链重开防弹窗风暴与非 Gemini 标题关窗、无限滚动翻页、弹窗与新桌面端套餐解析（2026-12-25 09:45）
原因：复核上一轮改动并对照真实只读 UIA 快照，发现 7 处真实缺陷：对话已删跳转 `/app` 时 `_reopen_conversation()` 无冷却导致 `Worker._run()` 每 35 秒重复弹窗开闭 Chrome；新建窗口卡在 `about:blank` 或错误页时 `close_window()` 因标题不含 `"gemini"` 返回 `False` 导致窗口泄漏且 `store` 与 `ui.hwnd` 脱钩；用户在新建窗口中占用或写草稿时仍被强行切回 `old_hwnd`；`_scroll_sidebar()` 依据滚动瞬间同步返回的 `percent>=99.9` 提前终止而漏掉无限滚动懒加载批次；`page.py` 存在零宽/零高矩形漏入弹窗、大段 `text.upsell-*` 进入 `upsell_rects`、前置普通弹窗的 `decline` 被后置升级弹窗覆盖、`WELCOME` 跨弹窗误匹配，且新桌面端 `button.account-switcher-trigger` 未提取套餐导致 `plan=""`；`_close_model_menu()` 未处理仅剩 `thinking_options` 的子菜单；`send()` 非中断路径 `drop_draft` 异常可能掩盖主异常；`_wait()` 仍可能在首轮 `ready()` 后因提示闪回重复调用 `ready()`；`uia_bridge.cs` 的 `scroll` 在不可滚动容器上直接抛异常且未过滤 `NaN`/`Infinity`。
- **直链重开与关窗状态一致**（`windows/gdock/gemini.py`）：`Driver._maybe_reopen()` 缓存跳转失败（持续屏蔽直至对话在页面或侧边栏可见）与加载超时（120s 冷却），避免重复弹 Chrome 窗口；`_reopen_conversation()` 持续跳转超过 5 秒提前退出，直接关闭本会话新建且无人使用、无草稿的失败窗口（不再要求标题含 `"gemini"`），关窗失败或用户占用/有草稿时保持 `ui.hwnd` 与 `store` 指向同一窗口。
- **侧边栏滚动、菜单收起与草稿保护**（`windows/gdock/gemini.py`、`windows/uia_bridge.cs`、`windows/bin/uia-bridge.exe`）：`uia_bridge.cs` 校验滚动方向后对不可滚动元素直接返回 `scrollable=false`，并过滤 `NaN`/`Infinity` 与统一两位小数（已通过 `windows/build.ps1` 重编译）；`_scroll_sidebar()` 优先使用等待后刷新的 `sidebar_scroll_pct` 并在新增对话时继续翻页；`_close_model_menu()` 同时检查并等待 `thinking_options` 关闭；提取 `_safe_drop_draft()` 覆盖 `send()` 全部清理分支，屏蔽非 `BridgeDead` 的 `BridgeError`。
- **弹窗边界、滚动器优先级与新布局套餐**（`windows/gdock/page.py`）：`_in_rect()` 与 `_in_any_rect()` 拒绝零宽或零高退化矩形；排除 `text` 类型进入 `upsell_rects`；不让升级弹窗按钮覆盖已有非升级 `decline`；按每个弹窗根节点重置 `dialog_head` 以限定 `WELCOME` 匹配范围；`_pick_sidebar_scroller()` 在 `in_sidebar` 与 `by_conv` 中均优先选择 `infinite-scroller`/`history`/`conversation`；对 `button.account-switcher-trigger` 中含 `Ultra`/`Pro`/`Plus`/`Free` 的尾部文案解析 `page.plan`；校验 `scroll_pct` 为有限数值。
- **等待循环单次 `ready()`**（`windows/gdock/engine.py`）：`_wait()` 监听并处理 `decline`，记录 `checked_ready` 避免同次 `_wait()` 内对反复出现的 `upsell`/`decline` 二次调用 `ui.ready()`。
- **测试**（`windows/tests/test_gdock.py`）：补充上述所有缺陷的回归测试。

### 修复（第二轮）：重开窗口保留对话 ID、侧边栏滚动、弹窗边界与发送中断顺序（2026-12-25 09:32）
原因：结合 `state.db` 中两个失败任务的完整事件、运行中 Gemini 桌面端的只读 UIA 快照及代码审查，确认仍存在四类问题：网页端重开窗口固定打开 `/app` 丢失 `conv_id` 且缺少侧边栏滚动与直链恢复；`send()` 在弹窗中断时先 `drop_draft` 再 `ready()` 且 `in_use()` 未清理时仍报「已清理提示」；`page.py` 存在小尺寸 `"upsell"` 子元素吞掉整框、多弹窗中第二个无矩形弹窗被忽略及可滚动弹窗溢出内容被裁切；`_open_sidebar()` 误重复点击、`_wait()` 重复 `ready()` 与切离对话无限空转、`use_model()` 对裸模型名早退未检查思考等级。
- **重开保留 `conv_id`、侧边栏滚动与网页直链恢复**（`windows/uia_bridge.cs`、`windows/bin/uia-bridge.exe`、`windows/gdock/page.py`、`windows/gdock/gemini.py`、`windows/gdock/engine.py`）：`uia_bridge.cs` 缓存垂直滚动属性并新增 `scroll`（`top`/`bottom`/`up`/`down`）命令，已用 `windows/build.ps1` 重新编译 `uia-bridge.exe`；`page.py` 识别 `sidebar_open` 与 `sidebar_scroller`（排除 `top-action-list`、`cdk-visually-hidden` 及非容器/过小元素，并实测验证跳过桌面端 2×2 隐藏标题）；`Driver.session()` 与 `_open_window()` 接受目标 `conv_id`，网页端启动/重开直接打开 `https://gemini.google.com/app/<conv_id>`，`_send()`、`_wait()`、`_stop_generation()` 均透传 `conv_id`；`open_conversation()` 在侧边栏未找到目标时先滚动再于 `web:*` 通过直链重开恢复（失败时关闭新建空白窗口并还原旧 `hwnd`，`find_round()` 检索循环禁用直链重开）。
- **`send()` 中断清理顺序与提示文案**（`windows/gdock/gemini.py`）：`interrupted=True` 时先执行 `self.ready()` 再基于最新页面清理草稿（屏蔽非 `BridgeDead` 的 `drop_draft` 错误避免掩盖主异常或提前重置 bridge）；`ready()` 后仍存在提示时按 `in_use()` 分别抛出 `UserBusy` 或 `WindowUnavailable`，不再误报「已清理提示」。
- **弹窗边界修复**（`windows/gdock/page.py`）：仅当弹窗根节点自身含 `"upsell"` 或独立容器尺寸 `>= 100x60` 时才记入 `upsell_rects`，不再把含小 `"upsell"` 子元素的普通弹窗整体吞并；`_in_any_rect()` 改为 `unbounded or any(...)`（同时过滤 `0x0` 隐藏元素，且 `upsell_unbounded` 不覆盖已识别的普通弹窗）；`_in_rect()` 保持水平包含、垂直改为相交以保留可滚动弹窗的溢出正文与按钮同时继续拒绝全屏背景。
- **侧边栏、等待循环与裸模型名思考等级**（`windows/gdock/gemini.py`、`windows/gdock/engine.py`）：`_open_sidebar()` 在 `sidebar_open` 为真或 `no_expand` 已触发过一次 `invoke` 时不再重复点击（不依赖可能存在于折叠 DOM 中的 `plan`）；`_wait()` 在首轮 `ready()` 后立即检查未关闭的 `upsell`/`decline`（避免同次 `_wait()` 重复调用 `ready()`，未占用窗口时改为 `WindowUnavailable`），并对连续切离 `conv_id` 新增 `nav_away` 计数上限（5 次后抛出 `WindowUnavailable`）；`use_model()` 仅在按钮已含最高思考等级后缀时早退，裸模型名（如桌面端实测 `Carbon`）会打开一次菜单核对并切到最高可用思考等级（无思考等级子菜单则正常关闭返回）。
- **测试**（`windows/tests/test_gdock.py`）：补充上述修复与边界条件的回归测试。

### 修复与升级：减少卡住、瞎等待与发送失败，支持按任务指定模型和 Helium（2026-12-25 09:20）
原因：排查本机历史任务日志（`state.db`）发现三类实际故障：大任务书填入后 1 秒内因部分草稿提前退出误报截断；点击发送后弹出任务模式同意框或升级提示时仍盲等 25 秒；侧边栏打开/恢复对话时重复点击开关并把弹窗范围漏到整页，以及 `use_model` 在全部候选模型已锁定时静默跳过切模型、英语界面 `Choose model` 后缀与 `Helium`（`氦`）无法识别。二次审查补充修复了多弹窗与 `upsell` 按钮误伤任务同意框、大小写/中文别名绕过 `locked` 过滤、`GEMINIDOCK_MODELS` 为空时误停用健康账号、`_wait()` 遇不可关闭 `upsell` 空转、`send()` 弹窗期间误点发送与吞掉原因、`start_conversation()` 过期索引与空白页误开侧边栏，以及 `find_round()` 吞掉 `BridgeDead` 等问题。
- **发送与等待不再瞎等**（`windows/gdock/gemini.py`、`windows/gdock/engine.py`）：`send()` 填表等待完整内容或异常状态出现（忽略 `\u200b`/`\ufeff` 零宽字符），填表期间遇弹窗先撤回草稿并交给 `ready()` 处理而不再盲点发送；点击发送后与等待对话 ID 期间遇到 `dialog`/`consent`/`signed_out`/`upsell` 立即退出并带上提示原因，不再干等 25/45 秒；`_wait()` 处理 `upsell`/`consent`/`decline` 并接回 `ui.ready()` 结果，用户占用窗口导致 `upsell` 无法关闭时改为抛出 `UserBusy` 避免空转，切走对话时退避返回，缺少目标轮次时写明是否仍在输入框以及可见轮次与生成状态；`_send()` 与 `_wait()` 将窗口锁等待收紧为 30 秒，并将 `sleep` 移出窗口锁；`Ui.read()` 重试退避并尊重截止时间。
- **侧边栏与弹窗隔离**（`windows/gdock/page.py`、`windows/gdock/gemini.py`）：支持多个 `mat-mdc-dialog-container` / `mdc-dialog__surface` 矩形边界（忽略 `mat-mdc-dialog-title` 等子容器避免误缩边界，拒绝 `0x0` 隐藏元素漏进弹窗，无有效矩形时保持兼容）；仅非按钮的 `upsell` 容器才标记升级弹窗，存在任务模式同意框时优先保留同意框并清空 `upsell`/`decline`，独立非升级弹窗文本也不再被升级提示清空；`ready()` 等待淡出的 `upsell`/`decline` 真正消失，并允许正在生成的对话无输入框时通过；`_open_sidebar()` 在侧边栏已显示对话列表或套餐信息时不再反复切换开关，遇非模式错误不再误退回 `invoke` 且记住不支持 `expand`；`open_conversation()` 支持等待途中直接进入目标对话、在窄窗切入后收起抽屉并在找不到时报告当前 URL 与可见条数；`start_conversation()` 空白页 `chat` 模式不再误找「发起新对话」，等待新对话与模式切换时提前响应弹窗，且超时后用 `self.read()` 刷新避免复用过期索引；`find_round()` 优先检查已选中的对话（参考上游 PR #25），单个对话 `WindowUnavailable` 不中断检索但立即透传 `BridgeDead`（仍绝不返回空串冒险重发）。
- **模型识别与按任务指定 `model`**（`windows/gdock/page.py`、`windows/gdock/gemini.py`、`windows/gdock/accounts.py`、`windows/gdock/store.py`、`windows/gdock/api.py`、`windows/gdock/mcp.py`、`windows/gdock/cli.py`）：新增 `Helium`/`氦` 识别；兼容 `Choose model` / `Select model` / `选择模式` 等后缀及 `(High)` / `（高）` / `Max` 等思考等级写法（参考上游 PR #23）；选模型按「精确名 -> 去思考等级精确名 -> 包含」匹配，单选控件不支持 `invoke` 时回退 `select`（`BridgeDead` 不重试），思考等级优先选最高可用项；`dispatch`（API / MCP / CLI `--model`）支持按任务指定模型或逗号分隔备选顺序并按规范化键去重，新建与追问共用该模型列表（参考上游 PR #24）；锁定模型对比统一按大小写与中英文别名规范化，避免 `carbon`/`碳` 重复触发升级弹窗；当目标模型全部已锁定时改为抛出 `NoModel` 而非静默用默认模型发送；单任务指定的高档模型锁定以及 `GEMINIDOCK_MODELS` 为空时不再把健康账号全局停用，也不再用空模型名覆盖已记录模型。
- **MCP 空参数兼容**（`windows/gdock/mcp.py`）：`tools/call` 中 `arguments: null` 视作 `{}`，避免返回 `-32602`。
- **测试**（`windows/tests/test_gdock.py`）：补充以上修复、边界条件与新特性的回归测试，并修正 `test_send_breaks_immediately_when_dialog_appears_after_click` 使其在点击发送后注入弹窗。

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

### 修复：做完的任务被反复退回（2026-12-17）
原因：项目里有 2 项测试在这台电脑上本来就失败，和任务无关。Gemini 做完并说明了这一点，程序仍按验收不过退回两次，最后判为失败。
- 发送任务前先在原样的项目上跑一遍验收命令，把原本就失败的测试写进发给 Gemini 的任务书。验收时只有新增的失败才退回。只豁免能认出名字、而且任务书和验收命令里都没提到的测试；认不出测试名时照旧退回，因为让这条命令通过可能正是任务本身。
- 任务编号的随机部分从 4 位加到 6 位，同一秒派很多任务时不再撞号。
- 任务模式首次使用的同意说明可以自动同意（`GEMINIDOCK_ACCEPT_TASK_CONSENT=1`），已按用户要求在 agy 的配置里打开；同意的按钮找不到或用户正在用窗口时，仍提示用户自己点。重新运行 `setup` 保留用户加在配置里的环境变量。

### 修复：弹窗卡住、新对话插进来（2026-12-17）
原因：用户反馈遇到确认类弹窗任务就卡住；上一个对话还在跑，又进来新的对话。
- 升级广告、关联应用推荐、欢迎页这类弹窗自动点「以后再说 / 不关联 / 关闭」，用户正在用窗口时不动。任务模式首次使用的同意说明不替用户同意，改为让那个窗口的任务栏按钮闪烁并写明要点哪里；设置 `GEMINIDOCK_ACCEPT_TASK_CONSENT=1` 可改为自动同意。
- 窗口里用户自己的对话正在生成时，不再切去开新对话；登录账号变了，在改动页面之前就发现，不再先开一个新对话再离开。
- 每个账号同一时间只跑 1 个任务（原来是 2 个），免得一个窗口里来回切对话。
- 套餐不够、用不了 Carbon 和 Neon 的账号记下来，不再分到任务，换套餐重新扫描后恢复。原因：原来的 Ultra 账号已显示为免费版，点 Neon 弹出升级广告，任务被反复分过去。

### 修复：在 agy 里派发超时（2026-12-17）
原因：用户在 agy 里派活，三分钟后报 `context deadline exceeded`，任务和 Gemini 里的对话在超时之后才出现。
- 派发时列出项目文件要调用 `git`。在 MCP 服务里，`git` 继承了宿主的输入管道，而服务的主线程正在读这个管道，`git` 就一直卡着，直到宿主放弃等待、发来下一条消息。现在 `git` 和其他子进程都不再继承这个管道，派发在一秒内返回。补了回归测试。

### 只用付费账号和最强模型（2026-12-15）
原因：用户要求禁止免费账号，并且必须用最高档模型（Carbon 优先，其次 Neon）。
- 免费账号和没读到套餐的账号不参与自动分配，点名使用也会被拒绝；设置 `GEMINIDOCK_ALLOW_FREE=1` 可恢复。
- 每次发送前切到 Carbon，用不了才用 Neon，并选最高思考等级；切换后核对，没切成就不发送，自动分配的任务改用其他账号。可用 `GEMINIDOCK_MODELS` 调整。
- Pro 账号选 Carbon 会弹出升级广告：自动点「Not now」拒绝，记住这个账号用不了 Carbon，换了套餐后重新尝试。页面上残留的升级广告也会先拒绝再继续。

### 文档更正（2026-12-15）
- README 写明必须运行 `setup` 并重启主 Agent，才会出现这个工具，并写明怎么确认接好了；注明哪些宿主实测过（agy、Claude Code），哪些还没有。原因：用户在 agy 里怎么说都触发不了，原因是没有运行 `setup antigravity`，而 README 没把这一步说成必需，还把未实测的宿主写成了已支持。

### 仓库首页（2026-12-13）
- 新增 `.github/README.md` 作为 GitHub 首页：介绍 Windows 版的特点、安装、触发方式和多账号分配，链接到完整说明。原因：首页一直显示 macOS 原版的介绍，Windows 用户看不到对应内容。原有 README 没有改动。

### 自动分配账号（2026-12-13）
原因：原来每次都要手动指定账号。现在支持多账号自动调度，优先使用套餐较高的空闲账号。
- 新增 `accounts` 命令和 MCP 工具：逐个打开浏览器用户，从边栏底部读出套餐（Ultra / Pro / Plus / 免费），连同模型和可用状态记下来，看完关闭自己打开的窗口；你正在用、写了草稿或没能关掉的窗口会列出来。可以停用某个账号。
- 没有点名账号的任务在开始执行时才选账号：套餐高的先用，同档选最空闲的，满了才用下一档。没完成过扫描时行为不变。
- 选中的账号用不了而且消息还没发出时换下一个，并告诉调用方跳过了谁；已经发出的任务不换账号，额度受限也不自动换号。卡住的账号先不接新任务。
- 修复：页面写作「Google 帐户」的账号识别不出来，等待 45 秒后还跳过了账号核对；窄窗口里展开的边栏盖住输入框时，误报页面没有加载；刚打开的页面还没出现任务模式按钮时，误报账号没有任务模式；加载几秒后才弹出的确认窗口没有被发现。

推送前由 Codex 审查，修复了以下问题并补了测试：
- **不派错账号**：停用的账号在任何情况下都不会被选中，没有可用账号时拒绝派发，不再退回桌面端；发送第一条消息前核对登录的还是不是扫描时的账号，换了账号要重新扫描才参与分配；停用和认领同时发生、或崩溃后接续时，都以最新设置为准；电脑睡眠后接续时窗口以任务记录为准；只运行过 `check` 的账号不参与分配。
- **排队**：同一个 Google 账号开在桌面端和浏览器里，合计只占一份并发；想用同一个账号的任务按先后顺序开始，暂时用不上空位的不挡住后面的；没收到回执而重复派发时，账号用不了也能找回原任务。
- **账号状态**：窗口被别的任务占用或偶尔读取失败，不再让账号长期停用；点名账号的任务遇到登录或确认弹窗也会记录；换账号后又被弹窗挡住时会再次通知；套餐字样还没显示时不覆盖已知的套餐；停在对话页时不再猜测有没有任务模式。
- **扫描**：关闭窗口前先撤销登记，别的任务不会接手正在关闭的窗口；MCP 调用按剩余时间决定是否继续；窗口正被任务占用时不算扫描完成。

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
