"""Task state shared by every caller on this computer (SQLite, one file).

One row per task. A worker owns a task through a lease: a random token plus a heartbeat. If the
heartbeat stops, the next `status` or `wait` starts a new worker that picks the task up where it was.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from pathlib import Path

from .errors import LeaseLost

STATE_DIR = Path(os.environ.get("GEMINIDOCK_STATE_DIR") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "geminidock").absolute()
LEASE_SECONDS = 45.0
QUEUED, RUNNING, NEEDS_HUMAN = "queued", "running", "needs_human"
ACTIVE = (QUEUED, RUNNING, NEEDS_HUMAN)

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

    def claim_slot(self, task_id: str, owner: str, limit: int) -> str:
        """Move queued -> running when it is this task's turn. Returns '' on success, else what it waits for."""
        now = time.time()
        with self._db(write=True) as db:
            me = self._task(db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone())
            if me["owner"] != owner:
                raise LeaseLost(task_id)
            if me["state"] != QUEUED:
                return ""
            alive = [self._task(r) for r in db.execute(
                "SELECT * FROM tasks WHERE state IN ('queued','running','needs_human') AND task_id<>? AND heartbeat>?", (task_id, now - LEASE_SECONDS))]
            busy = [t for t in alive if t["state"] != QUEUED]
            same_dir = next((t for t in busy if _overlap(t["dir"], me["dir"])), None)
            if same_dir:
                return f"任务 {same_dir['task_id']} 正在改同一个目录"
            if sum(t["surface"] == me["surface"] for t in busy) >= limit:
                return f"{me['surface']} 已有 {limit} 个任务在跑"
            ahead = [t for t in alive if t["state"] == QUEUED and t["surface"] == me["surface"] and (t["created"], t["task_id"]) < (me["created"], task_id)
                     and not any(_overlap(t["dir"], b["dir"]) for b in busy)]
            if ahead:
                return f"前面还有 {len(ahead)} 个任务"
            db.execute("UPDATE tasks SET state=?, started=CASE WHEN started=0 THEN ? ELSE started END WHERE task_id=?", (RUNNING, now, task_id))
            return ""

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

    def claim_window(self, surface: str, hwnd: int) -> None:
        """Remember a window this surface just opened. Windows reuses handles, so older claims on it are void."""
        with self._db(write=True) as db:
            db.execute("DELETE FROM kv WHERE k LIKE 'hwnd:%' AND v=?", (str(hwnd),))
            db.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (f"hwnd:{surface}", str(hwnd)))


def _overlap(a: str, b: str) -> bool:
    a, b = (os.path.normcase(os.path.normpath(x)) for x in (a, b))
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)
