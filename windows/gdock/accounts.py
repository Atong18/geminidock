"""The Gemini accounts on this computer: what plan each is on, and which ones may take a task.

`scan` opens every browser profile once and remembers what it saw. From then on a task that names no
account goes to the best plan with a free slot (the choice itself is made in Store.claim_slot).
"""

from __future__ import annotations

import contextlib
import json
import os
import time

from . import gemini
from .errors import AccountBlocked, GdockError, NoModel, NoTaskMode, UnsupportedLayout, WindowBusy
from .store import NEEDS_HUMAN, RUNNING, Store

RETRY_AFTER = 3600.0  # an account that stopped working gets another try after this long
SCAN_LIFETIME = 900.0  # a scan cut into several calls counts as one for this long
ALLOW_FREE = os.environ.get("GEMINIDOCK_ALLOW_FREE") == "1"  # free accounts, or ones whose plan was never seen
SCAN_ONE = 25.0  # seconds for one account when the whole scan has a time limit


def rank(plan: str) -> int:
    plan = plan.casefold()
    return next((n for n, word in ((4, "ultra"), (3, "pro"), (2, "plus")) if word in plan), int(plan not in ("", "free")))


def surfaces() -> list[str]:
    """The desktop app and every browser profile, signed in or not."""
    return (["app"] if gemini.app_path() else []) + [f"web:{p}" for p in gemini.browser_profiles()]


class View:
    """What is known about the accounts at one moment. Everything that belongs to one decision uses one view."""

    def __init__(self, kv: dict[str, str], names: list[str]):
        self.names = names
        self.managed = bool(kv.get("account-scanned"))  # was a scan ever completed
        self.off = {k.partition(":")[2] for k, v in kv.items() if k.startswith("account-off:") and v}  # also those not listed right now
        self.rows = {s: json.loads(kv[f"account:{s}"]) for s in names if f"account:{s}" in kv}
        self.now = time.time()

    def account(self, surface: str) -> str:
        """Who was seen there. Nothing before a scan: what `check` once noted may be long out of date."""
        return self.rows.get(surface, {}).get("account", "") if self.managed else ""

    def barred(self, surface: str) -> bool:
        """Switched off, or plain "web", which may be any profile, while one of them is switched off."""
        return surface in self.off or (surface == "web" and bool(self.off))

    def why_not(self, surface: str, mode: str) -> str:
        """Why this account gets no task, or ''.

        `enrolled` is the Google account the scan saw there. Whoever signs in later has to be scanned first.
        """
        r = self.rows.get(surface, {})
        if surface in self.off:
            return "已停用"
        if not r.get("scanned"):  # only `check` has looked at it, or nobody
            return "还没识别，请重新扫描"
        if gemini.MODELS and set(gemini.MODELS) <= set(r.get("locked", [])):
            return f"用不了 {'或'.join(gemini.MODELS)}（套餐不够），换套餐后请重新扫描"
        if not r.get("ready") and not (r.get("enrolled") and self.now - r["checked"] > RETRY_AFTER):
            return r.get("problem") or "不可用"
        if not ALLOW_FREE and rank(r.get("plan", "")) == 0:
            return "免费账号，不使用" if r.get("plan") else "没读到套餐，不使用"
        if not r.get("enrolled") or r.get("account") != r["enrolled"]:
            return "登录的账号和扫描时不同，请重新扫描" if r.get("enrolled") else "没看到登录的是哪个账号，请重新扫描"
        return "没有任务模式，只能接 mode=chat" if mode == "task" and r.get("task_mode") is False else ""

    def choices(self, mode: str, without: str = "") -> dict[str, tuple[int, str]]:
        """Accounts that may take a task: surface -> (rank, account). The same Google account counts once."""
        out: dict[str, tuple[int, str]] = {}
        for s in self.names if self.managed else ():
            if s != without and not self.why_not(s, mode) and self.account(s) not in [a for _, a in out.values()]:
                out[s] = (rank(self.rows[s].get("plan", "")), self.account(s))
        return out

    def unscanned(self) -> list[str]:
        """Profiles that were added, or where someone else signed in, since the last scan."""
        def new(r: dict) -> bool:
            return not r.get("scanned") or bool(r.get("enrolled")) and r.get("account") != r["enrolled"]
        return [s for s in self.names if s not in self.off and new(self.rows.get(s, {}))] if self.managed else []

    def listing(self, busy: list[str]) -> list[dict]:
        """Every account, the best plan on top. `busy` holds the surface of every running task."""
        owner = {a: s for s, (_, a) in self.choices("chat").items()}
        out = []
        for s in self.names:
            r = self.rows.get(s, {})
            state = self.why_not(s, "chat")
            if not state and owner.get(r["account"], s) != s:
                state = f"和 {owner[r['account']]} 是同一个账号，不重复使用"
            elif not state:
                state = f"可用，但{self.why_not(s, 'task')}" if self.why_not(s, "task") else "可用"
            out.append({"surface": s, "plan": r.get("plan", ""), "account": r.get("label", ""), "model": r.get("model", ""), "state": state, "running": busy.count(s)})
        return sorted(out, key=lambda i: (not i["state"].startswith("可用"), -rank(i["plan"]), self.names.index(i["surface"])))


