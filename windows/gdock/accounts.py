"""The Gemini accounts on this computer: what plan each is on, and which ones may take a task.

`scan` opens every browser profile once and remembers what it saw. From then on a task that names no
account goes to the best plan with a free slot (the choice itself is made in Store.claim_slot), or where the
person's own settings (PREFS, changed with `geminidock`) send it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time

from . import folders, gemini
from .errors import AccountBlocked, BadRequest, GdockError, NoModel, NoTaskMode, ScreenLocked, UnsupportedLayout, WindowBusy
from .store import NEEDS_HUMAN, RUNNING, Store

RETRY_AFTER = 3600.0  # an account that stopped working gets another try after this long
SCAN_LIFETIME = 900.0  # a scan cut into several calls counts as one for this long
ALLOW_FREE = os.environ.get("GEMINIDOCK_ALLOW_FREE") == "1"  # free accounts, or ones whose plan was never seen
SCAN_ONE = 25.0  # seconds for one account when the whole scan has a time limit
PARALLEL = int(os.environ.get("GEMINIDOCK_PARALLEL") or 0)  # tasks at a time for one account; 0: as `slots` says
YIELD_FOR = 180.0  # how long new tasks keep out of a window the person was seen using

# What the person chose. `default` is a window and `account` who was signed in there at that time: it is the
# account that counts, so its other windows do too, and the same window does not once someone else signs in.
PREFS = {"default": "", "account": "", "where": "app", "rotate": "first", "together": False, "parallel": 3, "models": [], "free": False, "remote": False}
WHERE = {"auto": "网页优先，没有网页可用再用桌面应用", "app-first": "桌面应用优先，再用网页", "web": "只用网页", "app": "只用桌面应用"}
ROTATE = {"first": "默认账号优先，用不了才换别的", "turns": "所有可用账号轮流（容易被 Google 当成多号刷量）", "only": "只用默认账号"}
MOST_PARALLEL = 15  # Google lets one account have this many tasks at work, https://support.google.com/gemini/answer/17094507
TOGETHER = {False: "一次只用一个账号，别的任务排队", True: "几个账号可以同时跑（容易被 Google 当成多号刷量）"}


def rank(plan: str) -> int:
    plan = plan.casefold()
    return next((n for n, word in ((4, "ultra"), (3, "pro"), (2, "plus")) if word in plan), int(plan not in ("", "free")))


def slots(prefs: dict, surface: str) -> int:
    """How many tasks one account may have at work there. Those that edit a connected folder say in it when they are done;
    any others would have to take turns in the window all the time."""
    return max(1, PARALLEL or (prefs["parallel"] if surface == "app" and folders.available() else 1))


def surfaces() -> list[str]:
    """The desktop app and every browser profile, signed in or not."""
    return (["app"] if gemini.app_path() else []) + [f"web:{p}" for p in gemini.browser_profiles()]


class View:
    """What is known about the accounts at one moment. Everything that belongs to one decision uses one view."""

    def __init__(self, kv: dict[str, str], names: list[str]):
        self.names = names
        self.managed = bool(kv.get("account-scanned"))  # was a scan ever completed
        self.off = {k.partition(":")[2] for k, v in kv.items() if k.startswith("account-off:") and v}  # also those not listed right now
        every = {k.partition(":")[2]: json.loads(v) for k, v in kv.items() if k.startswith("account:")}
        self.rows = {s: every[s] for s in names if s in every}
        self.now = time.time()
        self.prefs = {**PREFS, **json.loads(kv.get("account-prefs") or "{}")}
        self.used = {k.partition(":")[2]: float(v) for k, v in kv.items() if k.startswith("account-used:")}  # when it last got a task
        # Accounts a scan has seen, in whichever window. One of them signing in elsewhere is no stranger.
        self.known = {r["enrolled"] for r in every.values() if r.get("enrolled")} | {k.partition(":")[2] for k in kv if k.startswith("account-id:")}
        self.off_accounts = {a for s in self.off for a in (every.get(s, {}).get("enrolled"), every.get(s, {}).get("account")) if a}
        # The plan belongs to the Google account, so the latest look at it counts in all of its windows.
        plans: dict[str, tuple[float, str]] = {}
        for r in every.values():
            if r.get("account") and r.get("plan"):
                plans[r["account"]] = max(plans.get(r["account"], (0.0, "")), (r.get("plan_at", r.get("checked", 0.0)), r["plan"]))
        for r in self.rows.values():
            if r.get("account") in plans:
                r["plan"] = plans[r["account"]][1]

    def account(self, surface: str) -> str:
        """Who was seen there. Nothing before a scan: what `check` once noted may be long out of date."""
        return self.rows.get(surface, {}).get("account", "") if self.managed else ""

    def stranger(self, r: dict) -> bool:
        """Is someone signed in there whom no scan has seen, or who was switched off where the scan saw them?"""
        who = r.get("account", "")
        return who != r.get("enrolled") and (who not in self.known or who in self.off_accounts)

    def yielding(self, surface: str) -> bool:
        """Is the person using that window themselves?"""
        return self.rows.get(surface, {}).get("in_use_until", 0) > self.now

    def is_default(self, surface: str) -> bool:
        """Is it the account the person chose? The same Google account in another window is."""
        chosen = self.prefs["default"]
        who = self.prefs["account"] or self.account(chosen)
        return bool(chosen) and (self.account(surface) == who if who and self.account(surface) else surface == chosen)

    def passed_over(self, surface: str) -> str:
        """Why the person's settings keep tasks away from a window that would work, or ''."""
        where = self.prefs["where"]
        if where in ("web", "app") and (surface == "app") != (where == "app"):
            return f"设置成{WHERE[where]}"
        return "设置成只用默认账号" if self.prefs["rotate"] == "only" and self.prefs["default"] and not self.is_default(surface) else ""

    def barred(self, surface: str) -> bool:
        """Switched off, or plain "web", which may be any profile, while one of them is switched off."""
        return surface in self.off or (surface == "web" and bool(self.off))

    def why_not(self, surface: str, mode: str, models: list[str] | None = None) -> str:
        """Why this account gets no task, or ''.

        `enrolled` is the Google account the scan saw there. Another account that was scanned may take its place;
        one that never was has to be scanned first.
        """
        r = self.rows.get(surface, {})
        wanted = (self.prefs["models"] or gemini.MODELS) if models is None else models
        if surface in self.off:
            return "已停用"
        if not r.get("scanned"):  # only `check` has looked at it, or nobody
            return "还没识别，请重新扫描"
        if wanted and gemini.model_keys(wanted) <= gemini.model_keys(r.get("locked", [])):
            return f"用不了 {'或'.join(wanted)}（套餐不够），换套餐后请重新扫描"
        if not r.get("ready") and not (r.get("enrolled") and self.now - r["checked"] > RETRY_AFTER):
            return r.get("problem") or "不可用"
        if not self.free() and rank(r.get("plan", "")) == 0:
            return "免费账号，不使用" if r.get("plan") else "没读到套餐，不使用"
        if not r.get("account"):
            return "没看到登录的是哪个账号，请重新扫描"
        if self.stranger(r):
            return "登录的账号在别处已停用" if r["account"] in self.off_accounts else "登录了没扫描过的账号，请重新扫描"
        return "没有任务模式，只能接 mode=chat" if mode == "task" and r.get("task_mode") is False else ""

    def free(self) -> bool:
        return ALLOW_FREE or self.prefs["free"]

    def choices(self, mode: str, without: str = "", models: list[str] | None = None) -> dict[str, tuple[int, str]]:
        """Accounts that may take a task: surface -> (score, account), the highest score first in line and among equals
        the first one. The same Google account counts once.

        Unless the person wants it the other way round, a browser window of our own comes before the desktop app,
        which is where the person is likely to work. Windows the person is using right now are left out as long as
        there is another one.
        """
        out: dict[str, tuple[int, str]] = {}
        app_first, turns = self.prefs["where"] == "app-first", self.prefs["rotate"] == "turns"
        for s in sorted(self.names if self.managed else (), key=lambda s: (self.yielding(s), (s == "app") != app_first)):
            if s != without and not self.why_not(s, mode, models) and not self.passed_over(s) and self.account(s) not in [a for _, a in out.values()]:
                score = rank(self.rows[s].get("plan", "")) + 10 * (app_first and s == "app") + 100 * self.is_default(s)
                out[s] = (0 if turns else score, self.account(s))
        if turns:
            out = dict(sorted(out.items(), key=lambda i: self.used.get(i[1][1], 0.0)))  # whoever has waited longest
        return {s: v for s, v in out.items() if not self.yielding(s)} or out

    def in_reach(self) -> list[str]:
        """The windows that may be used at all, and so may be opened to look at them."""
        return [s for s in self.names if s == "app"] if self.prefs["where"] == "app" else self.names

    def unscanned(self) -> list[str]:
        """Profiles that were added, or where someone else signed in, since the last scan."""
        def new(r: dict) -> bool:
            return not r.get("scanned") or bool(r.get("enrolled")) and self.stranger(r)
        return [s for s in self.in_reach() if s not in self.off and new(self.rows.get(s, {}))] if self.managed else []

    def listing(self, busy: list[str]) -> list[dict]:
        """Every account, the best plan on top. `busy` holds the surface of every running task."""
        owner = {a: s for s, (_, a) in self.choices("chat").items()}
        out = []
        for s in self.in_reach():
            r = self.rows.get(s, {})
            state = self.why_not(s, "chat") or self.passed_over(s)
            if not state and owner.get(r["account"], s) != s:
                state = f"和 {owner[r['account']]} 是同一个账号，不重复使用"
            elif not state:
                state = f"可用，但{self.why_not(s, 'task')}" if self.why_not(s, "task") else "可用，你正在用，先派给别的账号" if self.yielding(s) else "可用"
            out.append({"surface": s, "plan": r.get("plan", ""), "account": r.get("label", ""), "model": r.get("model", ""), "state": state, "running": busy.count(s),
                        **({"default": True} if self.is_default(s) else {})})
        return sorted(out, key=lambda i: (not i["state"].startswith("可用"), -rank(i["plan"]), self.names.index(i["surface"])))


