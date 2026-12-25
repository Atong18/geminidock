"""Drives one Gemini window: the desktop app, or gemini.google.com in its own browser window.

Use `with driver.session() as ui:` for every interaction. A session holds the per-surface lock, so
callers never touch the window at the same time, and puts the window back where it was when it ends.
"""

from __future__ import annotations

import contextlib
import json
import msvcrt
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .bridge import Bridge, BridgeDead, BridgeError
from .errors import AccountBlocked, BadRequest, GdockError, NeedsHuman, NoModel, NoTaskMode, SendUncertain, UnsupportedLayout, UserBusy, WindowBusy, WindowUnavailable
from .page import Page, read_page
from .protocol import marker
from .store import STATE_DIR, Store

HOME_URL = "https://gemini.google.com/app"
USER_IDLE_MS = 60_000
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000
PROFILE = re.compile(r"[\w .-]{1,40}")
# Models a task may run on, best first. Pages translated by the browser name them in Chinese.
MODELS = [m.strip() for m in os.environ.get("GEMINIDOCK_MODELS", "Carbon,Neon").split(",") if m.strip()]
MODEL_NAMES = {"carbon": "碳", "neon": "霓虹", "hydrogen": "氢"}
ACCEPT_CONSENT = os.environ.get("GEMINIDOCK_ACCEPT_TASK_CONSENT") == "1"  # agree to the Task mode consent on the person's behalf
TOP_LEVEL = re.compile(r"\s(高|High|極高|极高|Max)$", re.I)  # "Carbon 高": the highest thinking level


def is_model(name: str, model: str) -> bool:
    name = name.casefold()
    return model.casefold() in name or MODEL_NAMES.get(model.casefold(), "\0") in name
LOOK_BACK = 12  # conversations searched for a message that may already have been sent


def spawn_detached(args: list[str], **kw) -> None:
    """Start a process that outlives us, even if the host kills its whole process tree."""
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True, **kw}
    try:
        subprocess.Popen(args, creationflags=DETACHED | BREAKAWAY, **kw)
    except OSError:
        subprocess.Popen(args, creationflags=DETACHED, **kw)


def app_path() -> Path | None:
    p = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Gemini" / "Gemini.exe"
    return p if p.exists() else None


def browser_path() -> Path | None:
    env = os.environ.get("GEMINIDOCK_BROWSER")
    bases = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    options = [Path(env)] if env else [Path(b) / tail for tail in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe") for b in bases if b]
    return next((p for p in options if p.exists()), None)


def browser_profiles() -> list[str]:
    """Profile folders of Chrome or Edge. Empty for a browser we do not know."""
    path = browser_path()
    home = {"chrome": r"Google\Chrome", "msedge": r"Microsoft\Edge"}.get(path.stem.lower()) if path else None
    try:
        state = json.loads((Path(os.environ["LOCALAPPDATA"]) / home / "User Data" / "Local State").read_text("utf-8")) if home else {}
        return sorted((p for p in state["profile"]["info_cache"] if PROFILE.fullmatch(p)), key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p)])
    except (OSError, ValueError, KeyError, TypeError):
        return []


def check_surface(name: str) -> str:
    """'app', 'web' or 'web:<browser profile folder>', e.g. 'web:Profile 2'."""
    if name == "auto":
        return "app" if app_path() else "web"
    if name in ("app", "web") or (name.startswith("web:") and PROFILE.fullmatch(name[4:])):
        return name
    raise BadRequest(f"surface 只能是 auto、app、web 或 web:<浏览器用户目录>，收到 {name!r}")


def owns_profile(aumid: str, profile: str) -> bool:
    """Is this the app window of that profile folder? Chromium names both in the window's taskbar id.

    "Chrome.gemini.google.com_/app" is the default profile, "….UserData.Profile3" another one. Of three
    parts each is cut to 20 characters by dropping its middle. An id that cannot be read is never a match.
    """
    aumid, part = aumid.casefold(), "userdata." + re.sub(r"[^a-z0-9]", "", profile.casefold())
    if not profile:
        return True
    if profile.casefold() == "default":
        return aumid.endswith("com_/app")
    return aumid.endswith("com_/app." + (part if len(part) <= 20 else part[:10] + part[-10:]))


