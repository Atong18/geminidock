"""A stand-in for uia-bridge.exe plus a Gemini page, shaped like real snapshots.

`answer(message, conversation)` decides what Gemini writes back. It may return a string (fenced blocks
become code elements, as in the real tree), or None to stay silent and stop.
"""

import json
import re
import threading

from gdock.bridge import BridgeDead, BridgeError
from gdock.protocol import FILE_TO_RELAY, done_line, whose


class FakeGemini:
    def __init__(self, answer, account="tester@example.com", busy_polls=1):
        self.answer = answer
        self.account = account
        self.busy_polls = busy_polls
        self.lock = threading.RLock()
        self.conversations = {}  # id -> list of [message, reply, polls left]
        self.current = None
        self.mode = "chat"
        self.draft = ""
        self.sidebar = False
        self.dialog = ""
        self.foreground = False
        self.idle_ms = 999_999
        self.sent = []  # (conversation, message)
        self.fail_after_send = 0
        self.stuck = 0  # how many more messages stay on the page without Gemini opening a conversation for them
        self.pending = ""  # such a message
        self.names, self.naming, self.actions = None, None, False  # names of conversations, if they have a menu; the text in "Rename this chat"; is the menu open
        self.steps, self.stopped = False, 0  # does it show a new step at every look; how often "stop" was pressed
        self.confirms, self.confirming = False, False  # does it ask before it stops, as the desktop app does; is that question open
        self.confirm_late = 0  # how many looks at the page show neither the stop button nor yet that question
        self.on_stop = None  # called when Gemini really stops
        self.lost = False  # does a conversation without an answer disappear when the page is loaded anew
        self.lose_clicks = 0
        self.on_fill = None  # called once, right after the input box was filled
        self.parked = 0  # how often the window was moved aside; 0 means it is never covered
        self.at_edge = False
        self.die_parked = 0
        self.down = 0
        self.closed = 0
        self.locked = 0  # how many more times the computer is found locked
        self.hung = False  # Windows says the window does not answer
        self.model = "Carbon"
        self.models = {"Hydrogen": True, "Neon": True, "Carbon": True}  # name -> True, False (greyed out) or "upsell"
        self.picker = False
        self.thinking = None  # None: no thinking levels; else "低", "中" or "高"
        self.levels_open = False
        self.offer = False
        self.plan, self.upgrade = "", False  # what follows the account's name, and whether there is an "Upgrade" button
        self.folders, self.folder_menu, self.chosen = [], False, []  # connected folders, is their list open, those for this task
        self.dialog_buttons = []  # names of buttons in `dialog`
        self.answer_given = None
        self.flashed = 0
        self.asks, self.allowed = 0, []  # how often it first asks to use the remote computer; the buttons that were pressed
        self.map = {}

    def bridge(self):
        return FakeBridge(self)

    # what the page does -------------------------------------------------------------------

    def press_send(self):
        if self.lose_clicks:
            self.lose_clicks -= 1
            return
        text, self.draft = self.draft, ""
        if self.stuck and self.current is None:
            self.stuck, self.pending = self.stuck - 1, text
            return
        if self.current is None:
            self.current = f"{len(self.conversations) + 1:016x}"
            self.conversations[self.current] = []
        self.conversations[self.current].append([text, self.answer(text, self.current), self.busy_polls])
        self.sent.append((self.current, text))
        if self.fail_after_send:
            self.fail_after_send -= 1
            raise BridgeError("window died right after the click")

    def items(self):
        out, self.map = [], {}

        def add(kind, name="", action=None, **kw):
            self.map[len(out)] = action
            out.append({"i": len(out), "type": kind, "name": name, "rect": [0, 0, 1, 1], **kw})

        tail = f"/{self.current}" if self.current else ""
        add("document", "Google Gemini", value=f"https://gemini.google.com/u/1/app{tail}?pli=1")
        add("button", "关闭边栏" if self.sidebar else "打开边栏", "sidebar", expand=int(self.sidebar))
        add("link", "发起新对话", "new", value="https://gemini.google.com/u/1/app")
        if self.sidebar:
            for cid in reversed(self.conversations):
                add("link", "some title", ("open", cid), value=f"https://gemini.google.com/u/1/app/{cid}?pli=1")
        add("link", f"Google 账号：T ({self.account}){self.plan}", value="https://accounts.google.com/SignOutOptions")
        if self.upgrade:
            add("button", " 升级")
        busy = bool(self.pending)
        if self.pending:
            add("text", "你说 " + self.pending[:100], cls="cdk-visually-hidden screen-reader-user-query-label")
        for n, turn in enumerate(self.conversations.get(self.current, [])):
            text, reply, left = turn[:3]  # a fourth part: the card it ended with was answered
            add("text", "你说 " + text[:100], cls="cdk-visually-hidden screen-reader-user-query-label")
            add("text", text, cls="")
            add("text", "Gemini 说", cls="cdk-visually-hidden screen-reader-model-response-label")
            waits = self.asks and n == len(self.conversations[self.current]) - 1
            if waits or turn[3:]:  # as of 31 December 2026
                add("text", "Let Gemini run this task on a remote computer with network access?")
                add("group", cls="gem-banner-container ng-star-inserted")
                add("text", "Let Gemini run this task on a remote computer with network access?", cls="header-text gds-body-m ng-star-inserted")
                add("text", "python3 - << 'EOF'")
                for button in ("不允许", "允许一次", "在此对话中允许"):
                    add("button", button, ("allow", button), cls="mdc-button", **({} if waits else {"disabled": True}))
                continue
            if left > 0:
                busy = True
                turn[2] -= 1
                if self.steps:
                    add("text", f"step {left}")
                continue
            for part in re.split(r"(?ms)^(`{4,}text\n.*?\n`{4,})$", reply or "(stopped)"):
                m = re.match(r"(?s)`{4,}text\n(.*)\n`{4,}$", part)
                if m:
                    add("text", "Plaintext")
                    add("button", "复制代码")
                    add("group", "代码段", cls="code-container formatted")
                    add("text", "\n" + re.sub(r"\n+", lambda r: "\n" * (len(r.group()) + 1), m.group(1)) + "\n\n" if "\n" in m.group(1) else m.group(1))
                else:
                    for line in filter(str.strip, part.split("\n")):
                        add("text", line)
        add("button", f"打开模式选择器，当前模式为“{self.model}{' ' + self.thinking if self.thinking else ''}”", "picker")
        if self.picker:
            for name, usable in self.models.items():
                if usable == "missing":
                    continue
                add("radio", ("已选中 " if name == self.model else "") + f"4 {name}", ("model", name), selected=name == self.model, **({} if usable else {"disabled": True}))
            if self.thinking:
                add("menuitem", "思考等级", "levels", expand=int(self.levels_open))
                for level in ("低", "中", "高") if self.levels_open else ():
                    add("radio", f"{level} 说明", ("level", level), selected=level == self.thinking)
        if self.offer:
            add("group", "Unlock", cls="mat-mdc-dialog-container upsell-sheet")
            add("text", "Unlock 4 Carbon")
            add("button", "Upgrade", "upgrade")
            add("button", "Not now", "not-now")
        if self.naming is not None:
            out, self.map = out[:1], {0: None}
            add("window", "Rename this chat", cls="mat-mdc-dialog-container mdc-dialog")
            add("text", "Rename this chat", cls="mat-mdc-dialog-title")
            add("edit", "Rename this chat", "name", cls="native-input", value=self.naming)
            add("button", "Cancel", "cancel-name")
            add("button", "Rename", "save-name", **({"disabled": True} if self.naming in ("", self.names.get(self.current, "")) else {}))
            return out
        if self.confirming and self.confirm_late:
            self.confirm_late -= 1
            return [o for o in out if not o["name"].startswith("停止")]
        if self.confirming:  # as of 29 December 2026
            out, self.map = out[:1], {0: None}
            add("window", "Cancel response generation?", cls="mat-mdc-dialog-container mdc-dialog cdk-dialog-container mat-mdc-dialog-container-with-actions mdc-dialog--open", rect=[0, 0, 9, 9])
            add("text", "Cancel response generation?")
            add("text", "To ask a new question, you can wait until the response is cancelled or start a new chat.")
            add("button", "No", "stop-no", cls="mdc-button mat-mdc-button")
            add("button", "Yes, cancel", "stop-yes", cls="mdc-button mat-mdc-button")
            return out
        if self.names is not None and self.current:
            add("button", "Open menu for conversation actions.", "actions", expand=int(self.actions))
            for entry in ("Pin", "Rename", "Delete") if self.actions else ():
                add("menuitem", entry, ("entry", entry))
        if self.offer == "covering":  # as of 28 December 2026: nothing says "upsell", and the page behind it is gone
            out, self.map = out[:1], {0: None}
            add("group", cls="mat-mdc-dialog-container mdc-dialog cdk-dialog-container mdc-dialog--open")
            add("text", "解锁Carbon", cls="upsell-sheet-title gds-headline-l")
            add("text", "US$99.99/月")
            add("button", "升级", "upgrade")
            add("button", "以后再说", "not-now")
            return out
        add("edit", "为 Gemini 输入提示", "edit", cls="ql-editor" + ("" if self.draft else " ql-blank"), value=self.draft or "描述任务\n")
        if self.draft and not busy:
            add("button", "发送", "send")
        if busy:
            add("button", "停止回答", "stop")
        if self.current is None:
            add("button", "对话", ("mode", "chat"), cls="gem-segmented-button-action", toggle=int(self.mode == "chat"))
            add("button", "任务", ("mode", "task"), cls="gem-segmented-button-action", toggle=int(self.mode == "task"))
            if self.mode == "task" and self.folders:
                names = [f.replace("/", "\\").split("\\")[-1] for f in self.chosen]
                add("button", names[0] if names else "文件夹", "folders", expand=int(self.folder_menu), cls="folder-chip" + (" has-selection" if names else ""))
                if names:
                    add("button", "移除附加的文件夹", "clear-folders", cls="clear-folder-button ng-star-inserted")
                for f in self.folders if self.folder_menu else ():
                    add("listitem", f"{f.split(chr(92))[-1]} {f}", ("chosen", f), selected=f in self.chosen, cls="folder-menu-item ng-star-inserted")
                if self.folder_menu:
                    add("button", "添加新文件夹", "never", cls="add-folder-item")
        if self.dialog:
            add("group", cls="mat-mdc-dialog-container")
            add("text", self.dialog)
            for name in self.dialog_buttons:
                add("button", name, ("dialog", name))
        return out