def view(store: Store) -> View:
    return View(store.kv_all("account"), surfaces())


def app_only(store: Store) -> bool:
    return {**PREFS, **json.loads(store.kv_get("account-prefs") or "{}")}["where"] == "app"


def _busy(store: Store) -> list[str]:
    return [t["surface"] for t in store.recent(200, active_only=True) if t["state"] in (RUNNING, NEEDS_HUMAN)]


def listing(store: Store) -> list[dict]:
    return view(store).listing(_busy(store))


def next_up(store: Store, mode: str = "task") -> str:
    """The window a new task would go to now, or ''."""
    v, busy = view(store), _busy(store)
    choices = v.choices(mode)
    # As in Store.claim_slot: one with a free slot, the account at work if there may only be one, the highest score, the least busy.
    return max(choices, key=lambda s: (busy.count(s) < slots(v.prefs, s), not v.prefs["together"] and s in busy, choices[s][0], -busy.count(s)), default="")


def default_trouble(store: Store) -> str:
    """Why new tasks do not go to the chosen account first, or ''."""
    v = view(store)
    chosen = v.prefs["default"]
    if not chosen or any(map(v.is_default, v.choices("chat"))) and v.prefs["rotate"] != "turns":
        return ""
    if v.prefs["rotate"] == "turns":
        return "现在是轮流用，默认账号不会优先"
    if not v.managed:
        return "账号还没扫描过，先用 accounts 扫描一次"
    mine = [s for s in v.names if v.is_default(s)]
    if v.prefs["where"] == "app" and "app" not in mine:
        return ("设置成只用桌面应用，但它现在登录的不是默认账号，" + ("所以没有账号可用" if v.prefs["rotate"] == "only" else "任务会用它登录着的账号")
                + "。要用默认账号，请在 Gemini 桌面端切换过去")
    if any(v.yielding(s) and not v.why_not(s, "chat") for s in mine):
        return "你正在用默认账号的窗口，新任务先派给别的账号"
    if any(v.rows.get(s, {}).get("needs_extension") for s in mine):
        return ("默认账号要先装一次小扩展，" + ("装好之前没有账号可用" if v.prefs["rotate"] == "only" else "装好之前先派给别的账号")
                + "。在终端运行 geminidock，在「用哪个账号」里选它，会带着你装")
    reasons = [(bool(v.passed_over(s)), v.why_not(s, "chat") or v.passed_over(s)) for s in mine]
    return f"默认账号现在用不了：{min(reasons)[1]}" if reasons else "默认账号的浏览器用户已经不在了，请重新选"


