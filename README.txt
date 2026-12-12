gemini-app-run 使用说明（纯后台派发版）
================================================================================

一、这是什么
--------------------------------------------------------------------------------
本工具把本机 Mac 版 /Applications/Gemini.app 的「任务（Task）」模式封装成一个纯后台命令行工具：
- 一条命令把任务书拷进 `<项目文件夹>/.gemini-task/<时间戳>/brief.md`；
- 全程在后台通过 macOS 辅助功能（AX API，不激活窗口、不抬升窗口、不动鼠标键盘、不改剪贴板、默认不弹出 ConnectedFolderNSMenu）驱动 Gemini.app：
  按已连接父目录在侧边栏选择空闲且已挂载同父目录的复用会话槽位（conv_pool.json 独占租约防串话）→ AXValue 写入带任务隔离声明的开场词 → AXPress 发送；
- 本机轮询 `<项目文件夹>/.gemini-task/<时间戳>/result.md` 直到最后一条非空行出现 `DONE` 或超时；
- 成功后在 stdout 打印 `result.md` 绝对路径并退出码 0；失败/超时在 stderr 输出中文原因并返回非 0 退出码。

目录文件说明：
- gemini-app-run       主入口 CLI（Python 3，可执行文件）
- ax_helper.swift      macOS 原生辅助功能（ApplicationServices / Cocoa）源码
- gemini-ax-helper     由 ax_helper.swift 编译出的原生二进制（缺失或源码更新时自动编译）
- test_gemini_app_run.py 单元测试（不碰真实 Gemini.app 与真实 plist）
- README.txt           本使用说明

二、前提与一次性预连父目录
--------------------------------------------------------------------------------
1. 本机已安装并登录 `/Applications/Gemini.app`，且账号已开通「任务（Task）」模式。
2. 给调用终端/宿主应用开启「系统设置 -> 隐私与安全性 -> 辅助功能」权限，自检：
     ./gemini-app-run check
3. 一次性预连父目录（推荐 `~/work` 与 `~/Projects`）：
     ./gemini-app-run setup-roots
   或单连指定父目录：
     ./gemini-app-run connect-folder --dir ~/work

   说明：
   - 预连完成后，所有位于已连父目录之下的项目子目录（如 `~/work/my-app`、`~/Projects/demo`）派活时都会自动命中该父目录，不再走系统 `open-panel`，全程 0 抢前台、0 鼠标移动。
   - 若目标目录不在任何已连接父目录内，默认直接返回退出码 13 并提示预连父目录（防止意外弹框打断桌面）；确需当次临时弹框连接时可显式加 `--allow-open-panel`（或环境变量 `GEMINI_APP_RUN_ALLOW_OPEN_PANEL=1`）。

三、怎么用
--------------------------------------------------------------------------------
1. 派发单个任务并等待结果：
   ./gemini-app-run --dir <项目文件夹> --brief <任务书文件> [--timeout 分钟] [--poll 秒]

   示例：
   ./gemini-app-run --dir ./sandbox1 --brief ./task.md --timeout 10

   说明：
   - --dir      必填，目标项目文件夹（自动匹配精确目录或最深已连接父目录）
   - --brief    必填，任务书文件路径（拷贝到 `<项目文件夹>/.gemini-task/<时间戳>/brief.md`）
   - --timeout  可选，等待 result.md 末行 DONE 的超时时间，单位分钟（默认 15）
   - --poll     可选，轮询 result.md 的间隔秒数（默认 2）
   - --allow-open-panel 可选，目标目录未命中已连接父目录时允许短暂切前台走系统选择框

   开场词规则：
   - 精确目录匹配：
     读 .gemini-task/<时间戳>/brief.md 照做,做完把结果写进同目录 result.md,最后一行写 DONE
   - 命中已预连父目录（相对路径 `<rel>`）：
     项目工作目录是 <rel>（绝对路径 <项目文件夹>），仅在该目录内读写。读 <rel>/.gemini-task/<时间戳>/brief.md 照做,做完把结果写进同目录 <rel>/.gemini-task/<时间戳>/result.md,最后一行写 DONE

2. 多件并发与派发串行锁：
   - 多进程并发调用时，仅 UI 派发阶段通过 `dispatch.lock`（fcntl.flock）自动串行，发完立刻释放锁进入各自 `result.md` 轮询，多件在 Gemini 服务端并发运行。

3. 其他子命令：
   ./gemini-app-run check                         # 查 AX 权限、Gemini 状态与推荐父目录就绪情况
   ./gemini-app-run resolve-mount --dir <目录>    # 纯只读查看目标目录命中的已连接父目录（不碰 UI）
   ./gemini-app-run prepare-pool --dir <父目录> [--count N] # 一次性为父目录预建 N 个已挂载复用会话槽位
   ./gemini-app-run pool-status                   # 查看会话复用池各槽位挂载目录、忙闲与轮数
   ./gemini-app-run pool-free --dir <目录> [--json] # 毫秒级只读检查该目录所属挂载父目录是否有空闲会话（有退 0，无退 1，不碰 UI）
   ./gemini-app-run setup-roots [目录 ...]        # 检查推荐父目录是否已在 Gemini 中连接
   ./gemini-app-run connect-folder --dir <目录>   # 检查单个父目录是否已在 Gemini 中连接（不再自动切前台弹 open-panel）
   ./gemini-app-run status [--all]                # 查看在跑与历史任务
   ./gemini-app-run dump                          # 导出 Gemini.app 当前 AX 树