class FileLock:
    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def acquire(self, timeout: float) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+b")
        end = time.monotonic() + timeout
        while True:
            try:
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if time.monotonic() >= end:
                    self.fh.close()
                    self.fh = None
                    return False
                time.sleep(0.1)

    def release(self) -> None:
        if self.fh:
            with contextlib.suppress(OSError):
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            self.fh.close()
            self.fh = None


class Driver:
    def __init__(self, surface: str, store: Store, bridge_factory: Callable[[], Bridge] = Bridge):
        self.surface = surface
        self.store = store
        self._factory = bridge_factory
        self._bridge: Bridge | None = None
        self.opened = False  # did the current session open the window
        self.deadline = float("inf")  # monotonic time after which nothing is waited for any more

    @property
    def bridge(self) -> Bridge:
        if self._bridge is None:
            self._bridge = self._factory()
        return self._bridge

    def close(self) -> None:
        if self._bridge is not None:
            self._bridge.close()
            self._bridge = None

    @contextlib.contextmanager
    def session(self, lock_timeout: float = 600.0):
        lock = FileLock(STATE_DIR / "locks" / (re.sub(r"\W+", "_", self.surface) + ".lock"))
        if not lock.acquire(min(lock_timeout, self.deadline - time.monotonic())):
            raise WindowBusy(f"等了 {lock_timeout:.0f} 秒仍没轮到操作 {self.surface} 窗口")
        self.opened = False
        try:
            self._unpark()  # only does something if an earlier run was killed
            ui = Ui(self.bridge, self._find_window() or self._launch(), self.surface, self.deadline)
            self._park(ui.hwnd)
            yield ui
        except BridgeError:
            self.close()  # a fresh bridge next time
            raise
        finally:
            try:
                self._unpark()
            finally:
                lock.release()

    def _park(self, hwnd: int) -> None:
        """Bring the window to the edge of the screen if it is covered. Its place is noted before it moves."""
        key = f"parked:{self.surface}"
        if json.loads(self.store.kv_get(key) or "{}").get("hwnd") == hwnd:
            return  # it could not be put back earlier and is still there; that record is the true one
        for dry in (True, False):
            out = self.bridge.call("park", hwnd=hwnd, dry=dry)
            if not out.get("parked"):
                return
            self.store.kv_set(key, json.dumps(out["record"]))
        time.sleep(0.4)  # let the page paint once so the tree is current

    def _unpark(self) -> None:
        """Put the window back. The record is kept until that worked, also across a killed bridge or worker."""
        record = self.store.kv_get(f"parked:{self.surface}")
        for _ in range(2 if record else 0):
            try:
                self.bridge.call("unpark", timeout=10, **json.loads(record))
                self.store.kv_set(f"parked:{self.surface}", "")
                return
            except BridgeError:
                self.close()

    # ---- windows -----------------------------------------------------------------------

    def _process(self) -> str:
        if self.surface == "app":
            return "Gemini"
        path = browser_path()
        if path is None:
            raise WindowUnavailable("没找到 Chrome 或 Edge；可用环境变量 GEMINIDOCK_BROWSER 指定浏览器路径")
        return path.stem

    def _windows(self) -> list[dict]:
        return [w for w in self.bridge.call("windows", process=self._process())["windows"] if w["class"].startswith("Chrome_WidgetWin")]

    def _find_window(self) -> int | None:
        windows = self._windows()
        if self.surface == "app":
            return next((w["hwnd"] for w in windows if w["title"] == "Gemini" or w["title"].startswith("Gemini -")), None)
        known = self.store.kv_get(f"hwnd:{self.surface}")
        hit = next((w for w in windows if str(w["hwnd"]) == known), None)
        # The person may have navigated that window elsewhere; then leave it alone and open a new one.
        return hit["hwnd"] if hit and "gemini" in hit["title"].lower() and self._is_ours(hit) else None

    def _is_ours(self, window: dict) -> bool:
        return owns_profile(window.get("aumid", ""), self.surface.partition(":")[2])

    def _launch(self) -> int:
        """Open the window. One launch at a time, so two accounts never take the same new window for theirs."""
        lock = FileLock(STATE_DIR / "locks" / "launch.lock")
        if not lock.acquire(min(120, self.deadline - time.monotonic())):
            raise WindowBusy("等了 120 秒仍没轮到打开窗口")
        try:
            return self._find_window() or self._open_window()
        finally:
            lock.release()

    def _open_window(self) -> int:
        if self.deadline - time.monotonic() < 15:  # it would appear after we stopped looking, and stay
            raise WindowBusy(f"剩余时间不够打开 {self.surface} 窗口")
        before = {w["hwnd"] for w in self._windows()}
        if self.surface == "app":
            path = app_path()
            if path is None:
                raise WindowUnavailable("没安装 Gemini 桌面端（gemini.google/desktop）；也可以改用 surface=web")
            spawn_detached([str(path)])
        else:
            _, _, profile = self.surface.partition(":")
            args = [str(browser_path()), f"--app={HOME_URL}"]
            if profile:
                args.insert(1, f"--profile-directory={profile}")
            spawn_detached(args)
        end = min(time.monotonic() + 40, self.deadline)
        while time.monotonic() < end:
            time.sleep(0.4)
            if self.surface == "app":
                hwnd = self._find_window()
            else:
                hwnd = next((w["hwnd"] for w in self._windows() if w["hwnd"] not in before and w["w"] > 200 and self._is_ours(w)), None)
            if hwnd:
                if self.surface != "app":
                    self.store.claim_window(self.surface, hwnd)
                    self.opened = True
                time.sleep(0.6)
                self.bridge.call("yield_focus", hwnd=hwnd)
                return hwnd
        raise WindowUnavailable(f"{self.surface} 窗口 40 秒内没有打开")

    def close_window(self, ui: "Ui") -> bool:
        """Close the browser window this session opened, unless the person started using it. Returns whether it is gone."""
        if not self.opened or self._find_window() != ui.hwnd or ui.in_use() or ui.read().draft:
            return False
        self.store.kv_set(f"hwnd:{self.surface}", "")  # first, so that nobody picks up a window that is about to go
        return bool(self.bridge.call("close", hwnd=ui.hwnd).get("closed"))


