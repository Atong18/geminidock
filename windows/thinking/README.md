# 桌面端任务模式的思考强度补丁

官方 Windows Gemini 桌面端（已在 1.29.3 上验证）的任务模式（Task）固定使用低思考强度，界面上也不显示档位选择菜单。这个目录里的独立脚本把低、中、高三档加回任务模式菜单，默认选中高档。

## 使用方法

运行过 `setup powershell` 后可直接用 `geminidock`（否则在 `windows` 目录下用 `.\geminidock.cmd`）：

```powershell
geminidock thinking status   # 查看当前桌面端版本、是否已打补丁及备份状态
geminidock thinking on       # 关闭桌面端，备份原文件后打上补丁并重新打开
geminidock thinking off      # 关闭桌面端，用原版备份完整还原并重新打开
```

如果原版备份存放在非默认目录，可在命令末尾加上 `--backup-dir <目录路径>`。

也可以直接调用本目录的脚本查看更细的校验选项（支持 `--app-dir`、`--backup-dir`、`--default-level low|medium|high`、`--restart`、`--dry-run`）：

```powershell
python thinking\patch_gemini.py verify
```

## 修改范围与安全边界

- **任务运行期间不修改**：通过 `geminidock thinking on` 或 `off` 执行时，若检测到桌面端还有未做完的任务，会直接拒绝并提示等任务结束再改，避免打断正在生成的回答。
- **原版备份存放在仓库外**：打补丁前会先把原始的 `app.asar` 和 `Gemini.exe` 备份到 `%LOCALAPPDATA%\geminidock\gemini-original\<版本号>\`（设置了 `GEMINIDOCK_STATE_DIR` 时为 `<GEMINIDOCK_STATE_DIR>\gemini-original\<版本号>\`），占用约 250 MB。已经打过补丁的文件不会被误当成原版覆盖备份；写入前后都会核对归档哈希，校验不通过会自动回滚。
- **只改动本机两个文件**：一个是桌面端安装目录 `resources\app.asar` 内部的 `src/preload.js`（注入一段仅在 `https://gemini.google.com` 顶层页面生效的脚本），另一个是 `Gemini.exe` 里记录的 `app.asar` SHA256 校验值。改过之后 `Gemini.exe` 原有的数字签名会失效。
- **桌面端自动更新后重跑一次**：Gemini 桌面端升级版本后会换上新版原文件，补丁随之消失。未打补丁时 GeminiDock 仍照常发送任务，只是会在任务结果里注明「这次没能用高档」；需要高档时再运行一次 `geminidock thinking on` 即可。
- **可见范围与自愿原则**：本机能确认的只有界面菜单选中了哪一档，服务器实际用了多少思考，从客户端看不出来。这不是 Google 提供的官方功能，用不用由你决定；GeminiDock 不会自动打补丁。

## 来源与许可

`task_thinking_inject.js` 改编自 [0-V-linuxdo/GGPP](https://github.com/0-V-linuxdo/GGPP) 的 `taskThinking` 插件（提交 `cae37ee`），感谢原作者。

**本文件夹（`windows/thinking/`）整体采用 [GPL-3.0-or-later](LICENSE) 许可**，与仓库其余部分的 MIT 许可不同。GeminiDock 主程序只通过命令行将它当作独立的外部程序运行。本目录内不包含 Google 的任何文件。返回 Windows 版完整说明见 [../README.md](../README.md)。