def set_prefs(store: Store, **changes) -> dict:
    """Change what the person chose. Values are checked here, so that every way to get here behaves the same."""
    for name, allowed in (("where", WHERE), ("rotate", ROTATE)):
        if name in changes and changes[name] not in allowed:
            raise BadRequest(f"{name} 只能是 {'、'.join(allowed)}，收到 {changes[name]!r}")
    if "parallel" in changes and (type(changes["parallel"]) not in (int, float) or changes["parallel"] not in range(1, MOST_PARALLEL + 1)):
        raise BadRequest(f"parallel 只能是 1 到 {MOST_PARALLEL} 的整数，收到 {changes['parallel']!r}")
    new = {**view(store).prefs, **changes}
    new["parallel"] = int(new["parallel"])
    if new["default"] and new["default"] not in surfaces():
        if "default" in changes:
            raise BadRequest(f"没有这个账号：{new['default']}")
        new["default"] = ""  # that browser profile was deleted
    if "default" in changes:
        new["account"] = view(store).account(new["default"]) if new["default"] else ""
    if new["rotate"] == "only" and not new["default"]:
        if changes.get("rotate") == "only":
            raise BadRequest("要先选一个默认账号，才能只用它")
        new["rotate"] = "first"
    if changes.get("default"):
        switch(store, changes["default"], True)
    store.kv_set("account-prefs", json.dumps(new, ensure_ascii=False))
    return new