class Ui:
    """One locked session on one window."""

    def __init__(self, bridge: Bridge, hwnd: int, surface: str, deadline: float = float("inf")):
        self.deadline = deadline
        self.alert = True  # flash the taskbar button when only the person can go on
        self.bridge = bridge
        self.hwnd = hwnd
        self.surface = surface

    def read(self) -> Page:
        for attempt in range(8):
            try:
                return read_page(self.bridge.call("snapshot", timeout=min(30.0, max(3.0, self.deadline - time.monotonic())), hwnd=self.hwnd)["items"])
            except BridgeDead:
                raise
            except BridgeError:
                if attempt == 7:
                    raise
                time.sleep(0.25)  # the tree was being rebuilt
        raise AssertionError

    def until(self, test: Callable[[Page], object], timeout: float, step: float = 0.15) -> Page | None:
        end = min(time.monotonic() + timeout, self.deadline)
        while True:
            page = self.read()
            if test(page):
                return page
            if time.monotonic() >= end:
                return None
            time.sleep(step)

    def in_use(self) -> bool:
        fg = self.bridge.call("foreground")
        return fg["hwnd"] == self.hwnd and fg["idle_ms"] < USER_IDLE_MS

    def ready(self) -> Page:
        """Wait for a loaded, signed-in page without a blocking dialog."""
        # A narrow browser window hides the account button inside a conversation, so turns also count as loaded.
        loaded = lambda p: p.dialog or p.signed_out or p.unsupported or (p.editor is not None and (p.account or p.turns or p.foreign_turn_last))  # noqa: E731
        page = self.until(lambda p: loaded(p) or (p.editor is None and (p.covered_by is not None or p.upsell is not None)), 45)
        for _ in range(3):  # offers and introductions are turned down, one after the other
            if page and (page.upsell is not None or page.decline is not None) and not self.in_use():
                self.bridge.call("invoke", i=page.upsell if page.upsell is not None else page.decline)
                page = self.until(loaded, 15)
            elif page and not loaded(page):
                self._close_sidebar(page)
                page = self.until(loaded, 15)
            else:
                break
        if page is None:
            page = self.read()
            if page.editor is None:
                raise WindowUnavailable(f"{self.surface} 的 Gemini 页面没有加载出来")
        if page.unsupported and page.editor is None:
            raise UnsupportedLayout(f"{self.surface} 的账号（{page.account_label or '未知'}）用的是 Gemini 实验性新界面，它的输入框不支持后台填写。请换桌面端（surface=app）或另一个账号")
        if page.signed_out:
            self.flash()
            raise AccountBlocked(f"{self.surface} 里的 Gemini 还没登录，请登录后会自动继续（任务栏上闪烁的就是那个窗口）")
        if page.consent:
            agree = next((i for i, n in page.consent_buttons if n.casefold() in ("continue", "继续", "繼續", "同意", "agree", "i agree")), None)
            if ACCEPT_CONSENT and agree is not None and not self.in_use():
                self.bridge.call("invoke", i=agree)
                if self.until(lambda p: not p.consent, 10):
                    return self.ready()
            self.flash()
            raise AccountBlocked(f"{self.surface} 第一次用任务模式，Gemini 要你本人同意一次：请在任务栏上闪烁的 Gemini 窗口里点「Continue / 继续」，任务会自动接着做")
        if page.dialog:
            self.flash()
            raise AccountBlocked(f"Gemini 弹出了需要你确认的窗口（任务栏上闪烁的那个）：{page.dialog[:120]}")
        return page

    def describe(self) -> dict:
        """Account, plan, model and whether there is a Task mode. The plan is only shown in the sidebar."""
        self.ready()
        # A fresh page shows the account first; the mode switch, the menu and the model follow within about ten seconds.
        page = self.until(lambda p: p.model and (p.task_button is not None or p.conv_id) and (p.plan or p.sidebar_button is not None) or p.dialog, 15) or self.read()
        if page.dialog:  # introductions pop up some seconds after the page
            self.ready()
        task_mode = True if page.task_button is not None else None if page.conv_id else False  # a conversation does not show the switch
        seen = {"model": page.model, "task_mode": task_mode, "conversation": page.conv_id}
        if not page.plan and not self.in_use():
            page = self._open_sidebar(page, lambda p: p.plan) or page
        # The plan is painted a moment after the rest of the line, so "Free" and "Paid" need a second look.
        page = self.until(lambda p: p.plan not in ("", "Free", "Paid"), 3) or self.read()
        if page.dialog:
            self.ready()
        self._close_sidebar(page)
        return {**seen, "account": page.account, "label": page.account_label, "plan": page.plan}

    def flash(self) -> None:
        if self.alert:
            with contextlib.suppress(BridgeError):
                self.bridge.call("flash", hwnd=self.hwnd)

    def _may_navigate(self, page: Page) -> None:
        if page.generating and page.foreign_turn_last:
            raise UserBusy("Gemini 窗口里你自己的对话还在生成，等它结束再开新对话")
        if self.in_use():
            raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
        if page.draft and not page.draft.startswith("[GDOCK "):
            raise UserBusy("Gemini 输入框里有你没发出的内容，发出或清空后继续")

    def start_conversation(self, mode: str) -> Page:
        page = self.ready()
        self._may_navigate(page)
        if mode == "task" and not page.conv_id:  # a fresh page shows the mode switch some seconds after the input box
            page = self.until(lambda p: p.task_button is not None, 10) or self.read()
            self._may_navigate(page)
        if page.conv_id or page.task_button is None:
            if page.new_chat is None:
                page = self._open_sidebar(page, lambda p: p.new_chat is not None)
            if page is None or page.new_chat is None:
                raise WindowUnavailable("找不到「发起新对话」按钮")
            self.bridge.call("invoke", i=page.new_chat)
            page = self.until(lambda p: not p.conv_id and p.editor is not None and not p.turns, 15)
            if page is None:
                raise WindowUnavailable("新对话没有打开")
            page = self.until(lambda p: p.task_button is not None, 6) or page
        if page.mode != mode:
            button = page.task_button if mode == "task" else page.chat_button
            if button is None:
                if mode == "chat":
                    return page
                raise NoTaskMode("这个账号的页面上没有「任务 / Task」模式，可改用 mode=chat")
            self.bridge.call("toggle", i=button)
            page = self.until(lambda p: p.mode == mode, 8)
            if page is None:
                raise WindowUnavailable(f"没能切换到 {mode} 模式")
        return page

    def _open_sidebar(self, page: Page, test: Callable[[Page], object]) -> Page | None:
        for _ in range(5):  # a page that is still loading shows the button late, or ignores the click
            if page.sidebar_button is not None and page.covered_by is None:
                try:
                    self.bridge.call("expand", i=page.sidebar_button)
                except BridgeError:
                    page = self.read()
                    if page.sidebar_button is not None:
                        self.bridge.call("invoke", i=page.sidebar_button)
            hit = self.until(test, 3)
            if hit:
                return hit
            if time.monotonic() >= self.deadline:
                break
            page = self.read()
        return None

    def _close_sidebar(self, page: Page) -> None:
        if page.covered_by is not None:
            self.bridge.call("collapse", i=page.covered_by)

    def check_account(self, page: Page, account: str) -> None:
        if account and page.account and page.account != account:
            raise NeedsHuman(f"{self.surface} 现在登录的是另一个账号（{page.account_label}），请切回派发任务时用的账号")

    def open_conversation(self, conv_id: str, account: str = "") -> Page:
        page = self.ready()
        self.check_account(page, account)
        loaded = lambda p: p.conv_id == conv_id and p.editor is not None and (p.turns or p.foreign_turn_last)  # noqa: E731
        if page.conv_id == conv_id:
            page = self.until(loaded, 20)
            if page is None:
                raise WindowUnavailable(f"对话 {conv_id} 没有加载出来")
            return page
        self._may_navigate(page)
        if conv_id not in page.conversations:
            page = self._open_sidebar(page, lambda p: conv_id in p.conversations)
            if page is None:
                raise NeedsHuman(f"侧边栏里找不到对话 {conv_id}，请在 {self.surface} 里手动打开它")
        self.bridge.call("invoke", i=page.conversations[conv_id])
        page = self.until(loaded, 20)
        if page is None:
            raise WindowUnavailable(f"对话 {conv_id} 没有打开")
        return page

    def send(self, text: str, task_id: str, round_no: int, conv_id: str = "", account: str = "", committing: Callable[[], None] = lambda: None) -> str:
        """Fill the box, press send, and confirm our own message shows up. Returns the conversation id.

        `conv_id` is the conversation it must go to ('' for a new one). `committing` runs right before the click and may still stop it.
        """
        def check(p: Page) -> None:
            self._may_navigate(p)
            if p.conv_id != conv_id or (not conv_id and (p.turns or p.foreign_turn_last)) or (account and p.account and p.account != account):
                raise UserBusy("Gemini 窗口被切到了别的对话，稍后切回来再发")

        page = self.read()
        check(page)
        if page.generating or page.editor is None:
            raise WindowUnavailable("这个对话现在不能输入，稍后再发")
        self.bridge.call("set_value", i=page.editor, text=text)
        page = self.until(lambda p: p.send is not None and p.draft, 12) or self.read()
        try:
            check(page)
            if page.send is None or _squash(page.draft) != _squash(text):
                raise WindowUnavailable(f"任务书没能完整填进输入框（{len(text)} 字符）")
            committing()
        except GdockError:
            self.drop_draft(page, task_id, round_no)
            raise
        try:
            self.bridge.call("invoke", i=page.send)
            if self.until(lambda p: p.turn(task_id, round_no), 25) is None:
                raise SendUncertain(f"点了发送，但没看到第 {round_no} 轮消息出现")
            # The message and the conversation id must come from the same snapshot.
            page = self.until(lambda p: p.turn(task_id, round_no) and p.conv_id and conv_id in ("", p.conv_id), 45)
        except BridgeError as exc:
            raise SendUncertain(f"发送过程中窗口失去响应：{exc}") from exc
        if page is None:
            raise SendUncertain("消息已出现，但对话还没有拿到 ID")
        return page.conv_id

    def use_model(self, wanted: list[str] = MODELS) -> tuple[str, list[str]]:
        """Switch to the first model of `wanted` that this account may use, at its highest thinking level, and check that it took.

        Returns the model as the page names it, and the models that turned out to need a bigger plan.
        """
        locked: list[str] = []
        if not wanted:
            return "", locked
        page = self.until(lambda p: p.model_button is not None, 10) or self.read()
        if page.model_button is None:
            raise NoModel(f"{self.surface} 的页面上找不到模型选择，没法确认用的是 {'或'.join(wanted)}")
        if is_model(page.model, wanted[0]) and (page.model.strip() == wanted[0] or TOP_LEVEL.search(page.model)):
            return page.model, locked  # already there; the button names the thinking level when there is one
        for model in wanted:
            page = menu = self._model_menu(page)
            choice = next((o for o in menu.model_options if is_model(o[1], model)), None)
            if choice is None or not choice[3]:
                locked.append(model)
                continue
            if not choice[2]:
                self.bridge.call("invoke", i=choice[0])
                page = self.until(lambda p: p.upsell is not None or (not p.model_options and is_model(p.model, model)), 5) or self.read()
                if page.upsell is not None:  # "Unlock 4 Carbon": this plan does not have it
                    self.bridge.call("invoke", i=page.upsell)
                    page = self.until(lambda p: p.upsell is None, 5) or self.read()
                    locked.append(model)
                    continue
                menu = self._model_menu(page)
            if menu.thinking_button is not None:
                self._press(menu.thinking_button, "expand", "invoke")
                levels = self.until(lambda p: p.thinking_options, 5)
                top = levels.thinking_options[-1] if levels else None
                if top and not top[2]:
                    self.bridge.call("invoke", i=top[0])
                    self.until(lambda p: not p.thinking_options, 5)
            page = self._close_model_menu()
            if not is_model(page.model, model):
                raise NoModel(f"{self.surface} 没能切到 {model}（现在是 {page.model or '未知'}），这次没有发送")
            return page.model, locked
        self._close_model_menu()
        raise NoModel(f"{self.surface} 用不了 {'或'.join(wanted)}，这个账号先不用", locked)

    def _model_menu(self, page: Page) -> Page:
        if not page.model_options:
            self._press(page.model_button, "expand", "invoke")
            page = self.until(lambda p: p.model_options, 5)
            if page is None:
                raise NoModel(f"{self.surface} 的模型菜单没有打开")
        return page

    def _close_model_menu(self) -> Page:
        page = self.read()
        if page.model_options and page.model_button is not None:
            self._press(page.model_button, "collapse", "invoke")
            page = self.until(lambda p: not p.model_options, 3) or self.read()
        return page

    def _press(self, i: int, *ways: str) -> None:
        for n, way in enumerate(ways):
            try:
                self.bridge.call(way, i=i)
                return
            except BridgeError:
                if n == len(ways) - 1:
                    raise

    def drop_draft(self, page: Page, task_id: str, round_no: int) -> None:
        """Empty the input box if it holds this very message. Another task may need its own to recover from a crash."""
        if page.editor is not None and page.draft.startswith(marker(task_id, round_no)):
            self.bridge.call("set_value", i=page.editor, text="")

    def find_round(self, task_id: str, round_no: int, conv_id: str, account: str = "", search: bool = True) -> str | None:
        """Look for a message that may already have been sent.

        Returns its conversation id, '' if it clearly was not sent, or None if that cannot be told.
        """
        page = self.open_conversation(conv_id, account) if conv_id else self.ready()
        self.check_account(page, account)
        if page.turn(task_id, round_no):
            page = page if page.conv_id else self.until(lambda p: p.turn(task_id, round_no) and p.conv_id, 45)
            return conv_id or (page.conv_id if page else None)
        if page.draft.startswith(marker(task_id, round_no)):
            return ""  # still in the input box
        if search and not conv_id:
            page = page if page.conversations else (self._open_sidebar(page, lambda p: p.conversations) or page)
            for cid in list(page.conversations)[:LOOK_BACK]:
                if self.open_conversation(cid, account).turn(task_id, round_no):
                    return cid
        return None

    def stop(self, conv_id: str) -> None:
        page = self.read()
        if page.conv_id == conv_id and page.stop is not None:
            self.bridge.call("invoke", i=page.stop)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)