class NewGemini(FakeGemini):
    """The new layout as seen in December 2026: messages in named groups, mode tabs, code as one element.

    What an action did is only visible after the next one, and the input box ignores what is put into it unless
    the browser extension is there (`helper`).
    """

    def __init__(self, answer, helper=True, **kw):
        super().__init__(answer, **kw)
        self.helper, self.shown, self.menu = helper, None, False
        self.titles, self.actions, self.naming = {}, False, None  # names of conversations; is their menu open; what is typed in "Rename chat"
        self.can_rename = True
        self.takes_files, self.files, self.uploads, self.sent_files = False, {}, 0, []  # files in the input box; how long they still upload
        self.level, self.levels = "Low", False

    def items(self):
        out, self.map = [], {}

        def add(kind, name="", action=None, rect=(0, 0, 200, 20), **kw):
            self.map[len(out)] = action
            out.append({"i": len(out), "type": kind, "name": name, "rect": list(rect), **kw})

        add("document", "Google Gemini", value="https://gemini.google.com/app" + (f"/{self.current}" if self.current else ""))
        if self.naming is not None:  # everything behind the dialog is hidden
            add("group", cls="route-island-host ng-star-inserted")
            add("window", "Rename chat", aid="_r_2f_")
            add("edit", "Chat name", "name", value=self.naming)
            add("button", "Cancel", "cancel-name")
            add("button", "Rename", "save-name", **({"disabled": True} if self.naming in ("", self.titles.get(self.current, "")) else {}))
            return out
        add("button", f"Google Account: T ({self.account}), Google membership", expand=0)
        add("button", "Main menu", "sidebar")
        add("group", cls="route-island-host ng-star-inserted")
        if self.sidebar:
            add("group", cls="mat-drawer mat-sidenav mystuff-side-nav-update mat-drawer-over", rect=(0, 0, 500, 900))
            add("button", "Close sidebar", "close-sidebar", expand=1)
            for cid in reversed(self.conversations):
                add("link", "some title", ("open", cid), value=f"https://gemini.google.com/app/{cid}")
            return out
        add("button", f"Selected model: {self.model}", "menu", aid="base-ui-_r_1_", expand=int(self.menu))
        if self.menu:
            for name in ("Helium", "Neon", "Carbon"):
                add("radio", f"Code & complex work {name}", ("model", name), selected=name == self.model)
            add("menuitem", f"Thinking level {self.level}", "levels", expand=int(self.levels))
            for level in ("Low", "High") if self.levels else ():
                add("radio", level, ("level", level), selected=level == self.level)
        if self.current:
            add("button", "New chat", "new")
            add("button", "Open menu for conversation actions.", "actions", expand=int(self.actions))
            for entry in ("Pin", "Rename", "Delete") if self.actions else ():
                if entry != "Rename" or self.can_rename:
                    add("menuitem", entry, entry)
        busy, y = False, 100
        for n, turn in enumerate(self.conversations.get(self.current, []), 1):
            text, reply, left = turn
            tag = f" (turn {n})" if n > 1 else ""
            add("group", "You" + tag)
            add("text", text)
            add("button", "Copy prompt")
            add("group", "Gemini" + tag)
            if left > 0:
                busy = True
                turn[2] -= 1
                continue
            for part in re.split(r"(?ms)^(`{4,}text\n.*?\n`{4,})$", reply or "(stopped)"):
                m = re.match(r"(?s)`{4,}text\n(.*)\n`{4,}$", part)
                y += 100
                if m:
                    add("text", "text")
                    add("button", "Download code")
                    add("button", "Copy code")
                    add("group", "text code", cls="base-ui-disable-scrollbar", rect=(0, y, 200, 90))
                    half = len(m.group(1)) // 2  # coloured code comes in pieces
                    add("text", m.group(1)[:half], rect=(0, y + 5, 200, 40))
                    add("text", m.group(1)[half:] + "\n", rect=(0, y + 45, 200, 40))
                else:
                    for line in filter(str.strip, part.split("\n")):
                        add("text", line, rect=(0, y + 2, 200, 20))
            add("toolbar", "Response actions")
            add("button", "Copy response")
            add("text", "Gemini can make mistakes.")
        if self.files:
            add("list", "Attached files")
            self.uploads = max(0, self.uploads - 1)
            for name in self.files:
                add("button", f"Remove {name}", ("unfile", name))
                if self.uploads:
                    add("progress", f"Uploading {name}")
        add("edit", "Ask Gemini", "edit", value=self.draft or "\n")
        if self.helper:
            add("edit", "GeminiDock relay" + (", takes files" if self.takes_files else ""), "relay", aid="geminidock-relay")
        if (self.draft or self.files) and not busy:
            add("button", "Send message", "send")
        if busy:
            add("button", "Stop response", "stop")
        if self.current is None:
            add("group", "Suggested prompts")
            for name in ("Send me a weekly industry news digest", "Stop my doomscrolling", "Submit my tax return"):  # pressing one starts it
                add("button", name, "suggestion")
            for name in ("Chat", "Task"):
                add("tabitem", name, ("mode", name.lower()), aid=f"base-ui-_{name}", selected=self.mode == name.lower())
        return out

    def do(self, cmd, a):
        if cmd == "snapshot":
            self.shown = self.shown or self.items()
            return {"items": self.shown}
        if cmd == "reveal":
            self.shown = None
            return {}
        self.shown = self.shown or self.items()  # stays on the screen until something else happens
        action = self.map.get(a["i"])
        if cmd == "set_value":
            if action == "name":
                self.naming = a["text"]
            if action == "relay" and a["text"].startswith(FILE_TO_RELAY):
                file = json.loads(a["text"][len(FILE_TO_RELAY):])
                self.files[file["name"]], self.uploads = file["text"], 3
            elif action == "relay" and a["text"]:  # a page is not told about an empty value in an empty field
                self.draft = a["text"] if a["text"].strip() else ""
            return {}
        if cmd == "toggle" or cmd in ("expand", "collapse") and action not in ("menu", "levels", "close-sidebar", "actions"):
            raise BridgeError(f"{cmd}: InvalidOperationException: pattern not supported by element")
        if action == "menu":
            if self.menu == (cmd == "expand"):
                raise BridgeError(f"{cmd}: InvalidOperationException: Operation is not valid due to the current state of the object.")
            self.menu, self.levels = not self.menu, False
        elif action == "levels":
            self.levels = True
        elif action == "suggestion":
            raise AssertionError("that is not ours to start")
        elif action == "actions":
            self.actions = cmd == "expand"
        elif action == "Rename":
            self.actions, self.naming = False, self.titles.get(self.current, "")
        elif action in ("Pin", "Delete"):
            raise AssertionError(f"never {action}")
        elif action == "save-name":
            self.titles[self.current], self.naming = self.naming, None
        elif action == "cancel-name":
            self.naming = None
        elif action == "sidebar":
            self.sidebar = not self.sidebar
        elif action == "close-sidebar":
            self.sidebar = False
        elif action == "send":
            assert not self.uploads, "sent before the file was there"
            self.sent_files.append(self.files)
            self.files = {}
            self.press_send()
        elif action == "new":
            self.current, self.mode = None, "chat"
        elif action == "stop":
            self.conversations[self.current][-1][2] = 0
        elif isinstance(action, tuple):
            kind, value = action
            if kind == "open":
                self.current, self.sidebar = value, False
            elif kind == "unfile":
                del self.files[value]
            else:
                setattr(self, kind, value)
        return {}