def people(store: Store) -> dict[str, dict]:
    """Who is behind every window: surface -> mail, name of the browser profile, id of the account.

    For the person's own screen only: addresses never go to a host agent. What Gemini showed counts; for a
    window that was not looked at yet it is the address the browser profile itself is signed in with.
    """
    v, profiles = view(store), gemini.profile_people()
    short = lambda mail: hashlib.sha256(mail.encode()).hexdigest()[:12]  # noqa: E731  # as in `Page.account`
    by_account = {short(mail): mail for _, mail in profiles.values() if mail}
    out = {}
    for s in v.names:
        name, mail = profiles.get(s.partition(":")[2], ("", ""))
        r = v.rows.get(s, {})
        out[s] = {"name": name, "mail": by_account.get(r["account"], r.get("label", "")) if r.get("account") else mail, "id": r.get("account") or (short(mail) if mail else s)}
    return out


def find(store: Store, word: str) -> str:
    """The window meant by `word`: a surface, a profile folder, or an address or profile name, also a part of it."""
    want, who, v = word.strip().casefold(), people(store), view(store)
    if not want:
        raise BadRequest("没有写是哪个账号")
    exact = lambda s, p: want in (s.casefold(), s.partition(":")[2].casefold(), p["mail"].casefold(), p["mail"].partition("@")[0].casefold())  # noqa: E731
    named = lambda s, p: want == p["name"].casefold()  # noqa: E731
    part = lambda s, p: want in p["mail"].casefold() or want in p["name"].casefold()  # noqa: E731
    for test in (exact, named, part):
        hits = [s for s, p in who.items() if test(s, p)]
        if len({who[s]["id"] for s in hits}) == 1:
            return min(hits, key=lambda s: (s == "app", bool(v.why_not(s, "chat"))))
        if hits:
            raise BadRequest(f"{word} 对得上好几个账号：{'、'.join(hits)}，请写完整一点")
    raise BadRequest(f"没有找到账号 {word}，用 accounts 查看有哪些")


def switch(store: Store, surface: str, on: bool) -> None:
    store.kv_set(f"account-off:{gemini.check_surface(surface)}", "" if on else "1")