def view(store: Store) -> View:
    return View(store.kv_all("account"), surfaces())


def listing(store: Store) -> list[dict]:
    return view(store).listing([t["surface"] for t in store.recent(200, active_only=True) if t["state"] in (RUNNING, NEEDS_HUMAN)])


def switch(store: Store, surface: str, on: bool) -> None:
    store.kv_set(f"account-off:{gemini.check_surface(surface)}", "" if on else "1")


def remember(store: Store, surface: str, **seen) -> None:
    store.kv_merge(f"account:{surface}", checked=time.time(), **seen)


def trouble(store: Store, surface: str, exc: GdockError) -> None:
    """A task found out that the account cannot be used: keep new tasks away from it."""
    if isinstance(exc, NoTaskMode):
        remember(store, surface, task_mode=False)
    elif isinstance(exc, NoModel) and exc.locked:
        old = json.loads(store.kv_get(f"account:{surface}") or "{}").get("locked", [])
        remember(store, surface, ready=False, problem=str(exc), locked=sorted({*old, *exc.locked}))
    else:
        remember(store, surface, ready=False, problem=str(exc))


def recovered(store: Store, surface: str, task_mode: bool = False) -> None:
    """A task got through on this account, with `task_mode` even into a new Task conversation."""
    r = json.loads(store.kv_get(f"account:{surface}") or "{}")
    if r and not r.get("ready"):
        remember(store, surface, ready=True, problem="")
    if task_mode and r.get("task_mode") is False:
        remember(store, surface, task_mode=True)


def inspect(store: Store, surface: str, enroll: bool = False, limit: float = float("inf")) -> dict:
    """Look at one account without sending anything.

    `enroll` is for the scan: the account that is signed in may take tasks from now on, and a browser window
    opened for the look is closed again. The result has `busy` if there was no chance to look, and `left_open`
    if that window is still there.
    """
    def note(seen: dict) -> dict:
        old, found = json.loads(store.kv_get(f"account:{surface}") or "{}"), dict(seen)
        late = time.monotonic() >= driver.deadline
        if found.get("account", "") == old.get("account", ""):
            if not found.get("plan") or late and rank(found["plan"]) < rank(old.get("plan", "")):
                found.pop("plan", None)  # it was not on screen this time, or not completely
            if late and not found.get("task_mode"):
                found.pop("task_mode", None)
        if late and not seen["ready"] and old.get("enrolled"):
            found = {}  # out of time says little about an account that worked; a task will find out
        if found.get("plan") and old.get("plan") and found["plan"] != old["plan"]:
            found["locked"] = []  # a new plan may have the models the old one lacked
        if enroll:
            found.update(scanned=time.time(), **({"enrolled": found["account"]} if found.get("account") else {}))
        remember(store, surface, **found)
        return seen

    driver = gemini.Driver(surface, store)
    driver.deadline = time.monotonic() + limit
    try:
        with driver.session(lock_timeout=30) as ui:
            ui.alert = False  # a look around does not ask the person for anything
            try:
                seen = {"ready": True, "problem": "", **ui.describe()}
            except GdockError as exc:
                seen = {"ready": False, "problem": str(exc)}
            note(seen)  # before the window is free again: the next one to use it may know better
            if enroll and driver.opened:
                closed = False
                with contextlib.suppress(GdockError):
                    closed = driver.close_window(ui)
                seen = seen if closed else {**seen, "left_open": True}
            return seen
    except WindowBusy as exc:  # says nothing about the account, so what we knew stays
        return {"ready": False, "problem": str(exc), "busy": True}
    except GdockError as exc:
        return note({"ready": False, "problem": str(exc)})
    finally:
        driver.close()


def scan(store: Store, budget: float = float("inf"), look=inspect, progress=lambda surface, seen: None) -> int:
    """Look at every account. Ends after about `budget` seconds; the next call goes on from there. Returns how many are left."""
    limited = budget < float("inf")
    end, began = time.monotonic() + budget, float(store.kv_get("account-scan") or 0)
    if time.time() - began > SCAN_LIFETIME:
        began = time.time()
        store.kv_set("account-scan", str(began))
    v = view(store)
    todo = [s for s in v.names if s not in v.off and v.rows.get(s, {}).get("scanned", 0) < began]
    looks, busy = 0, []
    while todo and (not looks or time.monotonic() + (SCAN_ONE if limited else 0) <= end):
        surface = todo.pop(0)
        seen = look(store, surface, enroll=True, limit=SCAN_ONE if limited else float("inf"))
        progress(surface, seen)
        looks += 1
        if seen.get("busy"):
            busy.append(surface)
        if not todo and not limited and len(busy) and looks < 3 * len(v.names):
            todo, busy = busy, []  # a task was using these; by now it may be done
    if not todo and not busy:
        store.kv_set("account-scan", "")
        store.kv_set("account-scanned", "1")
    return len(todo) + len(busy)


BLOCKING = (AccountBlocked, UnsupportedLayout)  # the failures that concern the account, not just this attempt
