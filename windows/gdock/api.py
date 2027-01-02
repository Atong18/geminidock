"""What callers can do. The CLI and the MCP server are thin wrappers around these functions."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

from . import accounts, engine, gemini
from .bridge import BRIDGE_EXE
from .errors import BadRequest, GdockError
from .protocol import check_brief, digest, first_message, folder_file, folder_message, next_message, render_brief, task_title
from .store import ACTIVE, AUTO, LEASE_SECONDS, NEEDS_HUMAN, STATE_DIR, Store
from . import tools as local_tools
from .workspace import TASK_ROOT, Workspace

LAUNCHER = Path(__file__).resolve().parent.parent / "geminidock.py"
PROMPT_BUDGET = int(os.environ.get("GEMINIDOCK_PROMPT_CHARS", "100000"))


def start_worker(task: dict) -> None:
    gemini.spawn_detached([sys.executable, "-X", "utf8", str(LAUNCHER), "worker", task["task_id"]], cwd=str(STATE_DIR),
                          env={**os.environ, "GEMINIDOCK_STATE_DIR": str(STATE_DIR)})


def _clean(values) -> list[str]:
    if isinstance(values, str):
        values = [values]
    return [str(v).strip() for v in values or [] if str(v).strip()]


def _same(root: Path, paths: list[str]) -> list[str]:
    """One spelling for paths that mean the same file, so a repeated brief is recognised."""
    return sorted({os.path.normcase(os.path.realpath(root / p)) for p in paths})


def _parse_models(model: str | None) -> list[str] | None:
    if model is None:
        return None
    items, seen = [], set()
    for raw in model.split(","):
        m = raw.strip()
        k = gemini.model_key(m) if m else ""
        if k and k not in seen:
            items.append(m)
            seen.add(k)
    return items or None


def dispatch(store: Store, *, dir: str, brief: dict[str, str], files=None, allow=None, checks=None, surface: str = "auto", mode: str = "task",
             model: str | None = None, timeout_min: float | None = None, apply: bool = True, title: str = "", tools=None, skills=None, worker=start_worker) -> dict:
    root = Path(dir.strip()).expanduser()
    if not root.is_absolute():  # a missing folder would otherwise mean wherever this server was started
        raise BadRequest(f"dir 要写项目目录的绝对路径，收到 {dir!r}")
    if not root.is_dir():
        raise BadRequest(f"项目目录不存在：{dir}")
    root = Path(os.path.realpath(root))
    if len(root.parts) < 2:
        raise BadRequest("不能把整个磁盘当作项目目录")
    if mode not in ("task", "chat"):
        raise BadRequest("mode 只能是 task 或 chat")
    if timeout_min is not None and not timeout_min > 0:
        raise BadRequest("timeout_min 要大于 0")
    warnings = check_brief(brief)
    asked = surface
    gemini.check_surface(surface)
    files, allow, checks = _clean(files), _clean(allow), _clean(checks)
    tools, skills = _clean(tools), _clean(skills)
    if tools or skills:
        local_tools.check(store, tools, skills)
        if mode != "task" or not (surface == "app" or surface == AUTO and accounts.view(store).prefs["where"] != "web"):
            raise BadRequest("技能和工具只能在 Gemini 桌面端的任务模式里用：surface=app，mode=task")
        surface = "app"
    models = _parse_models(model)
    wanted = models or accounts.view(store).prefs["models"] or None  # what the person set counts unless the task says otherwise
    text = render_brief(brief)
    if allow:
        text += "\n\n## 允许修改的路径\n" + "\n".join(f"- {a}" for a in allow)
    if checks:
        text += "\n\n## 本地会运行的验收命令\n" + "\n".join(f"- {c}" for c in checks)
    if not apply:
        text += "\n\n（本次改动只作为提案保存，不会写入项目。）"

    same = [os.path.normcase(str(root)), render_brief(brief), mode, apply, _same(root, files), _same(root, allow), checks]
    if tools or skills:
        same.append([tools, skills])
    if models is not None:
        same.append([gemini.model_key(m) for m in models])
    key = hashlib.sha256(repr(same).encode()).hexdigest()
    task_id = time.strftime("%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    task_dir = root / TASK_ROOT / task_id
    duplicate = next((t for t in store.recent(200, active_only=True) if t["key"] == key), None)
    created = False
    if duplicate is None:
        surface, spread = _choose(store, surface, mode, warnings, models=wanted)
        ws = Workspace(root, task_dir, allow)
        packed, included, notes = ws.pack(files, PROMPT_BUDGET - len(text) - 12_000)
        if notes:
            packed += "\n\nNot included:\n- " + "\n- ".join(notes)
        title = task_title(title, brief["goal"])
        message = first_message(task_id, text, ws.describe(), packed, title)
        task_dir.mkdir(parents=True)
        with contextlib.suppress(FileExistsError), open(task_dir.parent / ".gitignore", "x") as fh:
            fh.write("*\n")  # keeps the task folder out of `git status` without touching the repository's own settings
        (task_dir / "brief.md").write_text(text + "\n", "utf-8")
        (task_dir / "round-1.prompt.md").write_text(message, "utf-8")
        now = time.time()
        options = {"allow": allow, "checks": checks, "apply": apply, "timeout_min": timeout_min or 0, "auto": asked == AUTO and not (tools or skills), "files": files, "title": title, **({"tools": tools} if tools else {}), **({"skills": skills} if skills else {})}
        if wanted:
            options["models"] = wanted
        task, created = store.add(dict(task_id=task_id, key=key, dir=str(root), task_dir=str(task_dir), surface=surface, mode=mode, state="queued",
                                       created=now, heartbeat=now, options=options))
        duplicate = None if created else task
        if not created:  # another caller dispatched the same brief in this very moment
            shutil.rmtree(task_dir, ignore_errors=True)
        warnings += [f"没有附上 {n}" for n in notes]
    if not created:
        out = ensure_worker(store, duplicate, worker)
        return {**summary(store, out), "duplicate": True, "note": "同样的任务正在进行，没有重复派发。"}
    store.log(task_id, "已创建，账号自动分配" if spread else f"已创建，目标 {surface}")
    worker(task)
    out = summary(store, store.get(task_id))
    if warnings:
        out["warnings"] = warnings
    return out


def _choose(store: Store, surface: str, mode: str, warnings: list[str], models: list[str] | None = None) -> tuple[str, bool]:
    """Where a new task goes. Second value: the worker picks the account when the task's turn comes."""
    known = accounts.view(store)
    fallback = known.prefs["default"] or ("web" if known.prefs["where"] == "web" else gemini.check_surface(AUTO))
    if accounts.app_only(store):
        if gemini.app_path() is None:
            raise GdockError("网页端默认是关闭的，而这台电脑没有装 Gemini 桌面端。装好桌面端，或者由用户自己运行 `geminidock settings --where auto` 打开网页端")
        if surface.startswith("web"):
            warnings.append("网页端已经关闭，这个任务改用桌面端")
            surface = "app"
        fallback = "app"
    if surface != AUTO:
        plan = known.rows.get(surface, {}).get("plan")
        if plan is not None and accounts.rank(plan) == 0 and not known.free():
            raise GdockError(f"{surface} 是免费账号（或没读到套餐），已禁止使用。请换一个付费账号")
        return surface, False
    if not known.managed:
        if known.barred(fallback):
            raise GdockError("有账号被停用，但账号还没扫描完。先用 accounts 扫描完，或者用 surface 点名一个账号")
        return fallback, False
    if not known.choices(mode, models=models) and accounts.look_again(store):
        known = accounts.view(store)
    if not known.choices(mode, models=models):
        raise GdockError("没有能接这个任务的账号：" + "；".join(f"{s} {known.why_not(s, mode, models) or known.passed_over(s)}" for s in known.names) + "。处理好后用 accounts 重新扫描（rescan），或者用 surface 点名一个账号")
    new = known.unscanned()
    if new:
        warnings.append(f"这些浏览器用户是新加的或换了登录账号：{'、'.join(new)}。用 accounts 重新扫描（rescan）后才会参与自动分配")
    return AUTO, True


