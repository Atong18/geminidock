"""Drives one Gemini window: the desktop app, or gemini.google.com in its own browser window.

Use `with driver.session() as ui:` for every interaction. A session holds the per-surface lock, so
callers never touch the window at the same time, and puts the window back where it was when it ends.
"""

from __future__ import annotations

import contextlib
import json
import math
import msvcrt
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .bridge import Bridge, BridgeDead, BridgeError
from .errors import AccountBlocked, BadRequest, GdockError, NeedsHuman, NoAnswer, NoModel, NoTaskMode, ScreenLocked, SendUncertain, UnsupportedLayout, UserBusy, WindowBusy, WindowStuck, WindowUnavailable
from .page import Page, read_page
from .protocol import FILE_TO_RELAY, as_file, whose
from .store import STATE_DIR, Store

HOME_URL = "https://gemini.google.com/app"
CONV_ID_RE = re.compile(r"[0-9a-f]{8,}")
USER_IDLE_MS = 60_000
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000
PROFILE = re.compile(r"[\w .-]{1,40}")
# Models a task may run on, best first. Pages translated by the browser name them in Chinese.
MODELS = [m.strip() for m in os.environ.get("GEMINIDOCK_MODELS", "Carbon,Neon").split(",") if m.strip()]
MODEL_NAMES = {"carbon": "碳", "neon": "霓虹", "hydrogen": "氢", "helium": "氦"}
ACCEPT_CONSENT = os.environ.get("GEMINIDOCK_ACCEPT_TASK_CONSENT") == "1"  # agree to the Task mode consent on the person's behalf
TOP_LEVEL = re.compile(r"(?:\s|\(|（)(高|High|極高|极高|Max)(?:[)）]|$)", re.I)
_HIGH = re.compile(r"^(?:(?:selected|已选中|已選中)\s*)?(?:high|max|高|极高|極高)(?!\w)", re.I)  # that level in the menu, "Selected High Extra thorough"
OFFER = re.compile(r"upgrade|unlock|升级|解锁|升級|解鎖", re.I)
_PREFIX_NOISE = re.compile(r"^(?:(?:已选中|已選中|selected)\s+)?(?:gemini\s+)?(?:\d+(?:\.\d+)?\s+)?", re.I)


def _normalize_model(name: str, strip_level: bool) -> str:
    cleaned = name.strip(' “”"「」')
    cleaned = _PREFIX_NOISE.sub("", cleaned).strip()
    if strip_level:
        cleaned = TOP_LEVEL.sub("", cleaned).strip()
    return cleaned.casefold()


def _matches_exact(name: str, model: str, strip_level: bool = False) -> bool:
    got, want = _normalize_model(name, strip_level), _normalize_model(model, False)
    return bool(want) and (got == want or MODEL_NAMES.get(want) == got or MODEL_NAMES.get(got) == want)


def model_key(name: str) -> str:
    key = _normalize_model(name, False)
    return next((en for en, zh in MODEL_NAMES.items() if zh == key), key)


def model_keys(names: list[str] | set[str]) -> set[str]:
    return {k for n in names if (k := model_key(n))}


def _conv_url(conv_id: str) -> str:
    return f"{HOME_URL}/{conv_id}" if CONV_ID_RE.fullmatch(conv_id or "") else HOME_URL


def _interrupt_reason(page: Page) -> str:
    return page.dialog[:120] or ("需要登录" if page.signed_out else "出现了升级提示" if page.upsell is not None else "需要确认任务模式")


def _has_interrupt(page: Page) -> bool:
    return bool(page.dialog or page.consent or page.signed_out or page.upsell is not None)


RENAME = frozenset(("rename", "重命名", "重新命名"))
SAVE = RENAME | {"save", "保存", "儲存", "完成", "done"}
CANCEL = frozenset(("cancel", "取消"))


def is_model(name: str, model: str) -> bool:
    name, want = name.casefold(), model.casefold()
    alias = MODEL_NAMES.get(want)
    rev = next((en for en, zh in MODEL_NAMES.items() if zh == want), None)
    return want in name or (alias is not None and alias in name) or (rev is not None and rev in name)


def _is_pattern_error(exc: BridgeError) -> bool:
    msg = str(exc).casefold()
    return "pattern" in msg or "invalidcast" in msg or "notsupported" in msg


EXTENSION = Path(__file__).resolve().parent.parent / "extension"
LONG_MESSAGE = 400  # characters; anything longer goes along as a file where the page takes one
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
    return sorted((p for p in _profiles() if PROFILE.fullmatch(p)), key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p)])


