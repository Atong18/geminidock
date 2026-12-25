"""Reads a Gemini page out of a UI Automation snapshot. Pure functions, no I/O.

The desktop app and gemini.google.com render the same page, so one reader covers both.
Control names are matched in Simplified Chinese, Traditional Chinese and English.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field


def _names(*names: str) -> frozenset[str]:
    return frozenset(n.casefold() for n in names)


NEW_CHAT = _names("发起新对话", "New chat", "發起新對話", "新對話")
TASK = _names("任务", "Task", "任務")
CHAT = _names("对话", "聊天", "Chat", "對話")
SEND = _names("发送", "Send message", "Send", "提交", "Submit", "傳送", "傳送訊息")
STOP = _names("停止回答", "停止生成", "停止", "Stop response", "Stop generating", "Stop", "停止回覆", "停止產生")
OPEN_SIDEBAR = _names("打开边栏", "Open sidebar", "Main menu", "Expand menu", "主菜单", "開啟側欄", "主選單")
CLOSE_SIDEBAR = _names("关闭边栏", "Close sidebar", "關閉側欄")
NOT_NOW = _names("Not now", "No thanks", "暂时不要", "以后再说", "不用了", "稍后", "暫時不要", "以後再說")
# Buttons that turn an offer or an introduction down and leave everything as it was.
DECLINE = _names("Not now", "No thanks", "Maybe later", "Skip", "暂时不要", "以后再说", "不用了", "稍后", "跳过", "暫時不要", "以後再說",
                 "不关联内容应用，直接使用", "Continue without connecting apps", "Use without connecting apps")
# The one-time consent before Task mode: only the person may agree to that.
CONSENT = re.compile(r"Hand off tasks to Gemini|Works on your behalf|把任务交给 Gemini|代表你执行|代你执行", re.I)
WELCOME = re.compile(r"^Let.s get started|^开始使用 Gemini|^欢迎使用", re.I)
THINKING = re.compile(r"^(思考等级|思考等級|思考程度|Thinking level)", re.I)
SIGN_IN = _names("登录", "Sign in", "登入")

_CONV = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([0-9a-f]{8,})")
_MARK = re.compile(r"\[GDOCK task=(\S+) round=(\d+)\]")
_ACCOUNT = re.compile(r"^Google (?:[账帐][号户]|帳[號戶]|Account)\s*[：:].*?\(([^()\s]+@[^()\s]+)\)(.*)", re.S)
MODEL_WORDS = re.compile(r"hydrogen|neon|carbon|氢|霓虹|碳", re.I)
_MODEL = re.compile(r"(?:mode picker, currently|模式选择器，当前(?:模式|设置)为|模式挑選器，目前(?:模式|設定)為)(.+)", re.I)
_LIMIT = re.compile(r"(已达到.{0,20}(上限|限额)|用量.{0,8}(已用完|达到上限)|reached your .{0,40}limit|limit resets|try again (later|after|at) )", re.I)


@dataclass
class Turn:
    """One message of ours and everything Gemini wrote after it, up to the next message."""

    task_id: str
    round: int
    segments: list[tuple[str, str]] = field(default_factory=list)  # ("text" | "code", content)

    def text(self) -> str:
        return "\n".join(body for kind, body in self.segments if kind == "text")


@dataclass
class Page:
    url: str = ""
    conv_id: str = ""
    account: str = ""  # short hash, never the address itself
    account_label: str = ""  # masked, for messages
    plan: str = ""  # "Ultra", "Pro", "Plus", "Free"; only the sidebar shows it
    model: str = ""  # what the model picker is set to
    model_button: int | None = None
    model_options: list[tuple[int, str, bool, bool]] = field(default_factory=list)  # open picker: (element, name, selected, usable)
    thinking_button: int | None = None  # "Thinking level" in the open picker
    thinking_options: list[tuple[int, str, bool, bool]] = field(default_factory=list)  # lowest first
    upsell: int | None = None  # the "Not now" button of an offer to upgrade
    decline: int | None = None  # the button that dismisses an offer or introduction in a dialog
    consent: bool = False  # the dialog asks the person to agree to Task mode
    consent_buttons: list[tuple[int, str]] = field(default_factory=list)
    mode: str = ""
    generating: bool = False
    signed_out: bool = False
    unsupported: bool = False  # the experimental layout whose input box ignores UI Automation
    editor: int | None = None
    draft: str = ""  # unsent text in the input box
    send: int | None = None
    stop: int | None = None
    new_chat: int | None = None
    task_button: int | None = None
    chat_button: int | None = None
    sidebar_button: int | None = None
    covered_by: int | None = None  # button that closes a sidebar lying over the conversation (narrow windows)
    conversations: dict[str, int] = field(default_factory=dict)  # conversation id -> link element
    turns: list[Turn] = field(default_factory=list)
    foreign_turn_last: bool = False
    dialog: str = ""
    limit: str = ""

    def turn(self, task_id: str, round_no: int) -> Turn | None:
        return next((t for t in reversed(self.turns) if (t.task_id, t.round) == (task_id, round_no)), None)


def conversation_id(url: str) -> str:
    m = _CONV.search(url or "")
    return m.group(1) if m else ""


def decode_code(text: str) -> str:
    """Undo how UI Automation flattens a code block.

    Each line is its own element, so N blank lines between two lines of code arrive as N+2 newlines.
    If a single newline shows up anywhere the block was not flattened and is returned unchanged.
    """
    text = text.replace("\r\n", "\n").strip("\n")
    runs = re.findall(r"\n+", text)
    if runs and all(len(r) >= 2 for r in runs):
        text = re.sub(r"\n{2,}", lambda m: "\n" * (len(m.group()) - 1), text)
    return text


def _mask(address: str) -> str:
    user, _, host = address.partition("@")
    return f"{user[:2]}***@{host}"


def read_page(items: list[dict]) -> Page:
    page = Page()
    current: Turn | None = None
    in_reply = False
    expect_code = False
    dialog_until = None
    dialog: list[str] = []

    status_line, member, overlay, thinking, in_upsell = "", False, False, False, False
    for o in items:
        kind, name, cls = o["type"], o.get("name", ""), o.get("cls", "")
        if "processing-state" in cls:
            status_line = name  # task mode repeats its status ("已完成") as a text right after this element
            continue
        if status_line and kind == "text" and name == status_line:
            continue
        label = name.strip().casefold()
        i = o["i"]
        usable = not o.get("disabled")

        if kind == "document":
            value = o.get("value", "")
            if "google.com" in value and not page.url:
                page.url = value
                page.conv_id = conversation_id(value)
            continue

        if kind in ("link", "button"):
            m = _ACCOUNT.match(name)
            if m:
                address = m.group(1).lower()
                page.account = hashlib.sha256(address.encode()).hexdigest()[:12]
                page.account_label = _mask(address)
                tail = m.group(2).strip()
                if kind == "link":  # "Google Account: Name (address) Pro" at the foot of the sidebar
                    page.plan = tail or "Free"
                elif tail:  # the round button at the top only says that it is a paying member
                    member = True

        overlay = overlay or "mat-drawer-over" in cls
        if "mat-mdc-dialog" in cls or "mdc-dialog__surface" in cls:
            dialog_until = True
        in_upsell = in_upsell or "upsell" in cls
        if in_upsell and kind == "button" and label in NOT_NOW:
            page.upsell = i
        if dialog_until and kind in ("text", "button") and name.strip() and "ql-" not in cls:
            dialog.append(name.strip())
            if kind == "button":
                page.consent_buttons.append((i, name.strip()))
            if kind == "button" and (label in DECLINE or (label in _names("Close", "关闭", "關閉") and WELCOME.match(dialog[0]))):
                page.decline = i

        if kind == "link":
            if label in NEW_CHAT:
                page.new_chat = i
            cid = conversation_id(o.get("value", ""))
            if cid:
                page.conversations.setdefault(cid, i)
        if kind in ("link", "button") and label in SIGN_IN and "menu" not in cls:
            page.signed_out = True
        if kind == "button":
            m = _MODEL.search(name.strip())
            if m:
                page.model = m.group(1).strip(' “”"「」')
                page.model_button = i
            if label in NEW_CHAT and page.new_chat is None:
                page.new_chat = i
            elif label in TASK and "segmented" in cls:
                page.task_button = i
                if o.get("toggle") == 1:
                    page.mode = "task"
            elif label in CHAT and "segmented" in cls:
                page.chat_button = i
                if o.get("toggle") == 1:
                    page.mode = "chat"
            elif label in SEND and usable:
                page.send = i
            elif label in STOP and usable:
                page.stop = i
                page.generating = True
            elif overlay and label in CLOSE_SIDEBAR:
                page.covered_by = i
            elif label in OPEN_SIDEBAR and page.sidebar_button is None and "menu-btn" not in cls and o.get("expand", 0) == 0:
                page.sidebar_button = i
        elif kind == "menuitem" and THINKING.match(name.strip()):
            page.thinking_button, thinking = i, True
        elif kind == "radio" and MODEL_WORDS.search(name):
            page.model_options.append((i, name.strip(), bool(o.get("selected")), usable))
        elif kind == "radio" and thinking:
            page.thinking_options.append((i, name.strip(), bool(o.get("selected")), usable))
        elif kind == "edit" and "ql-editor" in cls:
            page.editor = i
            page.draft = "" if "ql-blank" in cls else o.get("value", "").strip("\n")
            in_reply = False
        if o.get("aid", "").startswith("base-ui-"):
            page.unsupported = True

        if "screen-reader-user-query-label" in cls:
            m = _MARK.search(name)
            in_reply = False
            if m:
                current = Turn(m.group(1), int(m.group(2)))
                page.turns.append(current)
            else:
                current = None
            page.foreign_turn_last = m is None
        elif "screen-reader-model-response-label" in cls:
            in_reply = True
        elif in_reply and "code-container" in cls:
            expect_code = True
            # The block's language label is rendered as a one-word text just before it.
            if current and current.segments and current.segments[-1][0] == "text" and re.fullmatch(r"\S{1,20}", current.segments[-1][1]):
                current.segments.pop()
        elif in_reply and kind == "text" and current is not None:
            if expect_code:
                current.segments.append(("code", decode_code(name)))
                expect_code = False
            elif name.strip():
                current.segments.append(("text", name.strip()))

    page.consent = bool(CONSENT.search(" ".join(dialog)))
    if page.consent:
        page.decline = None  # "No thanks" here would refuse Task mode
    page.dialog = "" if page.upsell is not None else " / ".join(dialog)[:400]  # an offer we brought up ourselves; it is dismissed
    if member and page.plan == "Free":
        page.plan = "Paid"
    if page.turns:
        m = _LIMIT.search(page.turns[-1].text()[-1500:])
        if m:
            page.limit = m.group(0)
    return page