def followup(store: Store, task_id: str, text: str, *, files=None, checks=None, timeout_min: float | None = None, worker=start_worker) -> dict:
    task = _need(store, task_id)
    if not text.strip():
        raise BadRequest("追问内容是空的")
    fingerprint = hashlib.sha256((text + "\0".join(_clean(files))).encode()).hexdigest()
    if task["state"] in ACTIVE:
        if task["options"].get("followup") == fingerprint:
            return {**summary(store, ensure_worker(store, task, worker)), "duplicate": True, "note": "这条追问已经在处理，没有重复发送。"}
        raise GdockError(f"任务 {task_id} 还在进行，等它结束后再追问，或先取消")
    if not task["conv_id"]:
        raise GdockError(f"任务 {task_id} 还没有建立过 Gemini 对话，请重新派发")
    if task["surface"].startswith("web") and accounts.app_only(store):
        raise GdockError("网页端已经关闭，这段对话在网页端，不能追问。请重新派一个任务，会用桌面端")
    opts = {**task["options"], "followup": fingerprint}
    if checks is not None:
        opts["checks"] = _clean(checks)
    opts["timeout_min"] = timeout_min or 0
    ws = Workspace(Path(task["dir"]), Path(task["task_dir"]), opts.get("allow"))
    if engine.in_folder(task):
        return _reopen(store, task, opts, ws, text, _clean(files), worker)
    body = "Follow-up on the same task. Everything from earlier in this conversation still applies.\n\n# Request\n" + text.strip()
    touched = sorted(ws.touched())
    if touched:
        body += "\n\nFiles you changed so far (ask with @@need if you need their current content): " + ", ".join(touched)
    packed, _, notes = ws.pack(_clean(files), PROMPT_BUDGET - len(body) - 5000)
    if packed:
        body += "\n\n# Current file contents\n" + packed
    if notes:
        body += "\n\nNot included:\n- " + "\n- ".join(notes)
    return _reopen(store, task, opts, ws, body, [], worker)


