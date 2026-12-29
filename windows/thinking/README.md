# 桌面端任务模式的思考强度

官方 Gemini 桌面端（Windows，在 1.29.3 上试过）的任务模式固定用低思考强度，也不给选。这里的脚本把低、中、高三档加回任务模式的菜单，默认选高。

```powershell
geminidock thinking status
geminidock thinking on
geminidock thinking off
```

- `on` 会关掉 Gemini，改好后重新打开；`off` 用备份还原。
- 改的是本机的两个文件：`resources\app.asar` 里的 `src/preload.js`，和 `Gemini.exe` 里记录的 `app.asar` 校验值。改过的 `Gemini.exe` 数字签名会失效。
- 原始文件先备份到 `%LOCALAPPDATA%\geminidock\gemini-original`，约 250 MB。
- 桌面端更新后补丁就没了，再运行一次 `on`。GeminiDock 没能用高档时，任务结果里会写明。
- 能确认的只有界面选中了哪一档；服务器实际用多少思考，从本机看不出来。
- 这不是 Google 提供的功能，用不用由你决定。GeminiDock 不会自动打补丁。

## 来源和许可

`task_thinking_inject.js` 改编自 [0-V-linuxdo/GGPP](https://github.com/0-V-linuxdo/GGPP) 的 `taskThinking` 插件（提交 `cae37ee`），感谢原作者。

**这个文件夹整体采用 [GPL-3.0-or-later](LICENSE)**，和仓库其余部分的 MIT 不同。GeminiDock 只把它当作独立程序来运行。这里不含 Google 的任何文件。