class FakeBridge:
    def __init__(self, page):
        self.page = page

    def close(self):
        pass

    def call(self, cmd, timeout=30, **a):
        page = self.page
        with page.lock:
            if page.die_parked and page.at_edge and cmd == "snapshot":
                page.die_parked -= 1
                raise BridgeDead("killed while the window was parked")
            if page.down and cmd == "snapshot":
                page.down -= 1
                raise BridgeError("not responding")
            if cmd == "windows":
                return {"windows": [{"hwnd": 7, "title": "Gemini", "class": "Chrome_WidgetWin_1", "w": 1000, "minimized": False, "hung": page.hung}]}
            if isinstance(page, NewGemini) and cmd in ("snapshot", "reveal", "set_value", "invoke", "select", "toggle", "expand", "collapse", "scroll"):
                return page.do(cmd, a)
            if cmd == "snapshot":
                return {"items": page.items()}
            if cmd == "foreground":
                page.locked = max(0, page.locked - 1)
                return {"hwnd": 7 if page.foreground else 1, "pid": 1, "idle_ms": page.idle_ms, "locked": bool(page.locked)}
            if cmd == "park":
                if not page.parked:
                    return {"parked": False}
                page.parked += 1
                page.at_edge = True
                return {"parked": True, "record": {"hwnd": 7, "x": 5, "y": 6, "minimized": False, "topmost": False, "above": 0}}
            if cmd == "flash":
                page.flashed += 1
                return {}
            if cmd == "close":
                page.closed, page.pending = page.closed + 1, ""
                if page.lost and page.current and page.conversations[page.current][-1][2] > 0:
                    page.conversations[page.current].pop()
                    if not page.conversations[page.current]:
                        del page.conversations[page.current]
                        page.current = None
                return {"closed": True}
            if cmd == "unpark":
                assert a["x"] == 5
                page.at_edge = False
                return {}
            if cmd == "set_value" and page.map.get(a["i"]) == "name":
                page.naming = a["text"]
                return {}
            if cmd == "set_value":
                page.draft = a["text"]
                if page.on_fill and a["text"]:
                    hook, page.on_fill = page.on_fill, None
                    hook(page)
                return {}
            action = page.map.get(a.get("i"))
            if action == "send":
                page.press_send()
            elif action == "new":
                page.current, page.mode, page.pending = None, "chat", ""
            elif action == "picker":
                page.picker = not page.picker
            elif isinstance(action, tuple) and action[0] == "model":
                if page.models[action[1]] in ("upsell", "covering"):
                    page.offer, page.picker = page.models[action[1]], False
                else:
                    page.model, page.picker = action[1], False
            elif action == "levels":
                page.levels_open = True
            elif isinstance(action, tuple) and action[0] == "level":
                page.thinking, page.picker, page.levels_open = action[1], False, False
            elif isinstance(action, tuple) and action[0] == "dialog":
                page.dialog, page.dialog_buttons, page.answer_given = "", [], action[1]
            elif isinstance(action, tuple) and action[0] == "allow":
                turns = page.conversations[page.current]
                turns.append(["Allow for this chat" if action[1] == "在此对话中允许" else action[1], turns[-1][1], page.busy_polls])
                turns[-2].append("answered")
                page.asks -= 1
                page.allowed.append(action[1])
            elif action == "not-now":
                page.offer = False
            elif action == "upgrade":
                raise AssertionError("never upgrade")
            elif action == "sidebar":
                page.sidebar = True
            elif action == "actions":
                page.actions = cmd != "collapse"
            elif isinstance(action, tuple) and action[0] == "entry":
                assert action[1] == "Rename", action[1]
                page.actions, page.naming = False, page.names.get(page.current, "")
            elif action == "save-name":
                page.names[page.current], page.naming = page.naming, None
            elif action == "cancel-name":
                page.naming = None
            elif action == "folders":
                page.folder_menu = not page.folder_menu
            elif action == "never":
                raise AssertionError("connecting a folder is up to the person")
            elif isinstance(action, tuple) and action[0] == "chosen":
                page.chosen, page.folder_menu = [*page.chosen, action[1]], False
            elif action == "clear-folders":
                page.chosen = []
            elif action == "stop" and page.confirms:
                page.confirming = True
            elif action == "stop-no":
                page.confirming = False
            elif action in ("stop", "stop-yes") and not page.pending:
                page.confirming = False
                page.stopped += 1
                page.conversations[page.current][-1][2] = 0
                if page.on_stop:
                    page.on_stop()
            elif isinstance(action, tuple) and action[0] == "open":
                page.current = action[1]
            elif isinstance(action, tuple) and action[0] == "mode":
                page.mode = action[1]
            return {}


def block(text):
    return f"````text\n{text}\n````"


def done(message):
    return done_line(*whose(message))


REPORT = block("@@report\nstatus: ok\n结果: 完成\n改动: 见上\n验证: 通过\n没做完: 无\n要我接手: 无\n@@end")