def _profiles() -> dict[str, dict]:
    path = browser_path()
    home = {"chrome": r"Google\Chrome", "msedge": r"Microsoft\Edge"}.get(path.stem.lower()) if path else None
    try:
        state = json.loads((Path(os.environ["LOCALAPPDATA"]) / home / "User Data" / "Local State").read_text("utf-8")) if home else {}
        return dict(state["profile"]["info_cache"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def profile_people() -> dict[str, tuple[str, str]]:
    """Browser profile folder -> its name and the address it is signed in with ('' if none)."""
    return {p: (str(i.get("name") or ""), str(i.get("user_name") or "").lower()) for p, i in _profiles().items()}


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
    parts each is cut to 20 characters by dropping its middle. A window that was opened on a conversation has
    the end of its id there instead: "Chrome.gemini.goo6789abcdef.UserData.Profile2". An id that cannot be read is
    never a match.
    """
    aumid, part = aumid.casefold(), "userdata." + re.sub(r"[^a-z0-9]", "", profile.casefold())
    if not profile:
        return True
    page = r"\.gemini\.goo(?:[a-z.]*com_/app(?:/[0-9a-f]+)?|[ap/]*[0-9a-f]{8,10})"
    whose = "" if profile.casefold() == "default" else re.escape("." + (part if len(part) <= 20 else part[:10] + part[-10:]))
    return re.search(page + whose + r"\Z", aumid) is not None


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
        self._reopen_blocked: dict[str, tuple[float, str]] = {}
        self._track_reopen = False
        self._mine: set[int] = set()  # windows this driver opened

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
    def session(self, lock_timeout: float = 600.0, conv_id: str = ""):
        lock = self._lock()
        if not lock.acquire(min(lock_timeout, self.deadline - time.monotonic())):
            raise WindowBusy(f"等了 {lock_timeout:.0f} 秒仍没轮到操作 {self.surface} 窗口")
        self.opened, ui = False, None
        try:
            if self.locked():
                raise ScreenLocked("电脑锁屏了，浏览器不会刷新页面；解锁后自动继续，等待时间不计入时限")
            self._unpark()  # only does something if an earlier run was killed
            ui = Ui(self.bridge, self._live_window() or self._launch(conv_id), self.surface, self.deadline)
            if self.surface != "app":
                ui.reopen = lambda cid, account="": self._maybe_reopen(ui, cid, account)
            self._park(ui.hwnd)
            yield ui
        except BridgeError as exc:
            self.close()  # a fresh bridge next time
            name = ui.control(exc.index) if ui is not None else ""
            if name:
                raise type(exc)(f"{exc}（{name[:40]}）") from exc
            raise
        finally:
            try:
                self._unpark()
            finally:
                lock.release()

    def locked(self) -> bool:
        return bool(self.bridge.call("foreground").get("locked"))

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

    def _live_window(self) -> int | None:
        """The window, if it still answers. Windows calls one hung after five seconds without an answer; a browser
        window of ours that stays so is closed, and a new one takes its place."""
        hwnd = self._find_window()
        end = time.monotonic() + 5
        while hwnd and any(w["hwnd"] == hwnd and w.get("hung") for w in self._windows()):
            if time.monotonic() >= end:
                if self.surface == "app":
                    raise WindowUnavailable("Gemini 桌面端没有响应，请重新打开它")
                self.store.kv_set(f"hwnd:{self.surface}", "")
                self.bridge.call("close", hwnd=hwnd)
                return None
            time.sleep(0.5)
        return hwnd

    def dismiss(self, only_mine: bool = True) -> None:
        """Close the browser window of a task that goes on elsewhere, so that no dead windows pile up.

        Left alone if the person is in it or wrote something there. `only_mine` spares windows that were open before.
        """
        if self.surface == "app":
            return
        lock = self._lock()
        if not lock.acquire(5):
            return
        try:
            hwnd = self._find_window()
            if hwnd is None or only_mine and hwnd not in self._mine:
                return
            ui = Ui(self.bridge, hwnd, self.surface, time.monotonic() + 5)
            theirs = False
            if not ui.in_use():
                with contextlib.suppress(BridgeError):  # a page that does not answer is what we want to get rid of
                    page = ui.read()
                    theirs = bool(page.draft) and not whose(page.draft) or page.foreign_file
                if not theirs:
                    self.store.kv_set(f"hwnd:{self.surface}", "")
                    self.bridge.call("close", hwnd=hwnd)
        except GdockError:
            self.close()
        finally:
            lock.release()

    def renew(self, stop: bool = True) -> None:
        """Leave a page that hangs behind: with a new window, or in the desktop app with a new conversation. Without
        `stop` Gemini may go on with what it does there."""
        if self.surface != "app":
            self.dismiss(only_mine=False)
            return
        with contextlib.suppress(GdockError), self.session(lock_timeout=30) as ui:
            page = ui.read()
            if stop and page.stop is not None and not page.conv_id and not page.foreign_turn_last and not ui.in_use():  # with an id it is another task's
                ui.stop(page.conv_id)
            ui.start_conversation("chat")

    def signed_in(self) -> str:
        """Whose window that is right now, by looking at it as it is; '' if there is none or it does not say."""
        hwnd = self._find_window()
        return Ui(self.bridge, hwnd, self.surface, time.monotonic() + 5)._snapshot().account if hwnd else ""

    def _lock(self) -> FileLock:
        return FileLock(STATE_DIR / "locks" / (re.sub(r"\W+", "_", self.surface) + ".lock"))

    def _is_ours(self, window: dict) -> bool:
        return owns_profile(window.get("aumid", ""), self.surface.partition(":")[2])

    def _launch(self, conv_id: str = "") -> int:
        """Open the window. One launch at a time, so two accounts never take the same new window for theirs."""
        lock = FileLock(STATE_DIR / "locks" / "launch.lock")
        if not lock.acquire(min(120, self.deadline - time.monotonic())):
            raise WindowBusy("等了 120 秒仍没轮到打开窗口")
        try:
            return self._find_window() or self._open_window(conv_id)
        finally:
            lock.release()

    def _launch_fresh(self, conv_id: str) -> int:
        lock = FileLock(STATE_DIR / "locks" / "launch.lock")
        if not lock.acquire(min(120, self.deadline - time.monotonic())):
            raise WindowBusy("等了 120 秒仍没轮到打开窗口")
        try:
            return self._open_window(conv_id)
        finally:
            lock.release()

    def _open_window(self, conv_id: str = "") -> int:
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
            args = [str(browser_path()), f"--app={_conv_url(conv_id)}"]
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
                    self._mine.add(hwnd)
                time.sleep(0.6)
                self.bridge.call("yield_focus", hwnd=hwnd)
                return hwnd
        raise WindowUnavailable(f"{self.surface} 窗口 40 秒内没有打开")

    def _maybe_reopen(self, ui: "Ui", conv_id: str, account: str = "") -> Page:
        blocked = self._reopen_blocked.get(conv_id)
        if blocked is not None:
            until, msg = blocked
            if time.monotonic() < until:
                if math.isinf(until):
                    raise NeedsHuman(msg)
                raise WindowUnavailable(msg)
            self._reopen_blocked.pop(conv_id, None)
        prev = self._track_reopen
        self._track_reopen = True
        try:
            return self._reopen_conversation(ui, conv_id, account)
        finally:
            self._track_reopen = prev

    def _reopen_conversation(self, ui: "Ui", conv_id: str, account: str = "") -> Page:
        record = self._track_reopen
        old_hwnd, old_opened = ui.hwnd, self.opened
        self._unpark()
        new_hwnd = self._launch_fresh(conv_id)
        ui.hwnd = new_hwnd
        self._park(new_hwnd)
        loaded = lambda p: p.conv_id == conv_id and (p.editor is not None or p.generating) and (p.turns or p.foreign_turn_last or p.generating)  # noqa: E731
        redirect_since: list[float] = []

        def settled(p: Page) -> bool:
            if loaded(p) or _has_interrupt(p):
                return True
            if p.editor is not None and p.conv_id != conv_id:
                if not redirect_since:
                    redirect_since.append(time.monotonic())
                elif time.monotonic() - redirect_since[0] >= 5.0:
                    return True
            else:
                redirect_since.clear()
            return False

        page = ui.until(settled, 25)
        if page is not None and _has_interrupt(page):
            page = ui.ready()
            if page.conv_id == conv_id and not loaded(page):
                page = ui.until(loaded, 15)
        if page is not None and loaded(page):
            ui.check_account(page, account)
            self._reopen_blocked.pop(conv_id, None)
            if old_opened and old_hwnd != new_hwnd:
                with contextlib.suppress(BridgeError):
                    self.bridge.call("close", hwnd=old_hwnd)
            return page
        cur = ui.read()
        if self.opened and new_hwnd != old_hwnd:
            if ui.in_use() or cur.draft:
                raise UserBusy("新打开的 Gemini 窗口正在使用或有未发出草稿，等你处理后继续")
            self.store.kv_set(f"hwnd:{self.surface}", "")
            closed = bool(self.bridge.call("close", hwnd=new_hwnd).get("closed"))
            if not closed:
                self.store.claim_window(self.surface, new_hwnd)
                msg = f"直接打开对话 {conv_id} 的新窗口未能关闭（当前页面 {cur.url or '无'}）"
                if record:
                    self._reopen_blocked[conv_id] = (time.monotonic() + 120.0, msg)
                raise WindowUnavailable(msg)
            self.store.claim_window(self.surface, old_hwnd)
        self._unpark()
        ui.hwnd, self.opened = old_hwnd, old_opened
        self._park(old_hwnd)
        if cur.editor is not None and cur.conv_id != conv_id:
            msg = f"侧边栏和直链都打不开对话 {conv_id}（直链跳到了 {cur.url or '无'}），请确认对话是否还存在并在 {self.surface} 里手动打开它"
            if record:
                self._reopen_blocked[conv_id] = (float("inf"), msg)
            raise NeedsHuman(msg)
        msg = f"直接打开对话 {conv_id} 的网页没有加载出来（当前页面 {cur.url or '无'}）"
        if record:
            self._reopen_blocked[conv_id] = (time.monotonic() + 120.0, msg)
        raise WindowUnavailable(msg)

    def close_window(self, ui: "Ui") -> bool:
        """Close the browser window this session opened, unless the person started using it. Returns whether it is gone."""
        if not self.opened or self._find_window() != ui.hwnd or ui.in_use():
            return False
        page = ui.read()
        if page.draft or page.foreign_file:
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
        self.items: list[dict] = []  # the last look at the page
        self.high = False  # does the model chosen by `use_model` think at the high level
        self.reopen: Callable[[str, str], Page] | None = None
        self._allow_reopen = True

    def control(self, i: int | None) -> str:
        """The name of a button, for error messages. '' for what may be private: links are conversations, and some
        buttons carry the title of one or the address of the account."""
        o = next((o for o in self.items if o["i"] == i), {}) if i is not None else {}
        name = o.get("name", "").strip()
        private = o.get("type") not in ("button", "menuitem", "tabitem") or "@" in name or re.match(r"(?:More options|Remove|View file|更多选项|移除)", name, re.I)
        return "" if private else name

    def read(self) -> Page:
        """The page as it is now.

        On the new layout the result of an action only shows up once something else happens, however long one
        waits. Bringing a button into view that is there already changes nothing and is enough for that.
        """
        page = self._snapshot()
        if page.anchor is not None and time.monotonic() < self.deadline:
            try:
                self.bridge.call("reveal", i=page.anchor)
            except BridgeDead:
                raise
            except BridgeError:
                return page
            time.sleep(0.1)
            page = self._snapshot()
        return page

    def _snapshot(self) -> Page:
        began = time.monotonic()
        for attempt in range(8):
            try:
                self.items = self.bridge.call("snapshot", timeout=min(30.0, max(3.0, self.deadline - time.monotonic())), hwnd=self.hwnd)["items"]
                return read_page(self.items)
            except BridgeDead:
                raise
            except BridgeError:
                if attempt == 7 or time.monotonic() >= min(self.deadline, began + 25):  # one try can take 20 seconds
                    raise
                time.sleep(min(0.5, 0.2 * (attempt + 1), max(0.0, self.deadline - time.monotonic())))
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
        loaded = lambda p: p.dialog or p.signed_out or p.unsupported or (p.generating and p.conv_id) or (p.editor is not None and (p.account or p.turns or p.foreign_turn_last))  # noqa: E731
        page = self.read()
        left_open = page.rename_cancel if page.rename_cancel is not None else page.stop_no
        if left_open is not None:  # by a run that was killed or an older version, and it hides everything else
            if page.stop_no is not None and self.in_use():
                raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
            self.bridge.call("invoke", i=left_open)
            self.until(lambda p: p.rename_cancel is None and p.stop_no is None, 5)
        page = self.until(lambda p: loaded(p) or (p.editor is None and (p.covered_by is not None or p.upsell is not None)), 45)
        if page is not None and page.unsupported:  # the extension adds its field a moment after the page
            page = self.until(lambda p: not p.unsupported, 5) or page
        for _ in range(3):  # offers and introductions are turned down, one after the other
            if page and page.upsell is not None and not self.in_use():
                self.bridge.call("invoke", i=page.upsell)
                page = self.until(lambda p: p.upsell is None and (loaded(p) or p.covered_by is not None or p.decline is not None), 15)
            elif page and page.decline is not None and not self.in_use():
                old_dialog = page.dialog
                self.bridge.call("invoke", i=page.decline)
                page = self.until(lambda p: (p.decline is None or p.dialog != old_dialog) and (loaded(p) or p.covered_by is not None or p.upsell is not None), 15)
            elif page and not loaded(page):
                self._close_sidebar(page)
                page = self.until(loaded, 15)
            else:
                break
        if page is None:
            page = self.read()
            if page.editor is None and not (page.generating and page.conv_id):
                detail = f"url={page.url or '无'} editor={page.editor is not None} account={bool(page.account)} turns={len(page.turns)} gen={page.generating} covered={page.covered_by is not None}"
                raise WindowStuck(f"{self.surface} 的 Gemini 页面没有加载出来（{detail}）")
        if page.unsupported and self.surface == "app":
            # Seen on 1 January 2027: another page of the app, with a search box. The app has no extensions, so this is never about one.
            if self.in_use():
                raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
            if page.new_chat is not None:
                self.bridge.call("invoke", i=page.new_chat)
            page = self.until(lambda p: loaded(p) and not p.unsupported, 15)
            if page is None:
                raise WindowStuck("Gemini 桌面端停在认不出的页面上，稍后再试")
            return self.ready()
        if page.unsupported:
            raise UnsupportedLayout(f"{self.surface} 的账号（{page.account_label or '未知'}）用的是 Gemini 新界面，要先在这个浏览器用户里装一次 GeminiDock Helper 扩展（chrome://extensions 打开开发者模式，加载 {EXTENSION}）。没装之前请用别的账号")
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
        if page.plan == "Free" and not page.upgrade:  # a slow page: right after unlocking, a paid account was once taken for a free one
            page = self.until(lambda p: p.plan not in ("", "Free") or p.upgrade, 8) or self.read()
        if page.dialog:
            self.ready()
        self._close_sidebar(page)
        return {**seen, "account": page.account, "label": page.account_label, "plan": "" if page.plan == "Free" and not page.upgrade else page.plan}

    def flash(self) -> None:
        if self.alert:
            with contextlib.suppress(BridgeError):
                self.bridge.call("flash", hwnd=self.hwnd)

    def _may_navigate(self, page: Page) -> None:
        if page.generating and page.foreign_turn_last:
            raise UserBusy("Gemini 窗口里你自己的对话还在生成，等它结束再开新对话")
        if self.in_use():
            raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
        if page.draft and not whose(page.draft):
            raise UserBusy("Gemini 输入框里有你没发出的内容，发出或清空后继续")
        if page.foreign_file:
            raise UserBusy("Gemini 输入框里有你放的附件，发出或移除后继续")

    def start_conversation(self, mode: str) -> Page:
        page = self.ready()
        self._may_navigate(page)
        if mode == "task" and not page.conv_id:  # a fresh page shows the mode switch some seconds after the input box
            page = self.until(lambda p: p.task_button is not None or _has_interrupt(p), 10) or self.read()
            if _has_interrupt(page):
                page = self.ready()
            self._may_navigate(page)
        if page.conv_id or page.turns or page.foreign_turn_last or (mode == "task" and page.task_button is None):
            if page.new_chat is None:
                page = self._open_sidebar(page, lambda p: p.new_chat is not None)
            if page is None or page.new_chat is None:
                raise WindowUnavailable("找不到「发起新对话」按钮")
            self.bridge.call("invoke", i=page.new_chat)
            blank = lambda p: not p.conv_id and p.editor is not None and not p.turns and not p.foreign_turn_last  # noqa: E731
            page = self.until(lambda p: blank(p) or _has_interrupt(p), 15)
            if page is not None and _has_interrupt(page):
                page = self.ready()
                if not blank(page):
                    page = self.until(blank, 10)
            if page is None:
                page = self.read()
                if page.side_page is not None and not self.in_use():
                    # Seen on 1 January 2027: pressing "New chat" did nothing for most of an hour. Another page first, as a person would try.
                    self.bridge.call("invoke", i=page.side_page)
                    self.until(lambda p: not p.conv_id and not p.turns, 5)
                    page = self.read()
                    if page.new_chat is not None:
                        self.bridge.call("invoke", i=page.new_chat)
                        page = self.until(blank, 15) or self.read()
                if not blank(page):
                    raise WindowStuck(f"新对话没有打开（窗口停在 {page.url.rpartition('gemini.google.com')[2][:60] or '空白页'}{'，弹窗：' + page.dialog[:60] if page.dialog else ''}{'，正在生成' if page.generating else ''}）")
            if page.covered_by is not None:
                self._close_sidebar(page)
            page = self.until(lambda p: p.task_button is not None or _has_interrupt(p), 6) or self.read()
            if _has_interrupt(page):
                page = self.ready()
        if page.mode != mode:
            button = page.task_button if mode == "task" else page.chat_button
            if button is None:
                if mode == "chat":
                    return page
                raise NoTaskMode("这个账号的页面上没有「任务 / Task」模式，可改用 mode=chat")
            self._press(button, "toggle", "select")
            page = self.until(lambda p: p.mode == mode or _has_interrupt(p), 8)
            if page is not None and _has_interrupt(page):
                page = self.ready()
            if page is None or page.mode != mode:
                raise WindowUnavailable(f"没能切换到 {mode} 模式")
        return page

    def attach_folder(self, folder: Path) -> None:
        """Give a new task exactly this one of the folders the person connected. The app keeps what was chosen last, so
        another one may have to go first. Whether it worked is checked again after sending, by what the app notes
        about the conversation."""
        def is_it(name: str) -> bool:  # "Project C:\\Work\\Project"; another folder may have the same name, or lie inside
            path = re.search(r"(?:[A-Za-z]:\\|\\\\).*$", name)
            return path is not None and os.path.normcase(os.path.realpath(path.group(0))) == os.path.normcase(str(folder))
        page = self.until(lambda p: p.folder_button is not None or _has_interrupt(p), 10) or self.read()
        if _has_interrupt(page):
            page = self.ready()
        if page.folder_button is None:
            raise NoTaskMode("桌面端的任务模式里找不到文件夹按钮，这个账号可能还没有开放本地文件夹")
        self._may_navigate(page)
        for _ in range(3):
            if not page.folder_items:
                self._press(page.folder_button, "expand", "invoke")
                page = self.until(lambda p: p.folder_items, 6) or self.read()
            target = next((i for i, n, _ in page.folder_items if is_it(n)), None)
            chosen = [n for _, n, on in page.folder_items if on]
            if target is not None and not chosen:
                self._press(target, "invoke", "select")  # closes the list as well
                page = self.until(lambda p: p.folder_chosen and not p.folder_items or _has_interrupt(p), 6) or self.read()
                if _has_interrupt(page):
                    self.flash()
                    raise NeedsHuman(f"Gemini 要你确认能不能使用文件夹 {folder}，请在闪烁的 Gemini 窗口里点允许，任务会自动继续")
                if page.folder_chosen:
                    return
                continue
            seen = "、".join(n for _, n, _ in page.folder_items) or "空的"
            if page.folder_button is not None and page.folder_items:
                self._press(page.folder_button, "collapse", "invoke")
                page = self.until(lambda p: not p.folder_items, 5) or self.read()
            if target is None:
                raise WindowUnavailable(f"桌面端的文件夹列表里没有 {folder}（列表里是：{seen}）")
            if len(chosen) == 1 and is_it(chosen[0]):
                return
            if page.folder_clear is not None:
                self.bridge.call("invoke", i=page.folder_clear)
                page = self.until(lambda p: not p.folder_chosen, 5) or self.read()
        raise WindowUnavailable(f"没能在桌面端选中文件夹 {folder}")

    def _open_sidebar(self, page: Page, test: Callable[[Page], object]) -> Page | None:
        invoked, no_expand = 0, False
        for attempt in range(5):
            if page.sidebar_button is not None and page.covered_by is None and not page.sidebar_open and not page.conversations:
                if not no_expand:
                    try:
                        self.bridge.call("expand", i=page.sidebar_button)
                    except BridgeError as exc:
                        if isinstance(exc, BridgeDead):
                            raise
                        if _is_pattern_error(exc):
                            no_expand = True
                if no_expand and invoked == 0:
                    page = self.read()
                    if page.sidebar_button is not None and page.covered_by is None and not page.sidebar_open and not page.conversations:
                        self.bridge.call("invoke", i=page.sidebar_button)
                        invoked += 1
            hit = self.until(test, 3)
            if hit:
                return hit
            if time.monotonic() >= self.deadline:
                break
            page = self.read()
        return None

    def _scroll_sidebar(self, page: Page, conv_id: str) -> Page:
        if page.sidebar_scroller is None or page.conv_id == conv_id or conv_id in page.conversations:
            return page
        end = min(time.monotonic() + 12.0, self.deadline)
        if page.sidebar_scroll_pct > 1.0:
            try:
                self.bridge.call("scroll", i=page.sidebar_scroller, direction="top")
                hit = self.until(lambda p: p.conv_id == conv_id or conv_id in p.conversations, 0.8)
                if hit is not None:
                    return hit
                page = self.read()
            except BridgeDead:
                raise
            except BridgeError:
                pass
        prev_pct: float | None = 0.0 if 0.0 <= page.sidebar_scroll_pct <= 1.0 else (page.sidebar_scroll_pct if page.sidebar_scroll_pct > 0 else None)
        seen_convs = set(page.conversations)
        for _ in range(10):
            if page.sidebar_scroller is None or time.monotonic() >= end:
                break
            try:
                res = self.bridge.call("scroll", i=page.sidebar_scroller, direction="down")
            except BridgeDead:
                raise
            except BridgeError:
                break
            hit = self.until(lambda p: p.conv_id == conv_id or conv_id in p.conversations, 0.8)
            if hit is not None:
                return hit
            page = self.read()
            new_convs = set(page.conversations) - seen_convs
            seen_convs.update(page.conversations)
            if not res.get("scrollable", True) and not new_convs:
                break
            raw_pct = page.sidebar_scroll_pct if page.sidebar_scroll_pct >= 0 else res.get("percent")
            if isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool) and math.isfinite(raw_pct) and raw_pct >= 0:
                if not new_convs and (raw_pct >= 99.9 or (prev_pct is not None and raw_pct <= prev_pct + 0.1)):
                    break
                prev_pct = float(raw_pct)
        return page

    def _close_sidebar(self, page: Page) -> None:
        if page.covered_by is not None:
            self.bridge.call("collapse", i=page.covered_by)

    def check_account(self, page: Page, account: str) -> None:
        if account and page.account and page.account != account:
            raise NeedsHuman(f"{self.surface} 现在登录的是另一个账号（{page.account_label}），请切回派发任务时用的账号")

    def open_conversation(self, conv_id: str, account: str = "") -> Page:
        page = self.ready()
        self.check_account(page, account)
        loaded = lambda p: p.conv_id == conv_id and (p.editor is not None or p.generating) and (p.turns or p.foreign_turn_last or p.generating)  # noqa: E731
        if page.conv_id == conv_id:
            page = self.until(loaded, 20)
            if page is None:
                raise WindowUnavailable(f"对话 {conv_id} 没有加载出来")
            return page
        self._may_navigate(page)
        if conv_id not in page.conversations:
            if not page.conversations and not page.sidebar_open:
                page = self._open_sidebar(page, lambda p: p.conv_id == conv_id or conv_id in p.conversations) or self.read()
            elif not page.conversations and page.sidebar_open:
                page = self.until(lambda p: p.conv_id == conv_id or conv_id in p.conversations or p.conversations, 3) or self.read()
            if page.conv_id != conv_id and conv_id not in page.conversations:
                page = self._scroll_sidebar(page, conv_id)
            if page.conv_id != conv_id and conv_id not in page.conversations and self._allow_reopen and self.reopen is not None and CONV_ID_RE.fullmatch(conv_id):
                self._may_navigate(page)
                return self.reopen(conv_id, account)
            if page.conv_id != conv_id and conv_id not in page.conversations:
                raise NeedsHuman(f"侧边栏里找不到对话 {conv_id}（当前页面 {page.url or '无'}，当前可见 {len(page.conversations)} 条），请在 {self.surface} 里手动打开它")
        if page.conv_id != conv_id:
            self.bridge.call("invoke", i=page.conversations[conv_id])
        page = self.until(loaded, 20)
        if page is None:
            raise WindowUnavailable(f"对话 {conv_id} 没有打开")
        if page.covered_by is not None:
            self._close_sidebar(page)
        return page

    def rename(self, page: Page, title: str) -> bool:
        """Give the open conversation a name, through its menu. Whether that works or not, the task goes on: nothing is
        raised except when the bridge died, and whatever was opened for it is closed again."""
        def look(test: Callable[[list[dict]], dict | None], seconds: float = 4.0) -> dict | None:
            end = min(time.monotonic() + seconds, self.deadline)
            while True:
                self.read()  # lets the new layout show what the last action did
                hit = test(self.bridge.call("snapshot", hwnd=self.hwnd)["items"])
                if hit is not None or time.monotonic() >= end:
                    return hit
                time.sleep(0.15)

        def called(names: frozenset[str], kind: str) -> Callable[[list[dict]], dict | None]:  # exactly: "Delete" is right next to it
            return lambda items: next((o for o in items if o["type"] == kind and o.get("name", "").strip().casefold() in names and not o.get("disabled")), None)

        def box(items: list[dict]) -> dict | None:
            """The only text field left while the dialog is open, besides the address bar and our own."""
            edits = [o for o in items if o["type"] == "edit" and "OmniboxViewViews" not in o.get("cls", "") and o.get("aid") != "geminidock-relay"]
            return edits[0] if len(edits) == 1 and "ql-editor" not in edits[0].get("cls", "") and any(called(CANCEL, "button")([o]) for o in items) else None
        if page.conversation_menu is None or self.in_use():
            return False
        try:
            self._press(page.conversation_menu, "expand", "invoke")
            entry = look(called(RENAME, "menuitem"))
            if entry is None:
                now = self.read()
                if now.conversation_menu is not None:
                    self._press(now.conversation_menu, "collapse", "invoke")
                return False
            self.bridge.call("invoke", i=entry["i"])
            field = look(box)
            if field is not None and field.get("value", "") != title:
                self.bridge.call("set_value", i=field["i"], text=title)
                save = look(called(SAVE, "button"))
                if save is not None:
                    self.bridge.call("invoke", i=save["i"])
                    if look(lambda items: None if box(items) else {}) is not None:
                        return True
            cancel = look(called(CANCEL, "button"), 1.0)
            if cancel is not None:
                self.bridge.call("invoke", i=cancel["i"])
            return field is not None and field.get("value", "") == title
        except BridgeDead:
            raise
        except BridgeError:
            return False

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
        name = ""
        if page.takes_files and len(text) > LONG_MESSAGE:
            text, name, body = as_file(text, task_id, round_no)
        self._attach(page, name, body if name else "")
        page = self.read()
        check(page)
        if page.editor is None:
            raise WindowUnavailable("输入框暂时看不到，稍后再发")
        self._fill(page, text)
        page = self.until(
            lambda p: (p.send is not None and _same_text(p, text) and list(p.attached) == ([name] if name else []))
            or p.conv_id != conv_id
            or (not conv_id and (p.turns or p.foreign_turn_last))
            or (account and p.account and p.account != account)
            or _has_interrupt(p),
            12,
        ) or self.read()
        interrupted = False
        interrupt_reason = ""
        try:
            check(page)
            if _has_interrupt(page):
                interrupted = True
                interrupt_reason = _interrupt_reason(page)
                raise WindowUnavailable(f"发送前页面弹出了提示（{interrupt_reason}），稍后重试")
            if name and name not in page.attached:
                raise WindowUnavailable("任务书附件从输入框里不见了，稍后重试")
            if page.send is None or not _same_text(page, text):
                raise WindowUnavailable(f"任务书没能完整填进输入框（预期 {len(text)} 字符，实际 {len(page.draft)} 字符，发送按钮：{'有' if page.send is not None else '无'}）")
            committing()
        except GdockError:
            if interrupted:
                try:
                    cleared = self.ready()
                except BridgeDead:
                    raise
                except GdockError:
                    self._safe_drop_draft(None, task_id, round_no)
                    raise
                self._safe_drop_draft(cleared, task_id, round_no)
                if _has_interrupt(cleared):
                    if self.in_use():
                        raise UserBusy("你正在使用 Gemini 窗口，暂未关闭提示，等你切走后继续")
                    raise WindowUnavailable(f"发送前页面弹出了提示（{_interrupt_reason(cleared)}），未关闭提示，稍后重试")
                raise WindowUnavailable(f"发送前页面弹出了提示（{interrupt_reason}），已清理提示，稍后重试")
            self._safe_drop_draft(page, task_id, round_no)
            raise
        try:
            self.bridge.call("invoke", i=page.send)
            page = self.until(
                lambda p: p.turn(task_id, round_no) or _has_interrupt(p),
                25,
            )
            if page is None or not page.turn(task_id, round_no):
                if page is not None:
                    raise SendUncertain(f"点了发送，但页面弹出了提示（{_interrupt_reason(page)}），还没看到第 {round_no} 轮消息出现")
                raise SendUncertain(f"点了发送，但没看到第 {round_no} 轮消息出现")
            page = self.until(
                lambda p: (p.turn(task_id, round_no) and p.conv_id and conv_id in ("", p.conv_id)) or _has_interrupt(p),
                45,
            )
        except BridgeError as exc:
            raise SendUncertain(f"发送过程中窗口失去响应：{exc}") from exc
        if page is None or not (page.turn(task_id, round_no) and page.conv_id and conv_id in ("", page.conv_id)):
            if page is not None and _has_interrupt(page):
                raise SendUncertain(f"消息已出现，但页面弹出了提示（{_interrupt_reason(page)}），对话还没有拿到 ID")
            raise SendUncertain("消息已出现，但对话还没有拿到 ID")
        return page.conv_id

    def use_model(self, wanted: list[str] = MODELS) -> tuple[str, list[str]]:
        """Switch to the first model of `wanted` that this account may use, at its highest thinking level, and check that it took.

        Returns the model as the page names it, and the models that turned out to need a bigger plan.
        """
        locked: list[str] = []
        self.high = False
        if not wanted:
            return "", locked
        page = self.until(lambda p: p.model_button is not None, 10) or self.read()
        if page.model_button is None:
            raise NoModel(f"{self.surface} 的页面上找不到模型选择，没法确认用的是 {'或'.join(wanted)}")
        if _matches_exact(page.model, wanted[0], strip_level=True) and TOP_LEVEL.search(page.model):
            self.high = True
            return page.model, locked
        for model in wanted:
            page = menu = self._model_menu(page)
            choice = (
                next((o for o in menu.model_options if _matches_exact(o[1], model, strip_level=False)), None)
                or next((o for o in menu.model_options if _matches_exact(o[1], model, strip_level=True)), None)
                or next((o for o in menu.model_options if is_model(o[1], model)), None)
            )
            if choice is None or not choice[3]:
                locked.append(model)
                continue
            if not choice[2]:
                self._press(choice[0], "invoke", "select")
                page = self.until(lambda p: p.upsell is not None or p.dialog or ((not p.model_options or p.anchor is not None) and is_model(p.model, model)), 5) or self.read()
                refuse = page.upsell if page.upsell is not None else page.decline if OFFER.search(page.dialog) else None
                if refuse is not None:  # "Unlock 4 Carbon": this plan does not have it
                    self.bridge.call("invoke", i=refuse)
                    page = self.until(lambda p: p.upsell is None and not p.dialog and p.model_button is not None, 5) or self.read()
                    locked.append(model)
                    continue
                if page.dialog:
                    page = self.ready()
                menu = self._model_menu(page)
            if menu.thinking_button is not None:
                self._press(menu.thinking_button, "expand", "invoke")
                levels = self.until(lambda p: p.thinking_options, 5)
                usable_levels = [o for o in levels.thinking_options if o[3]] if levels else []
                top = usable_levels[-1] if usable_levels else None
                if top and not top[2]:
                    self._press(top[0], "invoke", "select")
                    self.until(lambda p: not p.thinking_options or any(o[1].endswith(top[1]) and o[2] for o in p.thinking_options), 5)
                self.high = bool(top and _HIGH.match(top[1]))
            page = self._close_model_menu()
            self.high = self.high or bool(TOP_LEVEL.search(page.model))
            if not is_model(page.model, model):
                raise NoModel(f"{self.surface} 没能切到 {model}（现在是 {page.model or '未知'}），这次没有发送")
            return page.model, locked
        self._close_model_menu()
        raise NoModel(f"{self.surface} 用不了 {'或'.join(wanted)}，这个账号先不用", locked)

    def _model_menu(self, page: Page) -> Page:
        if not page.model_options:
            if page.model_button is None:  # behind something that is just closing
                page = self.until(lambda p: p.model_button is not None, 5) or self.read()
            if page.model_button is None:
                raise WindowUnavailable(f"{self.surface} 的模型选择被别的东西挡住了")
            self._press(page.model_button, "expand", "invoke")
            page = self.until(lambda p: p.model_options, 5)
            if page is None:
                raise NoModel(f"{self.surface} 的模型菜单没有打开")
        return page

    def _close_model_menu(self) -> Page:
        page = self.read()
        if (page.model_options or page.thinking_options) and page.model_button is not None:
            self._press(page.model_button, "collapse", "invoke")
            page = self.until(lambda p: not p.model_options and not p.thinking_options, 3) or self.read()
        return page

    def _press(self, i: int, *ways: str) -> None:
        for n, way in enumerate(ways):
            try:
                self.bridge.call(way, i=i)
                return
            except BridgeError as exc:
                if n == len(ways) - 1 or isinstance(exc, BridgeDead) or not _is_pattern_error(exc):
                    raise

    def _safe_drop_draft(self, page: Page | None, task_id: str, round_no: int) -> None:
        try:
            self.drop_draft(self.read() if page is None else page, task_id, round_no)
        except BridgeDead:
            raise
        except BridgeError:
            pass

    def drop_draft(self, page: Page, task_id: str, round_no: int) -> None:
        """Empty the input box if it holds this very message. Another task may need its own to recover from a crash."""
        if page.editor is not None and whose(page.draft) == (task_id, round_no):
            self._fill(page, "")
            self._attach(self.read(), "", "")

    def _attach(self, page: Page, name: str, body: str) -> None:
        """Put the file into the input box and wait until it is uploaded; '' for none. Files of ours that an earlier,
        interrupted try left there are taken out, or they would go along with this message."""
        for _ in range(5):
            left = next((i for n, i in page.attached.items() if n != name), None)
            if left is None:
                break
            self.bridge.call("invoke", i=left)
            time.sleep(0.3)
            page = self.read()
        if not name:
            return
        if name not in page.attached:
            if page.relay is None:
                raise WindowUnavailable("GeminiDock Helper 扩展没有响应，稍后重试")
            self.bridge.call("set_value", i=page.relay, text=FILE_TO_RELAY + json.dumps({"name": name, "text": body}, ensure_ascii=False))
        if self.until(lambda p: name in p.attached or _has_interrupt(p), 15) is None:
            raise WindowUnavailable("Gemini 页面没有接受任务书附件")
        if self.until(lambda p: name in p.attached and not p.uploading, 90) is None:
            raise WindowUnavailable("任务书附件一直没有上传完")

    def _fill(self, page: Page, text: str) -> None:
        if page.relay is None:
            self.bridge.call("set_value", i=page.editor, text=text)
        else:  # it is always empty, so putting nothing into it would not be noticed; the extension takes blanks for "clear"
            self.bridge.call("set_value", i=page.relay, text=text or " ")

    def find_round(self, task_id: str, round_no: int, conv_id: str, account: str = "", search: bool = True) -> str | None:
        """Look for a message that may already have been sent.

        Returns its conversation id, '' if it clearly was not sent, or None if that cannot be told.
        """
        page = self.open_conversation(conv_id, account) if conv_id else self.ready()
        self.check_account(page, account)
        if page.turn(task_id, round_no):
            page = page if page.conv_id else self.until(lambda p: p.turn(task_id, round_no) and p.conv_id, 45)
            if page is None and not conv_id:  # it is on the page, but Gemini never opened a conversation for it
                raise NoAnswer("消息已经点了发送，但 Gemini 一直没有回应")
            return conv_id or page.conv_id
        if whose(page.draft) == (task_id, round_no):
            return ""  # still in the input box
        if search and not conv_id:
            page = page if page.conversations else (self._open_sidebar(page, lambda p: p.conversations) or page)
            selected = [cid for cid in page.conversations if cid in page.selected_conversations]
            rest = [cid for cid in page.conversations if cid not in page.selected_conversations][:LOOK_BACK]
            prev_reopen = self._allow_reopen
            self._allow_reopen = False
            try:
                for cid in selected + rest:
                    try:
                        if self.open_conversation(cid, account).turn(task_id, round_no):
                            return cid
                    except BridgeDead:
                        raise
                    except WindowUnavailable:
                        continue
            finally:
                self._allow_reopen = prev_reopen
        return None

    def stop(self, conv_id: str) -> None:
        page = self.read()
        if page.conv_id != conv_id or page.stop is None:
            return
        self.bridge.call("invoke", i=page.stop)
        page = self.until(lambda p: p.stop_yes is not None or not p.generating, 5)
        if page is None or page.stop_yes is None:  # the button may be gone a moment before the question is there
            page = self.until(lambda p: p.stop_yes is not None, 1.5)
        if page is not None and page.stop_yes is not None:  # the desktop app asks whether that is meant
            self.bridge.call("invoke", i=page.stop_yes)
            self.until(lambda p: p.stop_yes is None and not p.generating, 10)


def _same_text(page: Page, text: str) -> bool:
    if _squash(page.draft) != _squash(text):
        return False
    # The new layout can take a text and join all of its lines, which would ruin the code in it.
    count = lambda s: sum(1 for line in s.splitlines() if line.strip())  # noqa: E731
    return page.relay is None or count(page.draft) == count(text)


def _squash(text: str) -> str:
    return re.sub(r"[\s\u200b\ufeff]+", "", text)
