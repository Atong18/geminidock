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
from .errors import BadRequest, GdockError, NeedsHuman, SendUncertain, UnsupportedLayout, UserBusy, WindowUnavailable
from .page import Page, read_page
from .protocol import marker
from .store import STATE_DIR, Store

HOME_URL = "https://gemini.google.com/app"
USER_IDLE_MS = 60_000
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000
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


def check_surface(name: str) -> str:
    """'app', 'web' or 'web:<browser profile folder>', e.g. 'web:Profile 2'."""
    if name == "auto":
        return "app" if app_path() else "web"
    if name in ("app", "web") or re.fullmatch(r"web:[\w .-]{1,40}", name):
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
        if not lock.acquire(lock_timeout):
            raise WindowUnavailable(f"等了 {lock_timeout:.0f} 秒仍没轮到操作 {self.surface} 窗口")
        try:
            self._unpark()  # only does something if an earlier run was killed
            ui = Ui(self.bridge, self._find_window() or self._launch(), self.surface)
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
        if not lock.acquire(120):
            raise WindowUnavailable("等了 120 秒仍没轮到打开窗口")
        try:
            return self._find_window() or self._open_window()
        finally:
            lock.release()

    def _open_window(self) -> int:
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
        end = time.monotonic() + 40
        while time.monotonic() < end:
            time.sleep(0.4)
            if self.surface == "app":
                hwnd = self._find_window()
            else:
                hwnd = next((w["hwnd"] for w in self._windows() if w["hwnd"] not in before and w["w"] > 200 and self._is_ours(w)), None)
            if hwnd:
                if self.surface != "app":
                    self.store.claim_window(self.surface, hwnd)
                time.sleep(0.6)
                self.bridge.call("yield_focus", hwnd=hwnd)
                return hwnd
        raise WindowUnavailable(f"{self.surface} 窗口 40 秒内没有打开")


class Ui:
    """One locked session on one window."""

    def __init__(self, bridge: Bridge, hwnd: int, surface: str):
        self.bridge = bridge
        self.hwnd = hwnd
        self.surface = surface

    def read(self) -> Page:
        for attempt in range(8):
            try:
                return read_page(self.bridge.call("snapshot", hwnd=self.hwnd)["items"])
            except BridgeDead:
                raise
            except BridgeError:
                if attempt == 7:
                    raise
                time.sleep(0.25)  # the tree was being rebuilt
        raise AssertionError

    def until(self, test: Callable[[Page], object], timeout: float, step: float = 0.15) -> Page | None:
        end = time.monotonic() + timeout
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
        page = self.until(lambda p: p.dialog or p.signed_out or p.unsupported or (p.editor is not None and (p.account or p.turns or p.foreign_turn_last)), 45)
        if page is None:
            page = self.read()
            if page.editor is None:
                raise WindowUnavailable(f"{self.surface} 的 Gemini 页面没有加载出来")
        if page.unsupported and page.editor is None:
            raise UnsupportedLayout(f"{self.surface} 的账号（{page.account_label or '未知'}）用的是 Gemini 实验性新界面，它的输入框不支持后台填写。请换桌面端（surface=app）或另一个账号")
        if page.signed_out:
            raise NeedsHuman(f"{self.surface} 里的 Gemini 还没登录，请登录后会自动继续")
        if page.dialog:
            raise NeedsHuman(f"Gemini 弹出了需要你确认的窗口：{page.dialog}")
        return page

    def _may_navigate(self, page: Page) -> None:
        if self.in_use():
            raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
        if page.draft and not page.draft.startswith("[GDOCK "):
            raise UserBusy("Gemini 输入框里有你没发出的内容，发出或清空后继续")

    def start_conversation(self, mode: str) -> Page:
        page = self.ready()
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
                raise NeedsHuman("这个账号的页面上没有「任务 / Task」模式，可改用 mode=chat")
            self.bridge.call("toggle", i=button)
            page = self.until(lambda p: p.mode == mode, 8)
            if page is None:
                raise WindowUnavailable(f"没能切换到 {mode} 模式")
        return page

    def _open_sidebar(self, page: Page, test: Callable[[Page], object]) -> Page | None:
        if page.sidebar_button is not None:
            try:
                self.bridge.call("expand", i=page.sidebar_button)
            except BridgeError:
                page = self.read()
                if page.sidebar_button is not None:
                    self.bridge.call("invoke", i=page.sidebar_button)
        return self.until(test, 10)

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

        `conv_id` is the conversation it must go to ('' for a new one). `committing` runs right before the click.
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
        except GdockError:
            if page.editor is not None and page.draft.startswith("[GDOCK "):
                self.bridge.call("set_value", i=page.editor, text="")
            raise
        committing()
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