def remember(store: Store, surface: str, **seen) -> None:
    now = time.time()
    old = json.loads(store.kv_get(f"account:{surface}") or "{}") if seen.get("account") else {}
    if seen.get("plan"):
        seen.setdefault("plan_at", now)
    elif old.get("account") == seen.get("account"):
        seen.pop("plan", None)  # it was not on screen this time
    if seen.get("account") and "locked" not in seen and old.get("locked") and old.get("account") != seen["account"]:
        seen["locked"] = []  # that was about someone else's plan
    if seen.get("enrolled"):
        store.kv_set(f"account-id:{seen['enrolled']}", "1")
    store.kv_merge(f"account:{surface}", checked=now, **seen)


def give_way(store: Store, surface: str) -> None:
    """The person is using that window: send new tasks elsewhere for a while."""
    store.kv_merge(f"account:{surface}", in_use_until=time.time() + YIELD_FOR)


def trouble(store: Store, surface: str, exc: GdockError) -> None:
    """A task found out that the account cannot be used: keep new tasks away from it."""
    if isinstance(exc, NoTaskMode):
        remember(store, surface, task_mode=False)
    elif isinstance(exc, NoModel) and exc.locked:
        old = json.loads(store.kv_get(f"account:{surface}") or "{}").get("locked", [])
        merged = list(old)
        seen = gemini.model_keys(merged)
        for m in exc.locked:
            k = gemini.model_key(m)
            if k and k not in seen:
                merged.append(m)
                seen.add(k)
        remember(store, surface, locked=sorted(merged))  # `why_not` compares it with the models that are wanted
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

    `enroll` is for the scan: the account that is signed in may take tasks from now on. A browser window opened
    for the look is closed again, except when `check` found something in it that only the person can clear.
    The result has `busy` if there was no chance to look, and `left_open` if that window is still there.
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
            wanted = False
            try:
                seen = {"ready": True, "problem": "", "needs_extension": False, **ui.describe()}
            except GdockError as exc:
                if driver.locked():
                    raise ScreenLocked("电脑锁屏了，解锁后再检查账号") from exc
                seen, wanted = {"ready": False, "problem": str(exc)}, isinstance(exc, AccountBlocked)
                if isinstance(exc, UnsupportedLayout):
                    page = ui.read()
                    seen.update(needs_extension=True, account=page.account, label=page.account_label, plan=page.plan)
            note(seen)  # before the window is free again: the next one to use it may know better
            if driver.opened and (enroll or not wanted):
                closed = False
                with contextlib.suppress(GdockError):
                    closed = driver.close_window(ui)
                seen = seen if closed else {**seen, "left_open": True}
            return seen
    except (WindowBusy, ScreenLocked) as exc:  # says nothing about the account, so what we knew stays
        return {"ready": False, "problem": str(exc), "busy": True}
    except GdockError as exc:
        return note({"ready": False, "problem": str(exc)})
    finally:
        driver.close()


def look_again(store: Store) -> bool:
    """The person may switch the desktop app to another account and back at any time, and what is on record is from the
    last look. If the chosen account is signed in there now without us knowing, take note of it. Returns whether it was so."""
    v = view(store)
    if not v.prefs["default"] or v.prefs["where"] == "web" or "app" not in v.names or "app" in v.off or v.is_default("app"):
        return False
    driver = gemini.Driver("app", store)
    try:
        now = driver.signed_in()
    except GdockError:
        now = ""
    finally:
        driver.close()
    if not now or now != (v.prefs["account"] or v.account(v.prefs["default"])):
        return False
    inspect(store, "app", enroll=True, limit=SCAN_ONE)
    return True


def scan(store: Store, budget: float = float("inf"), look=inspect, progress=lambda surface, seen: None) -> int:
    """Look at every account. Ends after about `budget` seconds; the next call goes on from there. Returns how many are left."""
    limited = budget < float("inf")
    end, began = time.monotonic() + budget, float(store.kv_get("account-scan") or 0)
    if time.time() - began > SCAN_LIFETIME:
        began = time.time()
        store.kv_set("account-scan", str(began))
    v = view(store)
    todo = [s for s in v.in_reach() if s not in v.off and v.rows.get(s, {}).get("scanned", 0) < began]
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
