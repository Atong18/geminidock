"""Task state shared by every caller on this computer (SQLite, one file).

One row per task. A worker owns a task through a lease: a random token plus a heartbeat. If the
heartbeat stops, the next `status` or `wait` starts a new worker that picks the task up where it was.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .errors import LeaseLost

if TYPE_CHECKING:
    from .accounts import View

STATE_DIR = Path(os.environ.get("GEMINIDOCK_STATE_DIR") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "geminidock").absolute()
LEASE_SECONDS = 45.0
QUEUED, RUNNING, NEEDS_HUMAN = "queued", "running", "needs_human"
ACTIVE = (QUEUED, RUNNING, NEEDS_HUMAN)
AUTO = "auto"  # the surface of a queued task that may go to any account
NO_ACCOUNT = "没有能接这个任务的账号，用 accounts 查看原因"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY, key TEXT NOT NULL, dir TEXT NOT NULL, task_dir TEXT NOT NULL, surface TEXT NOT NULL,
  mode TEXT NOT NULL, state TEXT NOT NULL, phase TEXT NOT NULL DEFAULT 'send', round INTEGER NOT NULL DEFAULT 1,
  sending INTEGER NOT NULL DEFAULT 0, conv_id TEXT NOT NULL DEFAULT '', account TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL DEFAULT '', heartbeat REAL NOT NULL DEFAULT 0, respawns INTEGER NOT NULL DEFAULT 0,
  cancel INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, started REAL NOT NULL DEFAULT 0, finished REAL NOT NULL DEFAULT 0,
  deadline REAL NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
  options TEXT NOT NULL DEFAULT '{}', counters TEXT NOT NULL DEFAULT '{}');
CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_key ON tasks(key) WHERE state IN ('queued','running','needs_human');
CREATE TABLE IF NOT EXISTS events (task_id TEXT NOT NULL, ts REAL NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_by_task ON events(task_id, ts);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def open_choice(task: dict) -> bool:
    """May this task still go to any account? Not after something may have been sent."""
    return task["surface"] == AUTO or (bool(task["options"].get("auto")) and task["state"] == QUEUED and nothing_sent(task))


def nothing_sent(task: dict) -> bool:
    return task["round"] == 1 and task["phase"] == "send" and not task["sending"] and not task["conv_id"]


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path or STATE_DIR / "state.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextlib.contextmanager
    def _db(self, write: bool = False):
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @staticmethod
    def _task(row) -> dict | None:
        if row is None:
            return None
        task = dict(row)
        task["options"] = json.loads(task["options"])
        task["counters"] = json.loads(task["counters"])
        return task

    # ---- tasks -------------------------------------------------------------------------

    def add(self, task: dict) -> tuple[dict, bool]:
        """Insert a task, or return the active one with the same key. Second value: was it created."""
        row = dict(task, options=json.dumps(task.get("options", {}), ensure_ascii=False))
        with self._db(write=True) as db:
            old = db.execute("SELECT * FROM tasks WHERE key=? AND state IN ('queued','running','needs_human')", (task["key"],)).fetchone()
            if old is not None:
                return self._task(old), False
            db.execute(f"INSERT INTO tasks ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        return self.get(task["task_id"]), True

    def get(self, task_id: str) -> dict | None:
        with self._db() as db:
            return self._task(db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone())

    def recent(self, limit: int = 10, active_only: bool = False) -> list[dict]:
        where = "WHERE state IN ('queued','running','needs_human')" if active_only else ""
        with self._db() as db:
            return [self._task(r) for r in db.execute(f"SELECT * FROM tasks {where} ORDER BY created DESC LIMIT ?", (limit,))]

    def stale(self) -> list[dict]:
        """Active tasks whose worker stopped."""
        with self._db() as db:
            return [self._task(r) for r in db.execute("SELECT * FROM tasks WHERE state IN ('queued','running','needs_human') AND heartbeat<?", (time.time() - LEASE_SECONDS,))]

    def update(self, task_id: str, lease: str | None = None, **fields) -> None:
        """Write fields. With `lease`, fails if another worker owns the task or the lease ran out.

        A worker that was frozen (the computer slept) may not go on: others no longer counted on it.
        """
        for k in ("options", "counters"):
            if k in fields:
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        sets = ",".join(f"{k}=?" for k in fields)
        sql, args = f"UPDATE tasks SET {sets} WHERE task_id=?", [*fields.values(), task_id]
        with self._db(write=True) as db:
            if lease is not None:
                sql, args = sql + " AND owner=? AND heartbeat>=?", args + [lease, time.time() - LEASE_SECONDS]
            if db.execute(sql, args).rowcount == 0:
                raise LeaseLost(f"task {task_id} is handled by another worker")

    def take_lease(self, task_id: str, owner: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._db(write=True) as db:
            return db.execute(
                "UPDATE tasks SET owner=?, heartbeat=? WHERE task_id=? AND state IN ('queued','running','needs_human') AND (owner='' OR heartbeat<?)",
                (owner, now, task_id, now - LEASE_SECONDS)).rowcount == 1

    def revive(self, task_id: str, max_respawns: int) -> str:
        """Free a task whose worker died. Returns 'start' to exactly one caller, 'gave-up', or ''.

        It goes back to the queue: another task may have taken its folder or window slot in the meantime.
        The time without a worker does not count against its time limit.
        """
        now = time.time()
        with self._db(write=True) as db:
            row = db.execute("SELECT respawns FROM tasks WHERE task_id=? AND state IN ('queued','running','needs_human') AND heartbeat<?",
                             (task_id, now - LEASE_SECONDS)).fetchone()
            if row is None:
                return ""
            if row["respawns"] >= max_respawns:
                db.execute("UPDATE tasks SET state='failed', error='worker_died', finished=?, message='监督进程多次异常退出' WHERE task_id=?", (now, task_id))
                return "gave-up"
            db.execute("UPDATE tasks SET owner='', state='queued', deadline=CASE WHEN deadline>0 THEN deadline+(?-heartbeat) ELSE 0 END, heartbeat=?, respawns=respawns+1 WHERE task_id=?",
                       (now, now, task_id))
            return "start"

    def reopen(self, task_id: str, last_round: int, **fields) -> bool:
        """Put a finished task back in the queue (follow-up). False if it is active or someone else already did."""
        fields = {**fields, "state": QUEUED, "owner": "", "heartbeat": time.time(), "cancel": 0, "error": "", "started": 0, "finished": 0, "respawns": 0}
        for k in ("options", "counters"):
            if k in fields:
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        sets = ",".join(f"{k}=?" for k in fields)
        with self._db(write=True) as db:
            try:
                return db.execute(f"UPDATE tasks SET {sets} WHERE task_id=? AND round=? AND state NOT IN ('queued','running','needs_human')",
                                  [*fields.values(), task_id, last_round]).rowcount == 1
            except sqlite3.IntegrityError:  # the same brief is already running as another task
                return False

    def claim_slot(self, task_id: str, owner: str, limit: int | Callable[[str], int], look: Callable[[dict[str, str]], "View"] | None = None) -> str:
        """Move queued -> running when it is this task's turn. Returns '' on success, else what it waits for.

        A task whose account is open gets one here: the highest score of View.choices that has a free slot, and among
        equals the least busy one. Tasks that came first go first, unless they cannot start yet. `look` turns the stored account records into a view; it is called inside the
        transaction, so an account that was just switched off is never taken. `limit`: tasks at a time, for all accounts or by surface.
        """
        now, slots = time.time(), limit if callable(limit) else lambda surface: limit
        with self._db(write=True) as db:
            me = self._task(db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone())
            if me["owner"] != owner:
                raise LeaseLost(task_id)
            if me["state"] != QUEUED:
                return ""
            alive = [self._task(r) for r in db.execute(
                "SELECT * FROM tasks WHERE state IN ('queued','running','needs_human') AND task_id<>? AND heartbeat>?", (task_id, now - LEASE_SECONDS))]
            busy = [t for t in alive if t["state"] != QUEUED]
            same_dir = next((t for t in busy if clash(t, me)), None)
            if same_dir:
                return f"任务 {same_dir['task_id']} 正在改同一个目录，可能改到同样的文件"
            view = look(self._kv(db, "account")) if look else None
            cached: dict[tuple[str, tuple[str, ...] | None], dict[str, tuple[int, str]]] = {}

            def account(t: dict) -> str:
                return t["account"] or (view.account(t["surface"]) if view else "")

            def options(t: dict) -> dict[str, tuple[int, str]]:
                if open_choice(t) and view and view.managed:
                    models = t["options"].get("models")
                    key = (t["mode"], None if models is None else tuple(models))
                    if key not in cached:
                        cached[key] = view.choices(t["mode"], models=models)
                    return cached[key]
                if t["surface"] == AUTO or (open_choice(t) and view and view.barred(t["surface"])):
                    return {}
                return {t["surface"]: (0, account(t))}

            # The desktop app and a browser profile can be the same Google account, so both window and account count.
            taken = [(t["surface"], account(t)) for t in busy]

            def free(t: dict) -> dict[str, tuple[int, int]]:
                load = {s: sum(s == w or bool(a) and a == b for w, b in taken) for s, (_, a) in options(t).items()}
                return {s: (-options(t)[s][0], n) for s, n in load.items() if n < slots(s)}

            mine, open_to_me = options(me), free(me)
            if not mine:
                return NO_ACCOUNT
            if view and not view.prefs["together"]:  # Google takes several accounts at work on one computer for pooling
                running = [(t["surface"], account(t)) for t in busy if t["state"] == RUNNING]
                open_to_me = {s: v for s, v in open_to_me.items() if all(s == w or bool(a) and a == mine[s][1] for w, a in running)}
                if not open_to_me:
                    return "一次只用一个账号，另一个账号上的任务结束后再开始"
            if not open_to_me:
                return "、".join(f"{s} 已有 {slots(s)} 个任务在跑" for s in mine)

            def rival(t: dict) -> bool:
                """Came first, could start right now, and wants something this task wants."""
                if t["state"] != QUEUED or (t["created"], t["task_id"]) > (me["created"], task_id) or any(clash(t, b) for b in busy) or not free(t):
                    return False
                return clash(t, me) or any(s == x or bool(a) and a == y for s, (_, a) in options(t).items() for x, (_, y) in mine.items())

            ahead = sum(map(rival, alive))
            if ahead:
                return f"前面还有 {ahead} 个任务"
            surface = min(open_to_me, key=open_to_me.get)  # highest score, then least busy; the first one wins a tie
            db.execute("UPDATE tasks SET state=?, surface=?, account=?, started=CASE WHEN started=0 THEN ? ELSE started END WHERE task_id=?",
                       (RUNNING, surface, mine[surface][1] if open_choice(me) else me["account"], now, task_id))
            db.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (f"account-used:{mine[surface][1] or surface}", str(now)))
            return ""

    def begin_send(self, task_id: str, lease: str, allowed: Callable[[dict[str, str]], bool]) -> bool:
        """Note that send is about to be pressed, unless the account was switched off in the meantime."""
        with self._db(write=True) as db:
            if not allowed(self._kv(db, "account")):
                return False
            if db.execute("UPDATE tasks SET sending=1 WHERE task_id=? AND owner=? AND heartbeat>=?", (task_id, lease, time.time() - LEASE_SECONDS)).rowcount == 0:
                raise LeaseLost(f"task {task_id} is handled by another worker")
            return True

    # ---- events and small values -------------------------------------------------------

    def log(self, task_id: str, text: str) -> None:
        with self._db(write=True) as db:
            db.execute("INSERT INTO events VALUES (?,?,?)", (task_id, time.time(), text))

    def events(self, task_id: str, limit: int = 20) -> list[tuple[float, str]]:
        with self._db() as db:
            rows = db.execute("SELECT ts,text FROM events WHERE task_id=? ORDER BY ts DESC, rowid DESC LIMIT ?", (task_id, limit)).fetchall()
        return [(r["ts"], r["text"]) for r in reversed(rows)]

    def kv_get(self, key: str) -> str:
        with self._db() as db:
            row = db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return row["v"] if row else ""

    def kv_set(self, key: str, value: str) -> None:
        with self._db(write=True) as db:
            db.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))

    @staticmethod
    def _kv(db, prefix: str) -> dict[str, str]:
        return {r["k"]: r["v"] for r in db.execute("SELECT k,v FROM kv WHERE substr(k,1,?)=?", (len(prefix), prefix))}

    def kv_all(self, prefix: str) -> dict[str, str]:
        """Every value whose key starts with `prefix`."""
        with self._db() as db:
            return self._kv(db, prefix)

    def kv_merge(self, key: str, **fields) -> None:
        """Change some fields of a value that is a JSON object."""
        with self._db(write=True) as db:
            row = db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            value = json.dumps({**(json.loads(row["v"]) if row else {}), **fields}, ensure_ascii=False)
            db.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))

    def claim_window(self, surface: str, hwnd: int) -> None:
        """Remember a window this surface just opened. Windows reuses handles, so older claims on it are void."""
        with self._db(write=True) as db:
            db.execute("DELETE FROM kv WHERE k LIKE 'hwnd:%' AND v=?", (str(hwnd),))
            db.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (f"hwnd:{surface}", str(hwnd)))


def clash(a: dict, b: dict) -> bool:
    """May two tasks change the same file? Not if both only propose, or if what they may write is apart for certain."""
    if not overlap(a["dir"], b["dir"]) or not (a["options"].get("apply", True) or b["options"].get("apply", True)):
        return False
    return not (_reach(a) and _reach(b)) or any(_meet(x, y) for x in _reach(a) for y in _reach(b))


def _reach(task: dict) -> list[tuple[str, bool]]:
    """What a task may write, as absolute paths: (the part before the first wildcard, is there a wildcard). Empty: anything."""
    out = []
    for pattern in task["options"].get("allow") or []:
        pattern = pattern.strip().replace("\\", "/")
        while pattern.startswith("./"):
            pattern = pattern[2:]
        if not pattern or pattern == ".":
            return []
        fixed = re.split(r"[*?]", pattern)[0]
        out.append((f"{task['dir']}/{fixed if fixed != pattern else pattern.rstrip('/')}".replace("\\", "/").lower(), fixed != pattern))
    return out


def _meet(x: tuple[str, bool], y: tuple[str, bool]) -> bool:
    """Can there be a file under both? A path without a wildcard is a file, or a folder with all that is in it."""
    return any(a[0] == b[0] or b[0].startswith(a[0] if a[1] else a[0] + "/") for a, b in ((x, y), (y, x)))


def overlap(a: str, b: str) -> bool:
    a, b = (os.path.normcase(os.path.normpath(x)) for x in (a, b))
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)
