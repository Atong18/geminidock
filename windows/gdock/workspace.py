"""Everything that touches the project folder: packing files for Gemini, applying its changes, running checks."""

from __future__ import annotations

import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .errors import GdockError, LeaseLost
from .protocol import Answer, file_block

TASK_ROOT = ".gemini-task"
DESK_ROOT = "geminidock-work"  # in a folder connected to Gemini: working copies of projects that are not in one
MAX_FILE_BYTES = 200_000
MAX_TREE_LINES = 400
MAX_KEPT_BYTES = 20_000_000  # larger files are only watched, not copied, before Gemini edits a project itself
MAX_LENT_BYTES = 300_000_000  # of a project in a working copy
CREATE_NO_WINDOW = 0x08000000
_JUNK_DIRS = {".git", TASK_ROOT, DESK_ROOT, "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
_SKIP_DIRS = _JUNK_DIRS | {"dist", "build", "target", ".idea", ".vs"}
_SECRET = re.compile(r"(^|/)(\.env(\..*)?|\.netrc|\.npmrc|\.pypirc|id_(rsa|dsa|ecdsa|ed25519)[^/]*|[^/]*\.(pem|key|p12|pfx|kdbx|ppk)|credentials(\.json)?|secrets?\.(json|ya?ml|toml|env))$", re.I)
# Names Windows treats specially, and characters it does not allow.
_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]|[. ]$|^(con|prn|aux|nul|com\d|lpt\d)(\.|$)', re.I)
# Secrets that a check may print. Its output goes back to Gemini.
_SECRET_VARIABLE = re.compile(r"TOKEN|SECRET|PASSW|API_?KEY|CREDENTIAL|_PAT$|_KEY$", re.I)
_SECRET_TEXT = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[\w-]{20,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|xox[abpr]-[\w-]{10,})"
                          r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)


def glob_regex(pattern: str) -> re.Pattern:
    """Gitignore-like glob: ** spans folders, a bare folder name covers everything below it."""
    pattern = pattern.strip().replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    if pattern in ("", ".", "*", "**"):
        return re.compile(r".*\Z", re.S)
    folder = pattern.endswith("/")
    pattern = pattern.rstrip("/")
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + r"(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + r".*", i + 2
        elif pattern[i] == "*":
            out, i = out + r"[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + r"[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + (r"/.*" if folder else r"(?:/.*)?") + r"\Z", re.I | re.S)


def matches(rel: str, patterns: list[str]) -> bool:
    return any(glob_regex(p).match(rel) for p in patterns)


def redact(text: str) -> str:
    for name, value in os.environ.items():
        if len(value) >= 8 and _SECRET_VARIABLE.search(name):
            text = text.replace(value, f"<{name}>")
    return _SECRET_TEXT.sub("<secret>", text)


def write_file(path: Path, data: bytes | None, over: tuple = ()) -> None:
    """Replace a file in one step, or delete it (None). Waits a moment for editors and scanners that hold it open.

    With `over`, only if the file still has one of those contents; whoever held it open may have saved it.
    """
    for attempt in range(6):
        tmp = ""
        try:
            if over:
                now = read_file(path)
                if now == data:
                    return
                if now not in over:
                    raise GdockError("这个文件被别的程序改动了")
            if data is None:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".gdock-", dir=path.parent)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.2)
        finally:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)