def _reopen(store: Store, task: dict, opts: dict, ws: Workspace, body: str, files: list[str], worker) -> dict:
    task_id, n = task["task_id"], task["round"] + 1
    # The task row names the file to send, so of two follow-ups at once exactly one counts.
    own = uuid.uuid4().hex[:6]
    prompt = Path(task["task_dir"]) / f"round-{n}.prompt.{own}.md"
    if engine.in_folder(task):
        (prompt.parent / f"round-{n}-{own}.md").write_text(folder_file(body, n, opts.get("apply", True), files), "utf-8")
        prompt.write_text(folder_message(task_id, n, opts.get("inside", ""), f"round-{n}-{own}.md", opts.get("title", ""), opts.get("mount", "")), "utf-8")
    else:
        prompt.write_text(next_message(task_id, n, body, opts.get("title", "")), "utf-8")
    opts["prompts"] = {**opts.get("prompts", {}), str(n): prompt.name}
    if not store.reopen(task_id, n - 1, round=n, phase="send", sending=0, deadline=0, options=opts, counters={"span": n}, message="排队中"):
        prompt.unlink(missing_ok=True)
        raise GdockError(f"任务 {task_id} 刚刚被别的调用方重新打开，这条追问没有发送")
    store.log(task_id, f"追问，第 {n} 轮")
    task = store.get(task_id)
    worker(task)
    return summary(store, task)


def ensure_worker(store: Store, task: dict, worker=start_worker) -> dict:
    """Restart supervision if the worker of an active task has died."""
    if task["state"] not in ACTIVE or time.time() - task["heartbeat"] < LEASE_SECONDS:
        return task
    if store.revive(task["task_id"], engine.MAX_RESPAWNS) == "start":
        store.log(task["task_id"], "监督进程中断，已自动接续")
        worker(task)
    return store.get(task["task_id"])


def sweep(store: Store, worker=start_worker) -> None:
    """Every caller and every worker looks after all active tasks, not only its own."""
    for task in store.stale():
        ensure_worker(store, task, worker)


def _need(store: Store, task_id: str) -> dict:
    task = store.get(task_id)
    if task is None:
        raise BadRequest(f"没有这个任务：{task_id}")
    return task