4. 退出码约定：
   - 0   成功（result.md 出现末行 DONE，stdout 输出 result.md 绝对路径）
   - 2   参数错误或目录/任务书文件不存在
   - 10  缺少 macOS 辅助功能权限
   - 11  Gemini.app 未安装或无法打开主窗口
   - 12  无法新建对话或切换到任务模式
   - 13  目标目录未在已连接父目录内，或连接项目文件夹失败
   - 14  后台写入提示词或点击发送失败
   - 15  编译或运行 gemini-ax-helper 失败
   - 124 等待 result.md 末行 DONE 超时
   - 130 收到 SIGINT/SIGTERM 中断

四、后台派发原理与边界
--------------------------------------------------------------------------------
1. 为什么旧版在 12-10 仍会把窗口顶到最前并抢键盘焦点：
   旧版每次派活都新建对话并点击「文件夹」按钮触发 `ConnectedFolderNSMenu`（`NSMenu.popUpMenuPositioningItem:atLocation:inView:`）：
   - 当主窗口压在别的窗口下面时，`NSMenu.popUp` 会对可见父窗口执行 `orderFront`，将 Gemini 主窗口直接顶到最顶层（rank=0）盖住用户窗口，且 `frontmostApplication` 不变导致旧采样漏检；
   - 即使主窗口最小化或 ⌘H 隐藏，`ConnectedFolderNSMenu`（layer=101, 456×553）仍会弹出到屏幕上约 0.55s，且内嵌 `TransparentSearchTextField` 会抢走键盘焦点（`AXFocusedApplication = Gemini`）。
2. 新版如何做到 0 浮窗、0 升层、0 抢焦点：
   - 默认派活改为「零弹窗会话池复用（`conv_pool.json` + 侧边栏 AX 切换）」：全程只做侧边栏 `AXPress` 切换、`AXValue` 写入提示词、`AXPress(send_button)`，绝不触发 `ConnectedFolderNSMenu`，代码内彻底移除 `AXRaise`、`activate`、`unhide` 与不带 `-g` 的 `open`。
   - 四重防串话护栏：(1) `dispatch.lock` 下原子租用 `conv_id` 并绑定存活 PID，退出自动回收；(2) 实时检查侧边栏描述不含「进行中/需要注意」且正文无 `stop_button`；(3) 完整路径消歧（跳过侧边栏 `AXOutline` 检查正文含精确 `mount_dir` 路径与自动化任务特征），绝不混淆同名目录（如 `~/work` 与 `~/Projects/work`）且不借用用户私聊；(4) 提示词明确附带「独立新任务：忽略本对话此前所有历史消息」隔离指令，且每件任务使用独立 `.gemini-task/<task_id>/` 目录。
3. 目标目录未连接或尚无复用槽位时的处理：
   - 目录不在 Gemini 已连接父目录内：碰 UI 前直接退 13，提示在 Gemini「设置 -> 已连接的文件夹」添加父目录；
   - 父目录已连但池内槽位全忙：在超时范围内等待空闲槽位释放后自动续派（全程 0 弹窗）；
   - 父目录已连但历史上从未建过挂载会话：默认退 13（绝不静默弹窗），提示一次性运行 `prepare-pool --dir <父目录> [--count N]` 预建槽位（或显式加 `--allow-folder-menu`）。
4. 为何不直接写 plist 书签：
   `<user_alias>_connected_folders_bookmarks`（如 `user1_connected_folders_bookmarks`、`user3_connected_folders_bookmarks`）存的是带 `com.apple.app-sandbox.read-write` HMAC 签名的 Security-Scoped Bookmark，外部进程生成的书签无法通过 Gemini 进程签名校验；且 `ConnectedFolderServiceImpl` 运行时缓存在内存，外写 plist 既不热加载又会在下次保存时被覆盖。

五、状态目录与测试环境变量
--------------------------------------------------------------------------------
- `GEMINI_APP_RUN_STATE_DIR`：状态文件与派发锁目录（默认 `/tmp/gemini-app-run-state`）
- `GEMINI_APP_RUN_PLIST`：覆盖读取的 plist 路径（测试用）
- `GEMINI_APP_RUN_ACCOUNT_CONFIG`：覆盖读取的 `account_config` 路径（多账号解析/测试用）
- `GEMINI_APP_RUN_USER_ALIAS`：强制指定 Gemini 账号别名（如 `user3`，覆盖 `account_config` 自动检测）
- `GEMINI_APP_RUN_HELPER_BIN`：覆盖 helper 可执行文件路径（测试用）
- `GEMINI_APP_RUN_ALLOW_OPEN_PANEL=1`：允许未命中父目录时走一次性 open-panel
