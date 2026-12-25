"""A stand-in for uia-bridge.exe plus a Gemini page, shaped like real snapshots.

`answer(message, conversation)` decides what Gemini writes back. It may return a string (fenced blocks
become code elements, as in the real tree), or None to stay silent and stop.
"""

import re
import threading

from gdock.bridge import BridgeDead, BridgeError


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
        self.lose_clicks = 0
        self.on_fill = None  # called once, right after the input box was filled
        self.parked = 0  # how often the window was moved aside; 0 means it is never covered
        self.at_edge = False
        self.die_parked = 0
        self.down = 0
        self.closed = 0
        self.model = "Carbon"
        self.models = {"Hydrogen": True, "Neon": True, "Carbon": True}  # name -> True, False (greyed out) or "upsell"
        self.picker = False
        self.thinking = None  # None: no thinking levels; else "低", "中" or "高"
        self.levels_open = False
        self.offer = False
        self.dialog_buttons = []  # names of buttons in `dialog`
        self.answer_given = None
        self.flashed = 0
        self.map = {}

    def bridge(self):
        return FakeBridge(self)

    # what the page does -------------------------------------------------------------------

    def press_send(self):
        if self.lose_clicks:
            self.lose_clicks -= 1
            return
        text, self.draft = self.draft, ""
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
        add("link", f"Google 账号：T ({self.account})", value="https://accounts.google.com/SignOutOptions")
        busy = False
        for n, turn in enumerate(self.conversations.get(self.current, [])):
            text, reply, left = turn
            add("text", "你说 " + text[:100], cls="cdk-visually-hidden screen-reader-user-query-label")
            add("text", text, cls="")
            add("text", "Gemini 说", cls="cdk-visually-hidden screen-reader-model-response-label")
            if left > 0:
                busy = True
                turn[2] -= 1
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
        add("edit", "为 Gemini 输入提示", "edit", cls="ql-editor" + ("" if self.draft else " ql-blank"), value=self.draft or "描述任务\n")
        if self.draft and not busy:
            add("button", "发送", "send")
        if busy:
            add("button", "停止回答", "stop")
        if self.current is None:
            add("button", "对话", ("mode", "chat"), cls="gem-segmented-button-action", toggle=int(self.mode == "chat"))
            add("button", "任务", ("mode", "task"), cls="gem-segmented-button-action", toggle=int(self.mode == "task"))
        if self.dialog:
            add("group", cls="mat-mdc-dialog-container")
            add("text", self.dialog)
            for name in self.dialog_buttons:
                add("button", name, ("dialog", name))
        return out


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
                return {"windows": [{"hwnd": 7, "title": "Gemini", "class": "Chrome_WidgetWin_1", "w": 1000, "minimized": False}]}
            if cmd == "snapshot":
                return {"items": page.items()}
            if cmd == "foreground":
                return {"hwnd": 7 if page.foreground else 1, "pid": 1, "idle_ms": page.idle_ms}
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
                page.closed += 1
                return {"closed": True}
            if cmd == "unpark":
                assert a["x"] == 5
                page.at_edge = False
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
                page.current, page.mode = None, "chat"
            elif action == "picker":
                page.picker = not page.picker
            elif isinstance(action, tuple) and action[0] == "model":
                if page.models[action[1]] == "upsell":
                    page.offer, page.picker = True, False
                else:
                    page.model, page.picker = action[1], False
            elif action == "levels":
                page.levels_open = True
            elif isinstance(action, tuple) and action[0] == "level":
                page.thinking, page.picker, page.levels_open = action[1], False, False
            elif isinstance(action, tuple) and action[0] == "dialog":
                page.dialog, page.dialog_buttons, page.answer_given = "", [], action[1]
            elif action == "not-now":
                page.offer = False
            elif action == "upgrade":
                raise AssertionError("never upgrade")
            elif action == "sidebar":
                page.sidebar = True
            elif action == "stop":
                page.conversations[page.current][-1][2] = 0
            elif isinstance(action, tuple) and action[0] == "open":
                page.current = action[1]
            elif isinstance(action, tuple) and action[0] == "mode":
                page.mode = action[1]
            return {}


def block(text):
    return f"````text\n{text}\n````"


def done(message):
    m = re.search(r"\[GDOCK task=(\S+) round=(\d+)\]", message)
    return f"GDOCK-DONE {m.group(1)}#{m.group(2)}"


REPORT = block("@@report\nstatus: ok\n结果: 完成\n改动: 见上\n验证: 通过\n没做完: 无\n要我接手: 无\n@@end")