def summary(store: Store, task: dict, full: bool = False) -> dict:
    ended = task["finished"] or time.time()
    out = {"task_id": task["task_id"], "title": task["options"].get("title", ""), "state": task["state"], "message": task["message"], "dir": task["dir"], "surface": task["surface"],
           "round": task["round"], "elapsed_sec": round(ended - (task["started"] or task["created"]))}
    plan = accounts.view(store).rows.get(task["surface"], {}).get("plan")
    if plan:
        out["plan"] = plan
    if task["options"].get("skipped"):
        out["skipped_accounts"] = task["options"]["skipped"]
    if task["error"]:
        out["error"] = task["error"]
    if task["conv_id"]:
        out["conversation"] = f"https://gemini.google.com/app/{task['conv_id']}"
    if task["state"] not in ACTIVE:
        result = Path(task["task_dir"]) / "result.md"
        out["result_path"] = str(result)
        if full and result.exists():
            out["result"] = digest(result.read_text("utf-8"))
    elif full:
        out["recent_events"] = [f"{time.strftime('%H:%M:%S', time.localtime(ts))} {text}" for ts, text in store.events(task["task_id"], 6)]
    if task["state"] == NEEDS_HUMAN:
        out["action_required"] = task["message"]
    return out


def status(store: Store, task_id: str | None = None, worker=start_worker) -> dict:
    sweep(store, worker)
    if task_id:
        return summary(store, _need(store, task_id), full=True)
    return {"tasks": [summary(store, t) for t in store.recent(10)]}


RECOVER = 90.0  # seconds a task that needs the person gets to go on by itself, for a caller that has just dealt with it


def wait(store: Store, task_id: str, timeout_sec: float = 45, worker=start_worker) -> dict:
    """Block until the task ends, needs the person, or the time is up."""
    return wait_all(store, [task_id], timeout_sec, worker)[0]


def wait_all(store: Store, task_ids: list[str], timeout_sec: float = 45, worker=start_worker) -> list[dict]:
    """The same for several tasks: until all have ended, or one needs the person."""
    began = time.monotonic()
    end = began + max(0.0, timeout_sec)
    swept = 0.0
    while True:
        if time.monotonic() - swept > 10:
            swept = time.monotonic()
            sweep(store, worker)
        tasks = [ensure_worker(store, _need(store, i), worker) for i in task_ids]
        if all(t["state"] not in ACTIVE for t in tasks) or any(t["state"] == NEEDS_HUMAN for t in tasks) and time.monotonic() - began >= RECOVER or time.monotonic() >= end:
            return [summary(store, t, full=True) for t in tasks]
        time.sleep(0.5)


def cancel(store: Store, task_id: str) -> dict:
    task = _need(store, task_id)
    if task["state"] not in ACTIVE:
        return summary(store, task)
    store.update(task_id, cancel=1)  # whoever runs this task next, also after a crash here, ends it
    me = uuid.uuid4().hex
    if store.take_lease(task_id, me):  # it has no living worker, which may have died while writing files
        ws = Workspace(Path(task["dir"]), Path(task["task_dir"]), task["options"].get("allow"))
        left = ws.abandon()
        if not engine.desk(task):
            engine.settle(ws, task)
        engine.clear(task)
        store.update(task_id, me, state="cancelled", owner="", finished=time.time(), message="已取消" + (f"，这些文件没能恢复，请检查：{'、'.join(left)}" if left else ""))
    else:
        end = time.monotonic() + 20
        while time.monotonic() < end and store.get(task_id)["state"] in ACTIVE:
            time.sleep(0.3)
    return summary(store, store.get(task_id))


def revert(store: Store, task_id: str) -> dict:
    task = _need(store, task_id)
    if task["state"] in ACTIVE:
        raise GdockError("任务还在进行，先取消再撤销")
    restored = Workspace(Path(task["dir"]), Path(task["task_dir"])).revert()
    store.log(task_id, f"撤销了 {len(restored)} 个文件")
    return {"task_id": task_id, "restored": restored}