def read_file(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


@dataclass
class Applied:
    changed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class Workspace:
    def __init__(self, root: Path, task_dir: Path, allow: list[str] | None = None, copy: bool = False):
        self.root = Path(os.path.realpath(root))
        self.copy = copy  # a working copy, see `lend`: every file in it counts, whatever git thinks
        self.task_dir = task_dir
        self.allow = [a for a in (allow or []) if a.strip()]

    # ---- paths -------------------------------------------------------------------------

    def resolve(self, rel: str, *, write: bool) -> tuple[str, Path]:
        """Map a path written by Gemini to a real file, or raise ValueError with the reason.

        The result is the real location with the spelling used on disk, so two names for one file (other
        letter case, a link) always give the same path, and the scope applies to where the file really is.
        """
        clean = rel.strip().replace("\\", "/")
        while clean.startswith("./"):
            clean = clean[2:]
        parts = clean.split("/")
        if any(not p or _BAD_NAME.search(p) for p in parts):  # also catches "..", absolute paths and "a.txt:stream"
            raise ValueError("use a relative path inside the project")
        real = Path(os.path.realpath(self.root.joinpath(*parts)))
        if self.root not in real.parents:
            raise ValueError("the path leaves the project folder")
        inner = real.relative_to(self.root).as_posix()
        folders = inner.lower().split("/")
        if ".git" in folders or folders[0] == TASK_ROOT:
            raise ValueError("this folder is off limits")
        if _SECRET.search(clean) or _SECRET.search(inner):
            raise ValueError("credential files are never read or written")
        if write and self.allow and not matches(inner, self.allow):
            raise ValueError(f"outside the allowed scope ({', '.join(self.allow)})")
        return inner, real

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        # Never the inherited input: inside the MCP server that is the host's pipe, which our main thread is reading.
        # A child that touches it hangs until the host sends its next message, often only when it gives up waiting.
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, stdin=subprocess.DEVNULL, timeout=15, creationflags=CREATE_NO_WINDOW)

    def all_files(self) -> list[str]:
        try:
            # A project in a folder that the repository around it ignores (tmp/, say) has no files as far as git is concerned.
            if not self.copy and ((self.root / ".git").exists() or self._git("check-ignore", "-q", ".").returncode != 0):
                out = self._git("ls-files", "-co", "--exclude-standard", "-z")
                if out.returncode == 0:
                    names = [n for n in out.stdout.decode("utf-8", "replace").split("\0") if n]
                    return sorted(n for n in names if not n.startswith((TASK_ROOT + "/", DESK_ROOT + "/")) and (self.root / n).is_file())
        except (OSError, subprocess.TimeoutExpired):
            pass
        found, skip = [], _JUNK_DIRS if self.copy else _SKIP_DIRS
        for base, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in skip]
            found += [Path(base, f).relative_to(self.root).as_posix() for f in files]
            if len(found) > 20_000 and not self.copy:
                break
        return sorted(found)

    # ---- reading -----------------------------------------------------------------------

    def describe(self) -> str:
        files = self.all_files()
        tree = files[:MAX_TREE_LINES]
        more = f"\n... and {len(files) - len(tree)} more files" if len(files) > len(tree) else ""
        return f"Folder name: {self.root.name}\nFiles:\n````text\n" + "\n".join(tree) + more + "\n````"

    def pack(self, patterns: list[str], budget: int) -> tuple[str, list[str], list[str]]:
        """Return (text to send, files included, notes about anything left out)."""
        wanted: list[str] = []
        notes: list[str] = []
        listing: list[str] | None = None
        for pat in patterns:
            pat = pat.strip()
            if not pat:
                continue
            if not any(c in pat for c in "*?") and (self.root / pat).is_file():
                hits = [pat.replace("\\", "/")]
            else:
                listing = listing if listing is not None else self.all_files()
                rx = glob_regex(pat)
                hits = [f for f in listing if rx.match(f)]
            if not hits:
                notes.append(f"{pat}: no such file")
            wanted += [h for h in hits if h not in wanted]
        blocks, included, used = [], [], 0
        for rel in wanted:
            try:
                rel, path = self.resolve(rel, write=False)
            except ValueError as exc:
                notes.append(f"{rel}: not sent, {exc}")
                continue
            if rel in included:
                continue
            data = path.read_bytes() if path.is_file() else b""
            if len(data) > MAX_FILE_BYTES or b"\0" in data[:8192]:
                notes.append(f"{rel}: not sent, {'binary file' if b'%c' % 0 in data[:8192] else 'file is too large'}")
                continue
            block = file_block(rel, data.decode("utf-8-sig", "replace").replace("\r\n", "\n"))
            if used + len(block) > budget:
                notes.append(f"{rel}: not sent yet, the message is full; ask for it with @@need")
                continue
            blocks.append(block)
            included.append(rel)
            used += len(block)
        return "\n\n".join(blocks), included, notes

    # ---- writing -----------------------------------------------------------------------

    def apply(self, ans: Answer, round_no: int, still_ours: Callable[[], object] = lambda: None) -> Applied:
        """Apply the answer of one round. Either every change lands or none does.

        The whole change is written to the task folder first. A repeated call, also after a crash, finishes
        that plan or returns its recorded outcome; it never applies an edit to a file that already has it.
        `still_ours` runs before each file and raises LeaseLost if another worker took over; the plan stays for that one.
        """
        record, stage = self.task_dir / f"round-{round_no}.applied.json", self.task_dir / f"round-{round_no}.stage"
        if record.exists():
            return Applied(*json.loads(record.read_text("utf-8")))
        result = Applied()
        if not (stage / "plan.json").exists():
            planned, result.errors = self._plan(ans)
            if not result.errors:
                self._stage(stage, planned)
        if not result.errors:
            result.changed = self._commit(stage, still_ours)
        write_file(record, json.dumps([result.changed, result.errors], ensure_ascii=False).encode("utf-8"))
        shutil.rmtree(stage, ignore_errors=True)
        return result

    def _plan(self, ans: Answer) -> tuple[dict[str, tuple[bytes | None, bytes | None]], list[str]]:
        """(old, new) content of every file the answer touches, None for "no file", and what is wrong with the answer."""
        planned: dict[str, tuple[bytes | None, bytes | None]] = {}
        errors: list[str] = []
        names: dict[str, str] = {}  # a file that does not exist yet has no spelling on disk to go by

        def locate(raw: str) -> tuple[str, bytes | None]:
            rel, path = self.resolve(raw, write=True)
            rel = names.setdefault(rel.lower(), rel)
            if rel not in planned:
                old = read_file(path)
                planned[rel] = (old, old)
            return rel, planned[rel][1]

        def put(rel: str, new: bytes | None) -> None:
            planned[rel] = (planned[rel][0], new)

        for raw, body in ans.files.items():
            try:
                rel, old = locate(raw)
                put(rel, _encode(body, old))
            except ValueError as exc:
                errors.append(f"{raw}: {exc}")
        for edit in ans.edits:
            try:
                rel, old = locate(edit.path)
                if old is None:
                    raise ValueError("the file does not exist; send it with @@file")
                text = old.decode("utf-8-sig").replace("\r\n", "\n")
                for n, (search, replace) in enumerate(edit.pairs, 1):
                    text = _replace_once(text, search, replace, n)
                put(rel, _encode(text, old))
            except UnicodeDecodeError:
                errors.append(f"{edit.path}: not a UTF-8 text file")
            except ValueError as exc:
                errors.append(f"{edit.path}: {exc}")
        for raw in ans.deletes:
            try:
                rel, old = locate(raw)
                if old is None:
                    raise ValueError("the file does not exist")
                if os.path.islink(self.root / raw.strip()):
                    raise ValueError("this is a link, it cannot be deleted")
                put(rel, None)
            except ValueError as exc:
                errors.append(f"{raw}: {exc}")
        return planned, errors

    def _stage(self, stage: Path, planned: dict[str, tuple[bytes | None, bytes | None]]) -> None:
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        plan = []
        for rel, (old, new) in planned.items():
            if new == old:
                continue
            for kind, data in (("old", old), ("new", new)):
                if data is not None:
                    (stage / f"{len(plan)}.{kind}").write_bytes(data)
            plan.append({"path": rel, "first": not self._has_backup(rel)})
        write_file(stage / "plan.json", json.dumps(plan, ensure_ascii=False).encode("utf-8"))

    def _read_plan(self, stage: Path) -> list[tuple[str, bytes | None, bytes | None, bool]]:
        """(path, old content, new content, is this the task's first change to it)"""
        plan = json.loads((stage / "plan.json").read_text("utf-8"))
        return [(c["path"], read_file(stage / f"{n}.old"), read_file(stage / f"{n}.new"), c["first"]) for n, c in enumerate(plan)]

    @staticmethod
    def _begun(stage: Path) -> int:
        """How many files of the plan were started, in any attempt."""
        return int(read_file(stage / "begun") or b"0")

    def _commit(self, stage: Path, still_ours: Callable[[], object]) -> list[str]:
        plan, rel = self._read_plan(stage), ""
        try:
            for rel, old, _, first in plan:
                if first:
                    self._backup(rel, old)
            for n, (rel, old, new, _) in enumerate(plan, 1):
                still_ours()
                if n > self._begun(stage):  # undoing must not touch files we never got to
                    write_file(stage / "begun", str(n).encode())
                write_file(self.root / rel, new, over=(old, new))
        except LeaseLost:
            raise
        except (OSError, GdockError) as exc:
            left = self._roll_back(stage)
            raise GdockError(f"写入 {rel} 失败：{exc}。" + (f"这些文件没有恢复，请检查：{'、'.join(left)}" if left else "本轮改动已全部撤回")) from exc
        return [rel for rel, *_ in plan]

    def _roll_back(self, stage: Path) -> list[str]:
        """Undo a round, whoever wrote it. Files that cannot be restored are returned and keep their backup."""
        left = []
        begun = self._begun(stage)
        for n, (rel, old, new, first) in enumerate(self._read_plan(stage), 1):
            try:
                if n <= begun:
                    write_file(self.root / rel, old, over=(old, new))
            except (OSError, GdockError):  # in use, or changed by someone else since
                left.append(rel)
                continue
            if first:
                self._forget(rel)
        if not left:
            shutil.rmtree(stage, ignore_errors=True)
        return left

    def abandon(self) -> list[str]:
        """The task ends here: undo a round that was only half written. Returns the files where that failed.

        No plan outlives this, or it could undo what a later round writes.
        """
        left = []
        for stage in self.task_dir.glob("round-*.stage"):
            if (stage / "plan.json").exists() and not stage.with_suffix(".applied.json").exists():
                left += self._roll_back(stage)
            shutil.rmtree(stage, ignore_errors=True)
        return left

    def _absent(self) -> list[str]:
        path = self.task_dir / "backup-absent.txt"
        return [ln for ln in path.read_text("utf-8").splitlines() if ln] if path.exists() else []

    def _has_backup(self, rel: str) -> bool:
        return (self.task_dir / "backup" / rel).exists() or rel in self._absent()

    def _backup(self, rel: str, old: bytes | None) -> None:
        """Keep the content from before the task's first change to this file."""
        if self._has_backup(rel):
            return
        if old is None:
            write_file(self.task_dir / "backup-absent.txt", "".join(f"{r}\n" for r in [*self._absent(), rel]).encode("utf-8"))
        else:
            write_file(self.task_dir / "backup" / rel, old)

    def _forget(self, rel: str) -> None:
        (self.task_dir / "backup" / rel).unlink(missing_ok=True)
        left = [r for r in self._absent() if r != rel]
        write_file(self.task_dir / "backup-absent.txt", "".join(f"{r}\n" for r in left).encode("utf-8") if left else None)

    def touched(self) -> dict[str, bytes | None]:
        """Every file this task changed, with its original content (None: it did not exist)."""
        base = self.task_dir / "backup"
        out: dict[str, bytes | None] = {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()} if base.exists() else {}
        return {**out, **{rel: None for rel in self._absent()}}

    def write_patch(self) -> Path:
        chunks = []
        for rel, old in sorted(self.touched().items()):
            new = read_file(self.root / rel)
            a, b = (_lines(old), _lines(new))
            chunks += list(difflib.unified_diff(a, b, f"a/{rel}" if old is not None else "/dev/null", f"b/{rel}" if new is not None else "/dev/null"))
        out = self.task_dir / "changes.patch"
        out.write_text("".join(chunks), "utf-8", newline="\n")
        return out

    def revert(self) -> list[str]:
        restored = []
        for rel, old in self.touched().items():
            write_file(self.root / rel, old)
            restored.append(rel)
        shutil.rmtree(self.task_dir / "backup", ignore_errors=True)
        (self.task_dir / "backup-absent.txt").unlink(missing_ok=True)
        return sorted(restored)

    # ---- when Gemini edits the project itself ------------------------------------------

    def snapshot(self, store: Path) -> None:
        """Remember every file as it is now, outside the project: Gemini works in there and would find the copies.

        Called before every message, so what the person changed in between is not taken for Gemini's work.
        """
        files, seen = store / "files", {}
        old = self._seen(store)
        for rel in self.all_files():
            path = self.root / rel
            try:
                stat = path.stat()
                mark = [stat.st_size, stat.st_mtime_ns]
                if stat.st_size <= MAX_KEPT_BYTES and (old.get(rel) != mark or not (files / rel).exists()):
                    (files / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, files / rel)
            except OSError:  # gone or locked in this very moment
                continue
            seen[rel] = mark
        for rel in set(old) - set(seen):
            (files / rel).unlink(missing_ok=True)
        store.mkdir(parents=True, exist_ok=True)
        write_file(store / "seen.json", json.dumps(seen, ensure_ascii=False).encode("utf-8"))

    @staticmethod
    def _seen(store: Path) -> dict[str, list[int]]:
        return json.loads(read_file(store / "seen.json") or b"{}")

    def collect(self, store: Path) -> tuple[list[str], list[str]]:
        """What changed since the snapshot: (files inside the allowed scope, files outside of it).

        The first kind gets a backup and can be reverted. The second is only reported: it may just as well be
        the person who changed those.
        """
        changed, outside = [], []
        for rel, before, known in self._compare(store):
            if (self.allow and not matches(rel, self.allow)) or not known:
                outside.append(rel)
                continue
            self._backup(rel, before)
            changed.append(rel)
        return changed, outside

    def _compare(self, store: Path) -> list[tuple[str, bytes | None, bool]]:
        """(path, content at the snapshot or None if there was no such file, is that content known) of what is different now."""
        old, now, out = self._seen(store), {}, []
        for rel in self.all_files():
            with contextlib.suppress(OSError):
                stat = (self.root / rel).stat()
                now[rel] = [stat.st_size, stat.st_mtime_ns]
        for rel in sorted(old.keys() | now.keys()):
            if old.get(rel) == now.get(rel):
                continue
            before = read_file(store / "files" / rel) if rel in old else None
            if rel in old and rel in now and before is not None and before == read_file(self.root / rel):
                continue  # saved again without a change
            out.append((rel, before, rel not in old or before is not None))
        return out

    # ---- when Gemini works on a copy of the project ------------------------------------

    def lend(self, desk: Path, store: Path, first: list[str]) -> list[str]:
        """Bring the working copy up to date with the project. Returns the files that are not in it.

        Those that the task names (`first`) or may change go in before the rest, should the project be too large.
        """
        note = store / "lent.json"
        old, lent, left, used, sizes = json.loads(read_file(note) or b"{}"), {}, [], 0, {}
        for rel in self.all_files():
            with contextlib.suppress(OSError):
                stat = (self.root / rel).stat()
                sizes[rel] = [stat.st_size, stat.st_mtime_ns]
        named = [*first, *self.allow]
        for rel in sorted(sizes, key=lambda r: (not matches(r, named), sizes[r][0])):
            mark, target = sizes[rel], desk / rel
            if mark[0] > MAX_KEPT_BYTES or used + mark[0] > MAX_LENT_BYTES:
                left.append(rel)
                continue
            if old.get(rel) != mark or not target.is_file():
                try:
                    _, real = self.resolve(rel, write=False)  # no credentials, nothing from outside the project
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(real, target)
                except (ValueError, OSError):
                    left.append(rel)
                    continue
            lent[rel], used = mark, used + mark[0]
        for rel in set(old) - set(lent):
            (desk / rel).unlink(missing_ok=True)
        store.mkdir(parents=True, exist_ok=True)
        write_file(note, json.dumps(lent, ensure_ascii=False).encode("utf-8"))
        return sorted(left)

    def take_back(self, desk: Path, store: Path, still_ours: Callable[[], object] = lambda: None, apply: bool = True) -> tuple[list[str], list[tuple[str, str]]]:
        """Bring what Gemini changed in the working copy into the project: (files changed, (file, why not) for the others).

        A file that somebody else changed in the project meanwhile stays as it is. Whatever does not go into the
        project is kept in the task's folder, under `left-out`. Doing this again after a crash finishes the job.
        """
        copy, changed, left = Workspace(desk, self.task_dir, copy=True), [], []
        for rel, before, known in copy._compare(store):
            new = why = None
            try:
                new = read_file(copy.resolve(rel, write=False)[1])
                inner, path = self.resolve(rel, write=False)
                if not apply:
                    why = "说好只出方案"
                elif self.allow and not matches(inner, self.allow):
                    why = "不在允许修改的范围内"
                elif not known or read_file(path) not in (before, new):
                    why = "项目里的这个文件在这期间被改过"
            except ValueError:
                why = "密钥类文件，或者不是项目里能写的位置"
            if why is None:
                still_ours()
                if read_file(path) != new:
                    self._backup(inner, before)
                    write_file(path, new, over=(before, new))
                changed.append(inner)
                continue
            left.append((rel, why))
            if new is not None:
                write_file(self.task_dir / "left-out" / rel, new)
        return changed, left

    # ---- checks ------------------------------------------------------------------------

    def run_check(self, command: str, timeout: float, stopped: Callable[[], object] = lambda: False) -> tuple[bool, str]:
        """Run one acceptance command given by the caller (never by Gemini) in the project folder."""
        # Output goes to a file, not a pipe: a program the command leaves running would keep a pipe open forever.
        fd, log = tempfile.mkstemp(prefix="check-", suffix=".log", dir=self.task_dir)
        end, why = time.monotonic() + timeout, ""
        try:
            with os.fdopen(fd, "wb") as out:
                proc = subprocess.Popen(command, cwd=self.root, shell=True, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
                                        env={**os.environ, "PYTHONIOENCODING": "utf-8",
                                             "PYTHONDONTWRITEBYTECODE": "1"})  # a quick rewrite can otherwise run stale bytecode
        except OSError as exc:
            return False, f"could not start: {exc}"
        try:
            while proc.poll() is None and not why:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(0.5)
                if proc.poll() is None:
                    why = "cancelled" if stopped() else f"stopped after {timeout:.0f}s" if time.monotonic() >= end else ""
        finally:
            if proc.poll() is None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=15)
                    proc.wait(10)
        with open(log, "rb") as fh:
            fh.seek(max(0, os.path.getsize(log) - 1_000_000))
            text = _tail(fh.read())
        with contextlib.suppress(OSError):
            os.unlink(log)
        return not why and proc.returncode == 0, f"{text}\n({why or f'exit code {proc.returncode}'})"


