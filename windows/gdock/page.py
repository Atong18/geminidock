"""Reads a Gemini page out of a UI Automation snapshot. Pure functions, no I/O.

The desktop app and gemini.google.com render the same page, so one reader covers both.
Control names are matched in Simplified Chinese, Traditional Chinese and English.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field

from .protocol import whose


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
RENAME_DIALOG = re.compile(r"^(?:Rename (?:this )?(?:chat|conversation)|重命名(?:此|这个)?(?:对话|会话|聊天)|重新命名)", re.I)
# Seen on 29 December 2026 in the desktop app: stopping a task has to be confirmed, with "No" or "Yes, cancel".
STOP_DIALOG = re.compile(r"^(?:Cancel|Stop) (?:the )?(?:response|generati)|^(?:要|是否)?(?:取消|停止)(?:生成)?(?:回答|回复|回覆|生成)", re.I)
STOP_YES = re.compile(r"^(?:yes\b|是(?:$|[，,的]))", re.I)
STOP_NO = _names("No", "否", "不", "不取消", "不停止")
CONVERSATION_MENU = re.compile(r"^(?:Open menu for conversation actions|打开(?:对话|会话|聊天)操作菜单|開啟對話動作選單)", re.I)
UPGRADE = re.compile(r"^(?:upgrade|升级|升級)", re.I)
# The one-time consent before Task mode: only the person may agree to that.
CONSENT = re.compile(r"Hand off tasks to Gemini|Works on your behalf|把任务交给 Gemini|代表你执行|代你执行", re.I)
WELCOME = re.compile(r"^Let.s get started|^开始使用 Gemini|^欢迎使用", re.I)
THINKING = re.compile(r"^(思考等级|思考等級|思考程度|Thinking level)", re.I)
# The card in an answer before Gemini runs code on Google's remote computer, as seen on 31 December 2026. The buttons were
# in Chinese and the question in English; a Chinese question has not been seen yet.
REMOTE = re.compile(r"^(?:Let|Allow) Gemini (?:to )?run this task on a remote computer|Gemini.{0,40}(?:远程|遠端)(?:计算机|电脑|電腦)", re.I)
ALLOW_CHAT = _names("在此对话中允许", "Allow for this chat", "在此對話中允許", "在這個對話中允許")
ALLOW_ONCE = _names("允许一次", "Allow once", "允許一次")
# What the app then sends in the person's name. It belongs to the message that led to the card.
_CARD_ANSWER = re.compile(r"^(?:You said|你说|您说|你說|您說)?\s*[:：]?\s*(?:Allow for this chat|Allow once|Don.t allow|在此对话中允许|允许一次|不允许|在此對話中允許|在這個對話中允許|允許一次|不允許)\s*$", re.I)
# A reminder that only has to be closed, seen on 31 December 2026: "You've been chatting for a while now, so it might be time for a break."
BREAK = re.compile(r"^(?:Time for|Take) a break|^(?:该|要不要|是时候)?休息(?:一下|片刻)|^該休息", re.I)
BREAK_OK = _names("Close", "Dismiss", "Got it", "OK", "Okay", "Continue", "Continue chatting", "Keep chatting", "关闭", "忽略", "知道了", "好", "好的", "确定", "继续", "继续聊天", "继续对话",
                  "關閉", "知道了", "好的", "確定", "繼續", "繼續對話")
SIGN_IN = _names("登录", "Sign in", "登入")

# The new layout names the group around every message: "You", "Gemini", "You (turn 2)".
_YOU = re.compile(r"^(?:You|你|您)(?: ?[(（].{1,12}[)）])?$")
_GEMINI = re.compile(r"^Gemini(?: ?[(（].{1,12}[)）])?$")
_PICKED = re.compile(r"^(?:Selected model|已选模型|所选模型|已選模型|所選模型)\s*[:：]\s*(.+)$", re.I)
RELAY = "geminidock-relay"
_FILES = _names("Attached files", "附加的文件", "已附加的文件", "附件", "附加檔案")
_OUR_FILE = re.compile(r"(说明-\d{4}-\d{6}-[0-9a-f]{6}-\d+\.md)$")  # named by protocol.as_file
_CODE_BUTTONS = _names("Copy code", "Download code", "复制代码", "下载代码", "複製程式碼", "下載程式碼")
_ACTIONS = _names("Response actions", "Copy response", "回答操作", "复制回答", "複製回覆", "复制回复")

_CONV = re.compile(r"gemini\.google\.com/(?:u/\d+/)?app/([0-9a-f]{8,})")
_SIDE_PAGE = re.compile(r"gemini\.google\.com/(?:u/\d+/)?(?:customize|library|mystuff|search)\b")
_ACCOUNT = re.compile(r"^Google (?:[账帐][号户]|帳[號戶]|Account)\s*[：:].*?\(([^()\s]+@[^()\s]+)\)(.*)", re.S)
MODEL_WORDS = re.compile(r"hydrogen|helium|neon|carbon|氢|氦|霓虹|碳", re.I)
_MODEL = re.compile(r"(?:mode picker, currently|模式选择器，当前(?:模式|设置)为|模式挑選器，目前(?:模式|設定)為)(.+)", re.I)
_MODEL_SUFFIX = re.compile(r"^(.+?),\s*(?:Choose model|Select model|选择模式|选择模型|選擇模式|選擇模型)\s*$", re.I)
_PLAN_WORD = re.compile(r"\b(ultra|pro|plus|free)\b", re.I)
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
    upgrade: bool = False  # there is an "Upgrade" button, as on every page of a free account
    decline: int | None = None  # the button that dismisses an offer or introduction in a dialog
    consent: bool = False  # the dialog asks the person to agree to Task mode
    consent_buttons: list[tuple[int, str]] = field(default_factory=list)
    mode: str = ""
    generating: bool = False
    signed_out: bool = False
    unsupported: bool = False  # the new layout, whose input box ignores UI Automation, without our browser extension
    anchor: int | None = None  # new layout: a control that is on screen, see Ui.read
    rename_cancel: int | None = None  # the "Cancel" button of the dialog that renames a conversation
    stop_yes: int | None = None  # the buttons of the question whether to really stop Gemini
    stop_no: int | None = None
    begun: bool = False  # has Gemini shown any step of its work on the last message
    remote: tuple[str, int] | None = None  # the message of ours for which Gemini asks to use the remote computer, unanswered
    remote_allow: int | None = None  # the button that agrees to it, for this conversation if there is a choice
    takes_files: bool = False  # the extension is new enough to attach a file
    attached: dict[str, int] = field(default_factory=dict)  # files of ours in the input box -> the button that removes them
    foreign_file: bool = False  # the person put a file there
    uploading: bool = False
    conversation_menu: int | None = None  # "Open menu for conversation actions."
    relay: int | None = None  # the extension's text field: what is put there ends up in the input box
    editor: int | None = None
    draft: str = ""  # unsent text in the input box
    send: int | None = None
    stop: int | None = None
    new_chat: int | None = None
    side_page: int | None = None  # a link to another page of Gemini, no conversation
    task_button: int | None = None
    chat_button: int | None = None
    folder_button: int | None = None  # desktop app, Task mode: opens the list of connected folders, and shows what is chosen
    folder_chosen: bool = False
    folder_clear: int | None = None  # "Remove attached folders"
    folder_items: list[tuple[int, str, bool]] = field(default_factory=list)  # the open list: (element, "name path", chosen)
    sidebar_button: int | None = None
    sidebar_open: bool = False
    sidebar_scroller: int | None = None
    sidebar_scroll_pct: float = -1.0
    covered_by: int | None = None  # button that closes a sidebar lying over the conversation (narrow windows)
    conversations: dict[str, int] = field(default_factory=dict)  # conversation id -> link element
    selected_conversations: set[str] = field(default_factory=set)
    turns: list[Turn] = field(default_factory=list)
    foreign_turn_last: bool = False
    progress: list[str] = field(default_factory=list)  # everything said since the last message, the steps of a task included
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


def _extract_model(text: str) -> str:
    text = text.strip()
    m = _PICKED.match(text)
    if m:
        return m.group(1).strip()
    m = _MODEL.search(text)
    if m:
        val = m.group(1).strip(' “”"「」')
        s = _MODEL_SUFFIX.match(val)
        return (s.group(1) if s else val).strip(' “”"「」')
    s = _MODEL_SUFFIX.match(text)
    if s and MODEL_WORDS.search(s.group(1)):
        return s.group(1).strip(' “”"「」')
    return ""


def _valid_rect(o: dict) -> tuple[int, int, int, int] | None:
    r = o.get("rect")
    if isinstance(r, (list, tuple)) and len(r) == 4 and r[2] > 1 and r[3] > 1:
        return int(r[0]), int(r[1]), int(r[2]), int(r[3])
    return None


def _in_rect(o: dict, box: tuple[int, int, int, int] | None, pad: int = 4) -> bool:
    if box is None:
        return True
    r = o.get("rect")
    if not (isinstance(r, (list, tuple)) and len(r) == 4):
        return True
    if r[2] <= 0 or r[3] <= 0:
        return False
    x, y, w, h = box
    rx, ry, rw, rh = r
    return (x - pad) <= rx and (rx + rw) <= (x + w + pad) and ry < (y + h + pad) and (ry + rh) > (y - pad)


def _in_any_rect(o: dict, boxes: list[tuple[int, int, int, int]], unbounded: bool) -> bool:
    r = o.get("rect")
    if isinstance(r, (list, tuple)) and len(r) == 4 and (r[2] <= 0 or r[3] <= 0):
        return False
    return unbounded or any(_in_rect(o, b) for b in boxes)


def _pick_sidebar_scroller(
    scrollables: list[tuple[int, str, tuple[int, int, int, int] | None, float]],
    sidebar_rects: list[tuple[int, int, int, int]],
    conv_rects: list[tuple[int, int, int, int]],
) -> tuple[int | None, float]:
    def inside(rect: tuple[int, int, int, int] | None, box: tuple[int, int, int, int]) -> bool:
        return rect is not None and _in_rect({"rect": rect}, box, pad=0)

    def rank_scroller(s: tuple[int, str, tuple[int, int, int, int] | None, float]) -> int:
        cls = s[1]
        if any(k in cls for k in ("infinite-scroller", "history", "conversation")):
            return 0
        return 1 if "sidenav" in cls else 2

    candidates = [
        s for s in scrollables
        if s[2] is not None and s[2][2] >= 100 and s[2][3] >= 100
        and "top-action-list" not in s[1] and "cdk-visually-hidden" not in s[1]
    ]
    in_sidebar = [s for s in candidates if any(inside(s[2], b) for b in sidebar_rects)]
    chosen = min(in_sidebar, key=rank_scroller) if in_sidebar else None
    if chosen is None and conv_rects:
        by_conv = [s for s in candidates if any(inside(cr, s[2]) for cr in conv_rects)]
        chosen = min(by_conv, key=rank_scroller) if by_conv else None
    return (chosen[0], chosen[3]) if chosen is not None else (None, -1.0)


def read_page(items: list[dict]) -> Page:
    page = Page()
    current: Turn | None = None
    in_reply = False
    expect_code = False
    dialog_unbounded = False
    dialog_rects: list[tuple[int, int, int, int]] = []
    dialog: list[str] = []
    non_upsell_dialog: list[str] = []
    decline_in_upsell = False

    dialog_head = ""
    # New layout: inside a message of ours, code block expected, its top and bottom, answer complete, item before was its label
    asking, code_next, code_box, answered, label_at = False, False, None, True, -1
    island = any("route-island-host" in o.get("cls", "") or o.get("aid", "").startswith("base-ui-") for o in items) \
        and not any(o["type"] == "edit" and "ql-editor" in o.get("cls", "") for o in items)  # parts of it also turn up around the old input box
    in_box = False  # new layout: among the files in the input box
    renaming, any_button = False, None
    steps = False  # among the steps shown while Gemini thinks
    card = ""  # the card in an answer: "open", then "remote" if it is about the remote computer
    status_line, member, overlay, thinking, upsell_unbounded = "", False, False, False, False
    upsell_rects: list[tuple[int, int, int, int]] = []
    sidebar_rects: list[tuple[int, int, int, int]] = []
    conv_rects: list[tuple[int, int, int, int]] = []
    scrollables: list[tuple[int, str, tuple[int, int, int, int] | None, float]] = []
    sidebar_names = _names("Side Navigation", "侧边栏", "侧栏", "側欄", "側邊欄")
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
        if "screen-reader-user-query-label" in cls or island and kind == "group" and _YOU.match(name.strip()):
            page.progress = []
        elif kind in ("text", "button") and name.strip():
            page.progress.append(name.strip())

        if "screen-reader-user-query-label" in cls:
            page.begun = steps = False
        elif "thinking-collapsible" in cls:
            steps = True
        elif "model-response-label" in cls:
            steps = False
        elif steps and kind == "text" and name.strip():
            page.begun = True
        if "gem-banner-container" in cls or "screen-reader-user-query-label" in cls:  # a message after a card means it was answered
            card, page.remote, page.remote_allow = "open" if "gem-banner-container" in cls else "", None, None
        elif card == "open" and kind == "text" and "header-text" in cls:
            card = "remote" if REMOTE.search(name.strip()) else ""
        elif card == "remote" and kind == "button" and usable and current is not None and (label in ALLOW_CHAT or label in ALLOW_ONCE and page.remote_allow is None):
            page.remote, page.remote_allow = (current.task_id, current.round), i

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
                if island and not _PLAN_WORD.search(tail):  # it says no more than "Google membership", and that only at the top
                    if kind == "button":
                        page.plan = "Paid" if tail else "Free"
                elif kind == "link":  # "Google Account: Name (address) Pro" at the foot of the sidebar
                    page.plan = tail or "Free"
                elif "account-switcher-trigger" in cls and _PLAN_WORD.search(tail):
                    page.plan = tail
                elif tail:  # the round button at the top only says that it is a paying member
                    member = True

        overlay = overlay or "mat-drawer-over" in cls
        if "sidenav-open" in cls or "chat-app-side-nav-open" in cls:
            page.sidebar_open = True
        if label in sidebar_names or any(k in cls for k in ("sidenav-with-history-container", "side-nav-mystuff-update", "mystuff-side-nav", "mat-drawer")):
            srect = _valid_rect(o)
            if srect is not None and srect not in sidebar_rects:
                sidebar_rects.append(srect)
        if o.get("scrollable") and kind != "text":
            pct = o.get("scroll_pct", -1.0)
            scroll_pct = float(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(pct) else -1.0
            scrollables.append((i, cls, _valid_rect(o), scroll_pct))
        is_dialog_root = "mat-mdc-dialog-container" in cls or "mdc-dialog__surface" in cls
        is_dialog_fallback = "mat-mdc-dialog" in cls and not any(k in cls for k in ("mat-mdc-dialog-title", "mat-mdc-dialog-content", "mat-mdc-dialog-actions"))
        is_dialog = is_dialog_root or is_dialog_fallback
        if is_dialog_root:
            dialog_head = ""
        if is_dialog:
            rect = _valid_rect(o)
            if rect is not None:
                if rect not in dialog_rects:
                    dialog_rects.append(rect)
            else:
                dialog_unbounded = True
        if "upsell" in cls and kind not in ("button", "text"):
            rect = _valid_rect(o)
            if is_dialog:
                if rect is not None:
                    if rect not in upsell_rects:
                        upsell_rects.append(rect)
                else:
                    upsell_unbounded = True
            elif rect is not None and rect[2] >= 100 and rect[3] >= 60:
                if rect not in upsell_rects:
                    upsell_rects.append(rect)
        in_dialog_rects = bool(dialog_rects) and any(_in_rect(o, b) for b in dialog_rects)
        in_upsell_here = _in_any_rect(o, upsell_rects, upsell_unbounded and not in_dialog_rects)
        if in_upsell_here and kind == "button" and label in NOT_NOW:
            page.upsell = i
        if _in_any_rect(o, dialog_rects, dialog_unbounded) and kind in ("text", "button") and name.strip() and "ql-" not in cls:
            text = name.strip()
            if not dialog_head:
                dialog_head = text
            dialog.append(text)
            if not in_upsell_here:
                non_upsell_dialog.append(text)
            if kind == "button":
                page.consent_buttons.append((i, text))
                if STOP_DIALOG.match(dialog_head):
                    if STOP_YES.match(text):
                        page.stop_yes = i
                    elif label in STOP_NO:
                        page.stop_no = i
            if kind == "button" and (label in DECLINE or BREAK.match(dialog_head) and label in BREAK_OK or (label in _names("Close", "关闭", "關閉") and WELCOME.match(dialog_head))):
                if page.decline is None or decline_in_upsell or not in_upsell_here:
                    page.decline = i
                    decline_in_upsell = in_upsell_here

        if kind in ("window", "dialog") and RENAME_DIALOG.match(name.strip()):
            renaming = True
        elif renaming and kind == "button" and label in ("cancel", "取消"):
            page.rename_cancel = i
        if kind == "link":
            if label in NEW_CHAT:
                page.new_chat = i
            elif _SIDE_PAGE.search(o.get("value", "")):
                page.side_page = i
            cid = conversation_id(o.get("value", ""))
            if cid:
                page.conversations.setdefault(cid, i)
                crect = _valid_rect(o)
                if crect is not None:
                    conv_rects.append(crect)
                if o.get("selected"):
                    page.selected_conversations.add(cid)
        if kind in ("link", "button") and label in SIGN_IN and "menu" not in cls:
            page.signed_out = True
        if "folder-menu-item" in cls and name.strip():
            page.folder_items.append((i, name.strip(), bool(o.get("selected"))))
        if kind == "button":
            if "folder-chip" in cls:
                page.folder_button, page.folder_chosen = i, "has-selection" in cls
            elif "clear-folder-button" in cls:
                page.folder_clear = i
            if CONVERSATION_MENU.match(name.strip()):
                page.conversation_menu = i
            page.upgrade = page.upgrade or bool(UPGRADE.match(name.strip()))
            found_model = _extract_model(name)
            if found_model:
                page.model = found_model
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
            elif label in SEND and usable:  # the whole name: a suggestion on the start page may well begin with "Send me …"
                page.send = i
            elif label in STOP and usable:
                page.stop = i
                page.generating = True
            elif label in CLOSE_SIDEBAR and o.get("expand", 1) == 1:
                page.sidebar_open = True
                if overlay:
                    page.covered_by = i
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
        elif kind == "tabitem" and island and label in TASK | CHAT:
            if label in TASK:
                page.task_button = i
            else:
                page.chat_button = i
            if o.get("selected"):
                page.mode = "task" if label in TASK else "chat"
        elif kind == "edit" and o.get("aid") == RELAY:
            page.relay = i if island else None  # the old input box takes text directly
            page.takes_files = island and "files" in name
        elif kind == "edit" and renaming:
            pass  # the name of the conversation, not a message
        elif kind == "edit" and island and "OmniboxViewViews" not in cls:
            page.editor = i
            page.draft = o.get("value", "").strip("\n")
            in_reply = asking = False
        elif kind == "edit" and "ql-editor" in cls:
            page.editor = i
            page.draft = "" if "ql-blank" in cls else o.get("value", "").strip("\n")
            in_reply = False
        if island:
            ours = _OUR_FILE.search(name.strip()) if in_box else None
            in_box = (in_box or kind == "list" and label in _FILES) and kind != "edit"
            if in_box and kind == "progress":
                page.uploading = True
            elif in_box and kind == "button" and ours:
                page.attached[ours.group(1)] = i
            elif in_box and kind == "button" and re.match(r"remove |移除|删除|刪除", label):
                page.foreign_file = True
            if kind == "button" and label in OPEN_SIDEBAR:
                page.anchor = i
            elif kind == "button" and not o.get("aid", "").startswith("view_") and "CaptionButton" not in cls:  # not one of the browser's own
                any_button = i
            if kind == "group" and _YOU.match(name.strip()):
                current, in_reply, asking, answered, code_next, code_box = None, False, True, False, False, None
                page.foreign_turn_last = True
            elif kind == "group" and _GEMINI.match(name.strip()):
                in_reply, asking = True, False
            elif asking and kind == "text" and current is None:
                m = whose(name)
                if m:
                    current = Turn(*m)
                    page.turns.append(current)
                    page.foreign_turn_last = False
            elif label in _ACTIONS:
                in_reply, answered, code_box = False, True, None
            elif in_reply and current is not None:
                if kind == "button" and label in _CODE_BUTTONS:
                    if label_at == i - 1 and current.segments and current.segments[-1][0] == "text":
                        current.segments.pop()  # the language, shown right before the buttons
                    code_next, code_box = True, None
                elif kind == "group" and code_next:
                    rect = _valid_rect(o)
                    code_next, code_box = False, (rect[1], rect[1] + rect[3]) if rect else (-10**9, 10**9)
                    current.segments.append(("code", ""))
                elif kind == "text":
                    rect = o.get("rect") or [0, 0, 0, 0]
                    if code_box and code_box[0] - 4 <= rect[1] < code_box[1]:  # one element, or one for each colour; line breaks are exact
                        current.segments[-1] = ("code", current.segments[-1][1] + name)
                    else:
                        code_box = None
                        if name.strip():
                            current.segments.append(("text", name.strip()))
                            label_at = i
            continue

        if "screen-reader-user-query-label" in cls:
            m = whose(name)
            in_reply, asking = False, m is None  # the label only has the beginning of the message
            if m is None and current is not None and _CARD_ANSWER.match(name.strip()):
                asking = False
                continue
            if m:
                current = Turn(*m)
                page.turns.append(current)
            else:
                current = None
            page.foreign_turn_last = m is None
        elif "screen-reader-model-response-label" in cls:
            in_reply, asking = True, False
        elif asking and kind == "text" and whose(name):
            current, asking = Turn(*whose(name)), False
            page.turns.append(current)
            page.foreign_turn_last = False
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

    if island:
        page.anchor = any_button if page.anchor is None else page.anchor  # a dialog or the sidebar hides the usual one
        page.unsupported = page.editor is not None and page.relay is None  # both are hidden while a menu or dialog is open
        if current is not None and not answered and not _LIMIT.search(current.text()[-1500:]):
            page.generating = True  # the buttons under an answer appear when it is complete
        for t in page.turns:
            t.segments = [(k, body.strip("\n") if k == "code" else body) for k, body in t.segments]
    if page.decline is None and BREAK.match(dialog_head) and len(page.consent_buttons) == 1:
        page.decline = page.consent_buttons[0][0]
    page.consent = bool(CONSENT.search(" ".join(dialog)))
    if page.consent:
        page.decline = None
        page.upsell = None
        page.dialog = " / ".join(non_upsell_dialog or dialog)[:400]
    elif page.upsell is not None:
        if decline_in_upsell or not non_upsell_dialog:
            page.decline = None
        page.dialog = " / ".join(non_upsell_dialog)[:400]
    else:
        page.dialog = " / ".join(dialog)[:400]
    if page.rename_cancel is not None:  # we opened that one; there is nothing in it for the person to decide
        page.dialog, page.decline = "", None
    if member and page.plan == "Free":
        page.plan = "Paid"
    page.sidebar_scroller, page.sidebar_scroll_pct = _pick_sidebar_scroller(scrollables, sidebar_rects, conv_rects)
    if page.turns:
        m = _LIMIT.search(page.turns[-1].text()[-1500:])
        if m:
            page.limit = m.group(0)
    return page