def check(store: Store, surface: str = "auto") -> dict:
    """Look at the environment without sending anything."""
    if accounts.app_only(store):
        if gemini.check_surface(surface).startswith("web") and surface != AUTO:
            raise BadRequest("网页端已经关闭，只用桌面端")
        surface = "app"
    surface = gemini.check_surface(surface) if surface != AUTO else accounts.view(store).prefs["default"] or gemini.check_surface(AUTO)
    out = {"surface": surface, "bridge": BRIDGE_EXE.exists(), "app": str(gemini.app_path() or ""), "browser": str(gemini.browser_path() or ""), "state_dir": str(STATE_DIR)}
    if not out["bridge"]:
        return {**out, "ready": False, "problem": "缺少 uia-bridge.exe，先运行 windows\\build.ps1"}
    seen = accounts.inspect(store, surface)
    if not seen["ready"]:
        return {**out, **seen}
    return {**out, "ready": True, "account": seen["label"] or "（页面未显示）", "plan": seen["plan"] or "（页面未显示）", "model": seen["model"],
            "task_mode": "未知（窗口停在一个已有对话里）" if seen["task_mode"] is None else seen["task_mode"], "conversation": seen["conversation"]}


def settings(store: Store, *, default: str | None = None, where: str | None = None, rotate: str | None = None, together: bool | None = None, model: str | None = None,
             free: bool | None = None, parallel: int | None = None, remote: bool | None = None) -> dict:
    """What the person chose, after changing what is given. `default` is a surface, or a name or address that `accounts.find` knows."""
    changes = {k: v for k, v in (("where", where), ("rotate", rotate), ("together", together), ("free", free), ("parallel", parallel), ("remote", remote)) if v is not None}
    if default is not None:
        changes["default"] = "" if default.strip().casefold() in ("", "auto", "自动") else accounts.find(store, default)
    if model is not None:
        changes["models"] = [] if model.strip().casefold() == "auto" else _parse_models(model) or []
    if changes:
        accounts.set_prefs(store, **changes)
    v = accounts.view(store)
    out = {"default": v.prefs["default"] or "auto", "default_account": v.rows.get(v.prefs["default"], {}).get("label", ""), "where": v.prefs["where"], "rotate": v.prefs["rotate"], "together": v.prefs["together"], "parallel": v.prefs["parallel"],
           "model": ",".join(v.prefs["models"] or gemini.MODELS), "free": v.free(), "remote": v.prefs["remote"], "tools": list(local_tools.grants(store)), "next": accounts.next_up(store)}
    note = accounts.default_trouble(store)
    return {**out, "note": note} if note else out


def list_accounts(store: Store, rescan: bool = False, enable=None, disable=None, budget: float = 45, progress=lambda surface, seen: None) -> dict:
    """The accounts a task may go to. The first call, and `rescan`, opens every browser profile once."""
    if not BRIDGE_EXE.exists():
        raise GdockError("缺少 uia-bridge.exe，先运行 windows\\build.ps1")
    for names, on in ((_clean(enable), True), (_clean(disable), False)):
        for name in names:
            if name not in accounts.surfaces():
                raise BadRequest(f"没有这个账号：{name}。可选：{'、'.join(accounts.surfaces())}")
            accounts.switch(store, name, on)
    still_open, waiting = [], ""

    def seen(surface: str, result: dict) -> None:
        nonlocal waiting
        progress(surface, result)
        if result.get("busy"):
            waiting = result["problem"]
        if result.get("left_open"):
            still_open.append(surface)
    left = accounts.scan(store, budget, progress=seen) if rescan or not accounts.view(store).managed else 0
    out = {"accounts": accounts.listing(store)}
    if still_open:
        out["left_open"] = still_open
    if left:
        out["remaining"] = left
        out["note"] = f"还有 {left} 个没识别完（{waiting}），过一会儿再用 rescan=true 接着扫描。" if waiting else f"还有 {left} 个没识别完，用 rescan=true 再调用一次会接着扫描。"
    elif accounts.view(store).unscanned():
        out["note"] = "有新加的或换了登录账号的浏览器用户，用 rescan=true 重新扫描。"
    return out