def _tail(raw: bytes, limit: int = 6000) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("mbcs" if os.name == "nt" else "latin-1", "replace")
    text = redact(text.replace("\r\n", "\n")).strip()
    return text if len(text) <= limit else "... (start cut)\n" + text[-limit:]


def _lines(data: bytes | None) -> list[str]:
    if data is None:
        return []
    lines = data.decode("utf-8", "replace").replace("\r\n", "\n").splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file\n"
    return lines


def _encode(text: str, old: bytes | None) -> bytes:
    """Keep the file's BOM and line endings."""
    if old is not None and b"\r\n" in old:
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    return b"\xef\xbb\xbf" + data if old is not None and old.startswith(b"\xef\xbb\xbf") else data


def _replace_loosely(text: str, search: str, replace: str) -> str | None:
    """Accept a SEARCH that differs only in blank lines or trailing spaces, if it fits exactly one place."""
    lines = text.split("\n")
    want = [ln.rstrip() for ln in search.split("\n") if ln.strip()]
    real = [(i, ln.rstrip()) for i, ln in enumerate(lines) if ln.strip()]
    hits = [k for k in range(len(real) - len(want) + 1) if [ln for _, ln in real[k:k + len(want)]] == want]
    if len(hits) != 1:
        return None
    first, last = real[hits[0]][0], real[hits[0] + len(want) - 1][0]
    return "\n".join(lines[:first] + (replace.strip("\n").split("\n") if replace.strip("\n") else []) + lines[last + 1:])


def _replace_once(text: str, search: str, replace: str, n: int) -> str:
    if not search.strip():
        raise ValueError(f"SEARCH #{n} is empty")
    # Match whole lines only, so a fragment can never hit the middle of another line.
    hay, needle = "\n" + text + ("" if text.endswith("\n") else "\n"), "\n" + search + "\n"
    count, start = 0, hay.find(needle)
    first = start
    while start != -1:
        count += 1
        start = hay.find(needle, start + 1)
    if count == 0:
        loose = _replace_loosely(text, search, replace)
        if loose is not None:
            return loose
        raise ValueError(f"SEARCH #{n} was not found; copy the current lines exactly: {search.splitlines()[0][:80]!r}")
    if count > 1:
        raise ValueError(f"SEARCH #{n} matches {count} places; include more surrounding lines: {search.splitlines()[0][:80]!r}")
    body = "\n" + replace + "\n" if replace else "\n"
    out = (hay[:first] + body + hay[first + len(needle):])[1:]
    return out if text.endswith("\n") or not out.endswith("\n") else out[:-1]
