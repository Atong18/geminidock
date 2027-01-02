"""The worker: takes one task from the queue to a finished result and survives restarts.

send -> wait -> process, repeated once per round. Each step is recorded before and after it runs, so
a new worker can continue a task without sending a message twice or applying a change twice.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import accounts, folders, tools
from .errors import AccountChanged, GdockError, LeaseLost, NeedsHuman, NoAnswer, NoModel, ScreenLocked, SendUncertain, UnsupportedLayout, UserBusy, WindowBusy, WindowStuck, WindowUnavailable
from . import gemini
from .gemini import Driver
from .protocol import Answer, copy_note, folder_file, folder_message, next_message, parse_answer, report_status, whose
from .store import ACTIVE, AUTO, NEEDS_HUMAN, NO_ACCOUNT, QUEUED, RUNNING, STATE_DIR, Store, nothing_sent, open_choice, overlap
from .workspace import DESK_ROOT, TASK_ROOT, Workspace, matches, read_file, write_file

LAUNCHER = Path(__file__).resolve().parent.parent / "geminidock.py"

LOOK_EVERY = 60.0  # seconds between looks at a conversation while other tasks share the window; the report in the folder needs none
PROMPT_BUDGET = int(os.environ.get("GEMINIDOCK_PROMPT_CHARS", "100000"))
CHECK_TIMEOUT = 900.0
MAX_REVISIONS = 3  # answers sent back because a change did not apply or a check failed
MAX_NEEDS = 5  # rounds of "please send me these files"
MAX_NUDGES = 5  # answers that stopped without the DONE line
IDLE_POLLS = 5  # quiet polls before an answer counts as stopped
MAX_WINDOW_FAILURES = 6
MAX_WINDOW_FAILURES_AUTO = 3  # before a task that may go to any account tries the next one
MAX_RESPAWNS = 5
HUMAN_WAIT = 2 * 3600.0
LOOK_AGAIN = 30.0  # seconds between looks at who is signed in to the desktop app, while no account may take the task
STALL = 180.0  # seconds without any sign of Gemini after a message before the page is loaded anew; doubles every time
QUIET = 1800.0  # the same once Gemini has begun: it may think for long without showing anything
FOREVER = 10 * 365 * 86400.0  # the time limit of a task without one
OUTAGE_WAITS = (1, 2, 5, 10, 20, 30)  # minutes before Gemini is asked again after it said that it cannot answer right now
# As seen on 31 December 2026: "Gemini can't respond right now. Try again later."
_OUTAGE = re.compile(r"(?:can.t|cannot|unable to) respond right now|\btry again later\W*$|(?:暂时|现在|目前)(?:无法|不能)(?:回答|回复|响应)|(?:請|请)?稍[后後](?:再试|重试|再試|重試)\W*$", re.I)
# All that Gemini says when its own side fails, as seen on 28 December 2026.
_ERROR_ANSWER = re.compile(r"\b(?:encounter(?:ed|ing) an error|something went wrong)\b|(?:遇到|出现|发生|遇到了|出现了|发生了)(?:一个|一些|点)?(?:错误|问题)|出了(?:点|些)?(?:错|问题)|出错了|發生錯誤|出了點問題", re.I)
# Its stock phrases for "not me", which on 28 December 2026 it now and then gave to a harmless task and did it when asked again.
_REFUSAL = re.compile(r"我?只是(?:一个|个)?(?:大型)?语言模型|\b(?:just|only|as) an? (?:\w+ )?language model\b", re.I)
# The card on which it asks for more than the connected folder, as seen on 29 December 2026. Nobody but the person may agree to that.
_ASKS_LEAVE = re.compile(r"要?允许 Gemini .{2,120}吗？|\bAllow Gemini to .{2,160}\?", re.S)
MAX_REFUSALS = 2  # how often a refused task is explained once more
LABELS = {"pass": "通过", "fail": "失败", "known": "没有新增失败，这些在任务开始前就失败"}


_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR) (\S+)|^(?:FAIL|ERROR): (.+?)\s*$", re.M)  # pytest's summary, unittest's headers


def failing_tests(output: str) -> set[str]:
    return {a or b for a, b in _FAILED_TEST.findall(output)}


def test_name(test_id: str) -> str:
    """`tests/x.py::Cls::test_a` and `test_a (x.Cls.test_a)` both give `test_a`."""
    return test_id.split("::")[-1].split(" ")[0]


def online() -> bool:
    """Is there a way to Google at all? Goes through the proxy of Windows, as Gemini does."""
    try:
        urllib.request.urlopen("https://www.gstatic.com/generate_204", timeout=5).close()
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False
    return True


def in_folder(task: dict) -> bool:
    """Does Gemini edit the project itself, in a folder that is connected to the desktop app?"""
    return task["options"].get("via") == "folder"


def before(task_id: str) -> Path:
    """Where the project's files are kept as they were before Gemini's last round."""
    return STATE_DIR / "before" / task_id


def desk(task: dict) -> Path | None:
    """The working copy that Gemini edits if the project is in no connected folder, else None."""
    return Path(task["options"]["desk"]) if task["options"].get("desk") else None


def settle(ws: Workspace, task: dict, still_ours=lambda: None) -> tuple[list[str], list[str]]:
    """Note what Gemini changed in this round, so that it can be shown and reverted: (files changed, what else to report).

    From a working copy the changes are brought into the project here, once per round. What comes later in the
    project, such as a check that formats the files, is then not taken for somebody else's change.
    """
    store, copy = before(task["task_id"]), desk(task)
    if not (store / "seen.json").exists():
        return [], []
    if copy is None:
        changed, others = ws.collect(store)
    else:
        record, box = ws.task_dir / f"round-{task['round']}.back.json", copy / TASK_ROOT / task["task_id"]
        if record.exists():
            return tuple(json.loads(record.read_text("utf-8")))
        if not (box / "brief.md").is_file():  # the copy is gone, which does not mean that Gemini deleted the project
            return [], []
        for path in box.glob("report-*.md"):
            write_file(ws.task_dir / path.name, path.read_bytes())
        changed, left = ws.take_back(copy, store, still_ours, task["options"].get("apply", True))
        others = [f"{rel}：{why}" for rel, why in left]
        write_file(record, json.dumps([changed, others], ensure_ascii=False).encode("utf-8"))
        for rel, _ in left:
            if (ws.root / rel).is_file():  # the next round starts from the project's own version again
                with contextlib.suppress(OSError):
                    (copy / rel).unlink(missing_ok=True)
    if changed:
        ws.write_patch()
    return changed, others


def clear(task: dict) -> None:
    """Forget the state of the project before the last round, and the working copy."""
    shutil.rmtree(before(task["task_id"]), ignore_errors=True)
    copy = desk(task)
    if copy is None:
        shutil.rmtree(Path(task["task_dir"]) / tools.BOX, ignore_errors=True)
    if copy is not None and copy.parent.name == DESK_ROOT:
        shutil.rmtree(copy / TASK_ROOT, ignore_errors=True)  # first: without it `settle` knows that the rest is no longer complete
        shutil.rmtree(copy, ignore_errors=True)
        if not any(p.name != ".gitignore" for p in copy.parent.glob("*")):
            with contextlib.suppress(OSError):  # another task may be putting its own copy there right now
                (copy.parent / ".gitignore").unlink(missing_ok=True)
                copy.parent.rmdir()


class Finished(Exception):
    def __init__(self, state: str, report: str, error: str = ""):
        self.state, self.report, self.error = state, report, error


class Worker:
    def __init__(self, store: Store, task_id: str, driver: Driver | None = None, pace: float = 1.0, look_after=None):
        self.store = store
        self.id = task_id
        self.owner = uuid.uuid4().hex
        self._relay: tools.Relay | None = None
        self.pace = pace  # tests run faster
        self.look_after = look_after or (lambda: None)  # called now and then so workers revive each other's tasks
        task = store.get(task_id)
        if task is None:
            raise GdockError(f"没有这个任务：{task_id}")
        self.driver = driver or Driver(task["surface"], store)
        self.dir = Path(task["task_dir"])
        self.ws = Workspace(Path(task["dir"]), self.dir, task["options"].get("allow"))
        self._stop = threading.Event()
        self._lost = threading.Event()

    # ---- plumbing ----------------------------------------------------------------------

    def task(self) -> dict:
        if self._lost.is_set():
            raise LeaseLost(self.id)
        return self.store.get(self.id)

    def set(self, **fields) -> None:
        self.store.update(self.id, self.owner, **fields)

    def say(self, text: str) -> None:
        if self.store.get(self.id)["message"] != text:
            self.set(message=text)
            self.store.log(self.id, text)

    def count(self, name: str, reset: bool = False) -> int:
        counters = self.task()["counters"]
        counters[name] = 0 if reset else counters.get(name, 0) + 1
        self.set(counters=counters)
        return counters[name]

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds * self.pace)

    def file(self, round_no: int, kind: str) -> Path:
        return self.dir / f"round-{round_no}.{kind}"

    def prompt(self, task: dict) -> Path:
        """A follow-up names its own file, because several callers may prepare one at the same time."""
        n = task["round"]
        return self.dir / task["options"].get("prompts", {}).get(str(n), f"round-{n}.prompt.md")

    def _beat(self, stop: threading.Event, lost: threading.Event) -> None:
        beats = 0
        while not stop.wait(5):
            beats += 1
            try:
                self.set(heartbeat=time.time())
                if beats % 6 == 0:
                    self.look_after()
            except LeaseLost:
                lost.set()
                return
            except Exception:  # a locked database is retried on the next beat
                pass

    # ---- main loop ---------------------------------------------------------------------

    def run(self) -> str:
        while True:
            if not self.store.take_lease(self.id, self.owner):
                return "not-owner"
            threading.Thread(target=self._beat, args=(self._stop, self._lost), daemon=True).start()
            try:
                return self._run()
            except LeaseLost:
                if self.store.revive(self.id, MAX_RESPAWNS) != "start":
                    return "lease-lost"
                # Nobody took over while we were frozen: line up again like any other interrupted task.
                self.store.log(self.id, "监督进程曾经停顿，重新排队接续")
            finally:
                self._stop.set()
                self._close_relay()
                self.driver.close()
            self.owner, self._stop, self._lost = uuid.uuid4().hex, threading.Event(), threading.Event()

    def _run(self) -> str:
        failures, human_since = 0, 0.0
        try:
            self._wait_turn()
            while True:
                task = self.task()
                if task["cancel"]:
                    self._stop_generation(task)
                    raise Finished("cancelled", "任务已取消。")
                if time.time() > task["deadline"] and not self._overtime(task):
                    self._stop_generation(task)
                    if task["phase"] == "wait" and in_folder(task) and self.report(task["round"]):  # it got there just now
                        self.set(phase="process")
                        continue
                    raise Finished("timeout", "超过时限仍未完成。", "timeout")
                self._serve(task)
                began = time.time()
                try:
                    try:
                        {"send": self._send, "wait": self._wait, "process": self._process}[task["phase"]](task)
                    except (UserBusy, ScreenLocked, WindowUnavailable, NeedsHuman):
                        if not self._delivered(task):
                            raise
                        self.set(phase="process", state=RUNNING)  # the window would only show that Gemini is done, and let us name the conversation
                        failures, human_since = 0, 0.0
                        continue
                    failures = 0
                    if human_since or task["state"] == NEEDS_HUMAN:
                        human_since = 0.0
                        self.set(state=RUNNING)
                        accounts.recovered(self.store, task["surface"])
                        self.say("已恢复，继续执行")
                except UserBusy as exc:
                    accounts.give_way(self.store, task["surface"])
                    if self._move_on(exc):
                        failures, human_since = 0, 0.0
                        continue
                    self.say(str(exc))
                    self.sleep(5)
                    self._extend(began)
                except ScreenLocked as exc:
                    self.say(str(exc))
                    self.sleep(5)
                    self._extend(began)
                except NoAnswer as exc:
                    if self._offline():
                        self._extend(began)
                        continue
                    self._no_answer(exc)
                except AccountChanged as exc:
                    self.say(str(exc))
                    self._line_up(self.task()["options"])
                    failures, human_since = 0, 0.0
                except (NeedsHuman, UnsupportedLayout) as exc:
                    if isinstance(exc, accounts.BLOCKING):
                        accounts.trouble(self.store, task["surface"], exc)
                    if isinstance(exc, accounts.BLOCKING) and self._move_on(exc):
                        failures, human_since = 0, 0.0
                        continue
                    if isinstance(exc, UnsupportedLayout):
                        raise
                    self.say(str(exc))
                    if not human_since:
                        human_since = began
                        self.set(state=NEEDS_HUMAN)
                    if time.time() - human_since > HUMAN_WAIT:
                        raise Finished("failed", str(exc), "needs_human") from exc
                    self.sleep(10)
                    self._extend(began)
                except WindowBusy as exc:  # another task is at it; that is no failure
                    self.say(str(exc))
                    self.sleep(5)
                except WindowUnavailable as exc:
                    if self._locked():  # it was locked in the middle; the next try says so and waits
                        self._extend(began)
                        continue
                    failures += 1
                    if failures >= MAX_WINDOW_FAILURES_AUTO and self._move_on(exc):
                        failures, human_since = 0, 0.0
                        continue
                    self.say(f"{exc}（第 {failures} 次，自动重试）")
                    if failures >= MAX_WINDOW_FAILURES and (task["phase"] == "wait" or self.driver.surface == "app"):
                        # Gemini has its message and goes on without the window, or there is only this one window to send it from.
                        human_since = human_since or began
                        if time.time() - human_since > HUMAN_WAIT:
                            raise Finished("failed", str(exc), exc.code) from exc
                        self.set(state=NEEDS_HUMAN, message=f"看不到 Gemini 里的这段对话，Gemini 可能还在做，没有停它：{exc}" if task["phase"] == "wait" else
                                 f"消息还没有发出，会一直重试：{exc}" + ("。Gemini 桌面端卡住了，在它的窗口里按 F5 重新载入，任务会自动继续" if isinstance(exc, WindowStuck) else ""))
                        self.sleep(30)
                        self._extend(began)
                        continue
                    if failures >= MAX_WINDOW_FAILURES:
                        raise Finished("failed", str(exc), exc.code) from exc
                    if failures == 3 and self.driver.surface != "app":
                        self.driver.dismiss(only_mine=False)
                        self.store.kv_set(f"hwnd:{self.driver.surface}", "")  # open a fresh window
                    self.sleep(5 * failures)
        except Finished as end:
            return self._finish(end)
        except LeaseLost:
            raise
        except Exception as exc:
            return self._finish(Finished("failed", f"{type(exc).__name__}: {exc}", getattr(exc, "code", "internal")))

    def _locked(self) -> bool:
        try:
            return self.driver.locked()
        except GdockError:
            return False

    def _extend(self, began: float) -> None:
        """Time spent waiting for the person does not use up the task's time limit."""
        self.set(deadline=self.task()["deadline"] + (time.time() - began))

    def _delivered(self, task: dict) -> bool:
        """Is the report of the round Gemini works on in the folder, and complete? It is the last thing Gemini writes there."""
        if task["phase"] != "wait" or not in_folder(task) or not self.report(task["round"]):
            return False
        name, copy = f"report-{task['round']}.md", desk(task)
        file = next(f for f in ((copy / TASK_ROOT / self.id / name if copy else self.dir / name), self.dir / name) if f.is_file())
        return time.time() - file.stat().st_mtime > 10 * self.pace

    def _at_work_here(self, task: dict) -> list[str]:
        """Other tasks for which Gemini is changing files in this project right now, or has to change them again."""
        return [t["task_id"] for t in self.store.recent(50, active_only=True) if t["task_id"] != self.id and t["state"] == RUNNING and in_folder(t) and not desk(t)
                and (t["phase"] == "wait" or t["phase"] == "send" and t["round"] > 1) and overlap(t["dir"], task["dir"])]

    def _overtime(self, task: dict) -> bool:
        """The time is up: go on all the same? What has been delivered is still looked at, and Gemini is never cut off while it
        works: on 31 December 2026 one look at which it seemed to pause was enough to stop a task that was nearly done.
        Whether it really stopped is found out in `_wait`."""
        if task["phase"] == "process":
            return True
        c, now = task["counters"], time.time()
        if task["phase"] != "wait":
            return False
        if c.get("idle") or (c.get("seen") or [0])[0] != task["round"]:
            return True  # not sure yet, or nobody has looked
        if now - c["seen_at"] > QUIET:
            return False
        if not c.get("overtime"):
            self.count("overtime")
            self.say("到时限了，但 Gemini 还在做，等它做完")
        return True

    def _keep_off_the_web(self) -> None:
        """The person uses the desktop app only. Whoever named a browser window all the same gets the app."""
        task = self.task()
        if not accounts.app_only(self.store) or not task["surface"].startswith("web"):
            return
        if not nothing_sent(task):
            if task["phase"] != "send" or not task["options"].get("followup"):
                return  # Gemini is at work on it there, so let it finish
            raise Finished("failed", "网页端已经关闭，这段对话在网页端，不能接着做。请重新派一个任务，会用桌面端。", "web_off")
        self.say("网页端已经关闭，改用桌面端")
        self.driver.surface = "app"
        self.set(surface="app")

    def _wait_turn(self) -> None:
        self._keep_off_the_web()
        tick, stuck, looked = time.time(), 0.0, time.time()
        while True:
            task = self.task()
            if task["cancel"]:
                raise Finished("cancelled", "任务在排队时被取消。")
            if task["deadline"]:  # picked up again: keep the time it had left, queueing does not use it up
                now = time.time()
                task["deadline"], tick = task["deadline"] + now - tick, now
                self.set(deadline=task["deadline"])
            names = accounts.surfaces()
            prefs = accounts.view(self.store).prefs
            why = self.store.claim_slot(self.id, self.owner, lambda surface: accounts.slots(prefs, surface), lambda kv: accounts.View(kv, names))  # noqa: B023
            if not why:
                # Always from the row: a worker that lost its lease in between may still point at another window.
                self.driver.surface = surface = self.task()["surface"]
                known = accounts.view(self.store)
                if open_choice(task) and known.managed:
                    plan = known.rows.get(surface, {}).get("plan")
                    self.say(f"分配给 {surface}" + (f"（{plan}）" if plan else ""))
                if not task["deadline"]:
                    self.set(deadline=time.time() + (task["options"]["timeout_min"] * 60 or FOREVER))
                return
            stuck = (stuck or time.time()) if why == NO_ACCOUNT else 0.0
            if stuck and time.time() - stuck > HUMAN_WAIT:
                raise Finished("failed", why, "no_account")
            if why == NO_ACCOUNT and time.time() - looked > LOOK_AGAIN:
                looked = time.time()
                if accounts.look_again(self.store):
                    continue
            self.say(f"排队中：{why}")
            self.sleep(2)

    def _move_on(self, exc: GdockError) -> bool:
        """The account cannot be used, or the person is using its window. If it was chosen for this task and nothing
        was sent yet, line up for another one."""
        task, surface = self.task(), self.driver.surface
        if not (task["options"].get("auto") and nothing_sent(task)):
            return False
        view = accounts.view(self.store)
        others = view.choices(task["mode"], without=surface, models=task["options"].get("models"))
        if not others or isinstance(exc, UserBusy) and all(map(view.yielding, others)):
            return False
        if not isinstance(exc, (*accounts.BLOCKING, UserBusy)):
            accounts.trouble(self.store, surface, exc)
        self.driver.dismiss()
        self.store.log(self.id, f"{surface} 用不了，换一个账号：{exc}")
        self._line_up({**task["options"], "skipped": {**task["options"].get("skipped", {}), surface: str(exc)}})
        return True

    def _no_answer(self, exc: NoAnswer) -> None:
        """Gemini does not react, or only with an error. One more try, then say so and leave the account in peace for a while.

        The task does not go on to another account: if Google holds the account back, passing the same message
        around is what makes it worse.
        """
        task = self.task()
        if self.count("no_answer") == 1:
            if task["conv_id"]:
                self.say(f"{exc}，请它再做一次")
                self._next_round("上次你只回了一句出错。请从头照 brief.md 做一遍。" if in_folder(task) else
                                 "Your last answer was only an error message. Do the task from my first message now, and answer in full in the format described there.")
            else:
                self.say(f"{exc}，换一个新窗口再试")
                self.driver.renew()
                self.count("send_lookups", reset=True)
            return
        self._give_up(task, exc)

    def _give_up(self, task: dict, exc: NoAnswer, tries: int = 2) -> None:
        accounts.trouble(self.store, task["surface"], exc)
        raise Finished("failed", f"{exc}。试了 {tries} 次都这样，可能是网络或代理中断、Gemini 服务出错，也可能是 Google 限制了这个账号。它先休息一小时，不要马上重派；"
                       "可以自己在 Gemini 里发一句话，看能不能正常回答，恢复后在设置菜单里选它并重新检查。", exc.code)

    def _line_up(self, options: dict) -> None:
        clear(self.task())
        options = {k: v for k, v in options.items() if k not in ("via", "inside", "mount", "desk", "prompts")}  # the next account may work differently
        self.set(surface=AUTO, state=QUEUED, account="", options=options)
        self._wait_turn()

    def _confirm_account(self, ui, task: dict) -> None:
        """The account was chosen by what the scan saw, so whoever is signed in now has to be the same one."""
        seen = ui.describe()
        if not seen["account"]:
            raise WindowUnavailable(f"看不到 {task['surface']} 现在登录的是哪个账号")
        if seen["account"] != task["account"]:
            accounts.remember(self.store, task["surface"], ready=True, problem="", **seen)
            raise AccountChanged(f"{task['surface']} 换了登录账号，重新扫描后才会再用它，先换一个")

    # ---- send --------------------------------------------------------------------------

    def _baseline(self, task: dict) -> None:
        """Run the acceptance checks once on the untouched project, so failures that were there before are not blamed on Gemini.

        Gemini is told about them in its first message, and may fix them if that is the task.
        """
        opts = task["options"]
        checks = opts.get("checks") or []
        if not checks or not opts.get("apply", True) or "baseline" in opts or task["round"] != 1 or task["sending"] or task["conv_id"] or self.ws.touched():
            return
        base, folder = {}, in_folder(task)
        for command in checks:
            self.say(f"发送前先在原样的项目上跑一遍验收命令：{command}")
            ok, output = self.ws.run_check(command, CHECK_TIMEOUT, lambda: self.task()["cancel"])
            if self.task()["cancel"]:
                return
            if not ok and self._at_work_here(task):
                continue  # may well be due to files that are half written, so it says nothing
            base[command] = {"ok": ok, "failed": sorted(failing_tests(output))}
        broken = [f"- `{c}`" + (": " + ", ".join(b["failed"][:30]) if b["failed"] else " (fails, no test names found)") for c, b in base.items() if not b["ok"]]
        prompt = self.dir / "brief.md" if folder else self.prompt(task)
        if broken and "# Already failing" not in prompt.read_text("utf-8"):
            write_file(prompt, (prompt.read_text("utf-8") + "\n\n# Already failing before your changes\nThese acceptance checks fail on the project as it is now. "
                                "Unless the task is about them, leave them alone and mention them in the report; only new failures are sent back to you.\n"
                                + "\n".join(broken) + "\n").encode("utf-8"))
        self.set(options={**self.task()["options"], "baseline": base})

    def _use_folder(self, task: dict) -> None:
        """In the desktop app Gemini reads the brief and edits the project itself, so all we type is one sentence."""
        root = Path(task["dir"])
        mount, opts, brief, extra, note = folders.covering(root), task["options"], self.dir / "brief.md", {}, ""
        if mount is None:  # work on a copy where Gemini may work already, rather than ask for one more folder
            mount = folders.roomiest()
            if mount is None:
                raise NeedsHuman("Gemini 桌面端还没有关联任何文件夹。请在 Gemini 桌面端打开 设置 → 任务 → 已关联的文件夹，点「添加文件夹」，选你放项目的文件夹。"
                                 "只用做这一次，不在里面的项目以后也能用。加好后任务自动继续")
            name = re.sub(r"[^\w.-]+", "-", root.name).strip("-. ")[:40] or "project"
            place = mount / DESK_ROOT / f"{name}-{self.id[-6:]}"
            self.say(f"项目不在关联的文件夹里，在 {mount} 里放一份工作副本，做完带回项目")
            self._sweep_desks(place.parent)
            place.mkdir(parents=True, exist_ok=True)
            if any((p / ".git").exists() for p in (mount, *mount.parents)):
                write_file(place.parent / ".gitignore", b"*\n")
            extra = {"desk": str(place)}
            note = copy_note(str(root), self.ws.lend(place, before(self.id), opts.get("files") or []))
        if opts.get("tools") or opts.get("skills"):
            note = (note + "\n\n" if note else "") + tools.note(opts.get("tools") or [], opts.get("skills") or [])
        inside = folders.inside(Path(extra["desk"]) if extra else root, mount)
        text = brief.read_text("utf-8")
        if "## 怎么交付" not in text:
            write_file(brief, folder_file(text, 1, opts.get("apply", True), opts.get("files"), note).encode("utf-8"))
        write_file(self.dir / "round-1.typed.md", folder_message(self.id, 1, inside, title=opts.get("title", ""), mount=mount.name).encode("utf-8"))
        self.set(options={**opts, **extra, "via": "folder", "inside": inside, "mount": mount.name, "prompts": {**opts.get("prompts", {}), "1": "round-1.typed.md"}})

    def _sweep_desks(self, root: Path) -> None:
        """Remove working copies that could not be removed when their task ended, because a file in them was open."""
        for box in root.glob(f"*/{TASK_ROOT}/*"):
            task = self.store.get(box.name)
            if task and task["state"] not in ACTIVE and desk(task) == box.parent.parent:
                clear(task)

    def _tool_box(self, task: dict) -> Path:
        return (desk(task) or self.ws.root) / TASK_ROOT / self.id / tools.BOX

    def _serve(self, task: dict) -> None:
        """Answer what Gemini asks of the tools this task may use, from its first message to the end of the task."""
        if self._relay is None and task["options"].get("tools") and in_folder(task) and task["phase"] == "wait" and self._tool_box(task).is_dir():
            self._relay = tools.Relay(self.store, self._tool_box(task), desk(task) or self.ws.root, self.ws.root, task["options"]["tools"], self.dir / "tool-calls.jsonl")

    def _close_relay(self) -> None:
        relay, self._relay = self._relay, None
        if relay is not None:
            relay.close()

    def _lay_out(self, task: dict) -> None:
        """Right before a message: put everything where Gemini works, and remember how it was."""
        copy, opts = desk(task), task["options"]
        if opts.get("tools") or opts.get("skills"):
            tools.prepare(self.store, self._tool_box(task), opts.get("tools") or [], opts.get("skills") or [])
        if copy is None:
            self.ws.snapshot(before(self.id))
            return
        self.ws.lend(copy, before(self.id), task["options"].get("files") or [])
        for path in [self.dir / "brief.md", *self.dir.glob("round-*.md")]:
            if not re.search(r"\.(prompt|typed)\b", path.name):
                write_file(copy / TASK_ROOT / self.id / path.name, path.read_bytes())
        Workspace(copy, self.dir, copy=True).snapshot(before(self.id))

    def _send(self, task: dict) -> None:
        n = task["round"]
        if task["surface"] == "app" and folders.available() and nothing_sent(task) and not in_folder(task):
            self._use_folder(task)
            task = self.task()
        if (task["options"].get("tools") or task["options"].get("skills")) and not in_folder(task):
            raise Finished("failed", "技能和工具只能在 Gemini 桌面端的任务模式里用，这个任务被分到了别处。请用 surface=app、mode=task 重派。", "no_tools")
        self._baseline(task)
        task = self.task()
        text = self.prompt(task).read_text("utf-8")
        pause = 0.0
        with self.driver.session(lock_timeout=30.0, conv_id=task["conv_id"]) as ui:
            if task["sending"]:
                tries = self.count("send_lookups")
                found = ui.find_round(self.id, n, task["conv_id"], task["account"], search=tries <= 3)
                if found:
                    self._sent(n, found)
                    return
                renewed = task["counters"].get("no_answer")  # it hung on the page, and a fresh one does not know it either
                if tries < 3 and found is None and not renewed:
                    self.say(f"核对第 {n} 轮消息是否已经发出")
                    pause = 4.0
                elif found is None and not renewed:
                    raise NeedsHuman(f"无法确认第 {n} 轮消息是否已经发出。请在 Gemini 里找写着 {self.id} 的消息（第 {n} 轮）并打开那条对话，任务会自动继续；如果确实没有，请先取消任务，再重新派发或追问")
                else:
                    self.say(f"确认第 {n} 轮消息没有发出，重新发送")
                    self.set(sending=0)
            if not pause:
                account, first, names = task["account"], bool(task["options"].get("auto")) and n == 1 and not task["conv_id"], accounts.surfaces()
                allowed = lambda kv: not first or not accounts.View(kv, names).barred(task["surface"])  # noqa: E731
                if not allowed(self.store.kv_all("account")):
                    ui.drop_draft(ui.read(), self.id, n)
                    raise AccountChanged(f"{task['surface']} 已停用，换一个账号")

                def committing() -> None:
                    if not self.store.begin_send(self.id, self.owner, allowed):
                        raise AccountChanged(f"{task['surface']} 刚刚被停用，换一个账号")
                if task["conv_id"]:
                    page = ui.open_conversation(task["conv_id"], account)
                    if page.generating:
                        pause = 3.0
                    elif page.turn(self.id, n):
                        self._sent(n, task["conv_id"])
                        return
                else:
                    if first and accounts.view(self.store).managed and ui.ready().account != account:
                        self._confirm_account(ui, task)
                    mode = "task" if in_folder(task) else task["mode"]  # only there Gemini gets at the folder
                    page = ui.start_conversation(mode)
                    ui.check_account(page, account)
                    if in_folder(task):
                        mount = folders.covering(desk(task) or task["dir"])
                        if mount is None:
                            raise WindowUnavailable("项目的文件夹刚刚被取消关联")
                        ui.attach_folder(mount)
                    account = account or page.account
                    self.set(account=account)
                    accounts.recovered(self.store, task["surface"], task_mode=mode == "task")
            if not pause:
                known = accounts.view(self.store).rows.get(task["surface"], {})
                requested = task["options"].get("models")
                wanted = gemini.MODELS if requested is None else requested
                locked_keys = gemini.model_keys(known.get("locked", []))
                allowed_models = [m for m in wanted if gemini.model_key(m) not in locked_keys]
                if wanted and not allowed_models:
                    raise NoModel(f"{task['surface']} 用不了 {'或'.join(wanted)}，这个账号先不用", list(wanted))
                model, locked = ui.use_model(allowed_models)
                if locked or (model and model != known.get("model")):
                    merged = list(known.get("locked", []))
                    seen = set(locked_keys)
                    for m in locked:
                        k = gemini.model_key(m)
                        if k and k not in seen:
                            merged.append(m)
                            seen.add(k)
                    accounts.remember(self.store, task["surface"], model=model or known.get("model", ""), locked=sorted(merged))
                level = "" if not model or gemini.TOP_LEVEL.search(model) else "，高思考" if ui.high else "，这里没有高思考档"
                self.say(f"正在发送第 {n} 轮" + (f"（{model}{level}）" if model else ""))
                if model and task["options"].get("low") != (not ui.high):
                    self.set(options={**self.task()["options"], "low": not ui.high})
                if in_folder(task):
                    self._lay_out(task)
                self.count("send_lookups", reset=True)
                try:
                    conv_id = ui.send(text, self.id, n, task["conv_id"], account, committing=committing)
                except SendUncertain as exc:
                    self.say(str(exc))
                    return
                self._sent(n, conv_id)
                return
        self.sleep(pause)

    def _sent(self, n: int, conv_id: str) -> None:
        self.set(conv_id=conv_id, sending=0, phase="wait")
        self.count("idle", reset=True)
        self.count("nav_away", reset=True)
        self.say(f"第 {n} 轮已发送，Gemini 处理中")

    # ---- wait --------------------------------------------------------------------------

    def _wait(self, task: dict) -> None:
        n, conv_id, started = task["round"], task["conv_id"], self.prompt(task).stat().st_mtime
        crowded = any(t["surface"] == task["surface"] and t["task_id"] != self.id for t in self.store.recent(50, active_only=True) if t["state"] != QUEUED)
        if in_folder(task) and crowded:  # leave the window to the others, unless there is something to see
            c = task["counters"]
            if not c.get("idle") and (c.get("seen") or [0])[0] == n and time.time() - c.get("looked", 0) < LOOK_EVERY and not self.report(n):
                self.sleep(3)
                return
        pause = 0.0
        checked_ready = False
        with self.driver.session(lock_timeout=30.0, conv_id=conv_id) as ui:
            page = ui.read()
            if page.conv_id != conv_id:
                page = ui.open_conversation(conv_id, task["account"])
            elif page.dialog or page.signed_out or page.consent or page.upsell is not None or page.decline is not None:
                page = ui.ready()
                checked_ready = True
                if page.upsell is not None or page.decline is not None:
                    if ui.in_use():
                        raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
                    raise WindowUnavailable("Gemini 页面上有未关闭的提示，稍后再试")
                if page.conv_id != conv_id:
                    page = ui.open_conversation(conv_id, task["account"])
            if page.turn(self.id, n) is None:
                page = ui.until(lambda p: (p.conv_id == conv_id and p.turn(self.id, n)) or p.dialog or p.signed_out or p.consent or p.upsell is not None or p.decline is not None, 12) or ui.read()
                if page.conv_id != conv_id:
                    pause = 1.0
                elif page.dialog or page.signed_out or page.consent or page.upsell is not None or page.decline is not None:
                    if checked_ready and (page.upsell is not None or page.decline is not None):
                        if ui.in_use():
                            raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
                        raise WindowUnavailable("Gemini 页面上有未关闭的提示，稍后再试")
                    page = ui.ready()
                    if page.upsell is not None or page.decline is not None:
                        if ui.in_use():
                            raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
                        raise WindowUnavailable("Gemini 页面上有未关闭的提示，稍后再试")
                    pause = 1.0
                elif page.turn(self.id, n) is None:
                    if whose(page.draft) == (self.id, n):
                        raise WindowUnavailable(f"对话 {conv_id} 里第 {n} 轮消息仍在输入框里（可能未成功发出）")
                    seen_rounds = [t.round for t in page.turns if t.task_id == self.id]
                    raise WindowUnavailable(f"对话 {conv_id} 里暂时看不到第 {n} 轮消息（可见轮次：{seen_rounds or '无'}，生成中：{page.generating}）")
            if pause:
                pass
            else:
                if page.remote == (self.id, n):
                    self._remote(ui, page)
                    return
                if not page.generating:
                    page = ui.until(lambda p: p.generating or self._is_done(p, n), 1.5) or ui.read()
                if page.conv_id != conv_id:
                    pause = 1.0
                else:
                    turns = [t for t in (page.turn(self.id, k) for k in range(task["counters"].get("span", n), n + 1)) if t]
                    title = task["options"].get("title")
                    if title and not task["options"].get("named") and not page.generating and self._is_done(page, n):  # Gemini has given it a name of its own by now
                        self.set(options={**self.task()["options"], "named": True})  # once; after that the name is the person's
                        ui.rename(page, title)
        if pause:
            if page.conv_id != conv_id:
                away = self.count("nav_away")
                if away >= 5:
                    self.count("nav_away", reset=True)
                    raise WindowUnavailable(f"页面持续离开对话 {conv_id}（当前 {page.url or '无'}），稍后重试")
            self.sleep(pause)
            return
        if crowded:  # only now: a look that failed has to be tried again
            self.set(counters={**self.task()["counters"], "looked": time.time()})
        if task["counters"].get("nav_away"):
            self.count("nav_away", reset=True)
        if in_folder(task) and n == 1 and not task["options"].get("attached"):
            if folders.attached(conv_id):
                self.set(options={**self.task()["options"], "attached": True})
            elif not page.generating and self.count("no_folder") >= 3:
                raise Finished("failed", "消息发出去了，但 Gemini 没有把项目文件夹挂到这段对话上，所以它看不到项目。请在 Gemini 桌面端确认这个文件夹已经关联，然后重派。", "no_folder")
        if not page.generating and self._is_done(page, n):
            if task["counters"].get("no_answer"):
                self.count("no_answer", reset=True)
            write_file(self.file(n, "reply.json"), json.dumps([[t.round, t.segments] for t in turns], ensure_ascii=False).encode("utf-8"))
            self.set(phase="process")
            return
        if page.limit and not page.generating:
            raise Finished("failed", f"Gemini 提示额度或频率受限：{page.limit}", "rate_limited")
        if page.generating:
            c = self.task()["counters"]
            self.set(counters={**c, "idle": 0, "retry_at": 0})
            begun = page.begun or bool(page.turn(self.id, n).segments)
            if begun and c.get("outages"):
                self.count("outages", reset=True)
            why = self._stalled(page, n, begun)
            if why:
                self._refresh(self.task(), why)
                return
        else:
            idle, said = self.count("idle"), page.turn(self.id, n).text().strip()
            if idle >= 2 and _OUTAGE.search(said[-200:]):
                self._outage(said[-80:])
                return
            if idle >= 2 and len(said) < 300 and _ERROR_ANSWER.search(said):
                raise NoAnswer(f"Gemini 只回了一句出错：{said[:80]}")
            if idle >= 2 and len(said) < 300 and _REFUSAL.search(said):
                if self.count("refused") > MAX_REFUSALS:
                    raise Finished("failed", f"Gemini 一直不肯做这件活，回答是：{said}\n换个说法再派，或者改用任务模式（mode=task）。", "refused")
                self.say("Gemini 说它做不了，跟它说明这是一件改代码的活，请它再做一次")
                self._next_round("刚才的回答不对题。这是一件普通的改代码的活，" + ("请从头照 brief.md 做一遍。" if in_folder(task) else
                                 "要求和文件都在这个对话的第一条消息里（有附件就打开附件）。请从头做一遍，按那里说的格式完整回答。"))
                return
            if idle >= 2 and in_folder(task) and _ASKS_LEAVE.search(said[-600:]) and self.count("nudges") <= MAX_NUDGES:
                self.say("Gemini 想要项目以外的权限，没有同意，告诉它文件在哪、接着做")
                where = " 文件夹里的 ".join(x for x in (task["options"].get("mount", ""), task["options"].get("inside", "")) if x) or "已关联的那个文件夹"
                self._next_round(f"你停下来问：\n{said[-600:]}\n\n不用这个权限，也不用搜索电脑。项目就在 {where}，文件夹已经挂在这个对话上，直接打开里面的文件，把剩下的做完。", keep_span=True)
                return
        if not page.generating and idle >= IDLE_POLLS:
            if self._offline():
                return
            if time.time() > self.task()["deadline"]:
                raise Finished("timeout", "超过时限，Gemini 已经停下，没有做完。", "timeout")
            if self.count("nudges") > MAX_NUDGES:
                raise Finished("failed", "Gemini 多次中途停下，没有给出完整结果。", "stalled")
            self.say("Gemini 中途停下了，催它继续")
            if in_folder(task):
                said = page.turn(self.id, n).text().strip()[-1500:]
                self._next_round("你停下了，但还没有写结果文件。从停下的地方接着做，把剩下的做完。" + (f"\n\n你停下前说的是：\n{said}" if said else ""), keep_span=True)
                return
            self._next_round("You stopped before finishing. Continue from where you stopped and complete the task. "
                             "Do not repeat blocks that were already complete; send again in full any block that was cut off.", keep_span=True)
            return
        elapsed = time.time() - started
        self.sleep((3 if elapsed < 60 else 6 if elapsed < 300 else 12) + (3 if crowded else 0))

    def _remote(self, ui, page) -> None:
        """Gemini wants to run code on Google's remote computer, which has network access. Agreed to only if the person
        chose that in the settings, and then for this one conversation."""
        if not accounts.view(self.store).prefs["remote"]:
            ui.flash()
            raise NeedsHuman(f"Gemini 要在能联网的远程电脑上运行代码，等你同意。请在 Gemini 里打开「{self.task()['options'].get('title') or self.id}」这条对话，选允许或不允许，任务会自动继续。"
                             "想以后自动同意，运行 geminidock settings --remote on")
        if ui.in_use():
            raise UserBusy("你正在使用 Gemini 窗口，等你切走后继续")
        ui.bridge.call("invoke", i=page.remote_allow)
        if ui.until(lambda p: p.conv_id == page.conv_id and p.remote is None, 10) is None:
            raise WindowUnavailable("点了允许，但 Gemini 的授权框还在")
        self.count("idle", reset=True)
        self.say("Gemini 要用能联网的远程电脑运行代码，已按你的设置同意，只限这段对话")

    def report(self, n: int) -> str:
        """What Gemini wrote about a round it did in the folder, '' if there is nothing yet."""
        copy, name = desk(self.task()), f"report-{n}.md"
        raw = (copy and read_file(copy / TASK_ROOT / self.id / name)) or read_file(self.dir / name) or b""
        return raw[:200_000].decode("utf-8-sig", "replace").strip()

    def _offline(self) -> bool:
        """Is the network down? Then nothing is sent and nothing pressed; the caller looks again later. Not for ever: it may
        only be this program that gets no connection."""
        since = self.task()["counters"].get("offline_since", 0)
        if online():
            if since:
                self.set(counters={**self.task()["counters"], "offline_since": 0})
            return False
        if not since:
            self.set(counters={**self.task()["counters"], "offline_since": time.time()})
        elif time.time() - since > QUIET:
            return False
        self.say("网络断了，等它恢复，先不动 Gemini")
        self.sleep(15)
        return True

    def _outage(self, said: str) -> None:
        """Gemini says that it cannot answer right now. Asked again after a while, each time a longer one."""
        c = self.task()["counters"]
        tries, due = c.get("outages", 0), c.get("retry_at", 0)
        if not due:
            if tries >= len(OUTAGE_WAITS):
                self._give_up(self.task(), NoAnswer(f"Gemini 一直说现在回答不了：{said}"), tries)
            self.set(counters={**c, "retry_at": time.time() + OUTAGE_WAITS[tries] * 60})
            self.say(f"Gemini 说现在回答不了，{OUTAGE_WAITS[tries]} 分钟后再请它接着做")
        if time.time() < due or not due:
            self.sleep(30)
            return
        if self._offline():
            return
        self.set(counters={**self.task()["counters"], "retry_at": 0, "outages": tries + 1})
        self._next_round("刚才 Gemini 的服务中断了。从停下的地方接着做，把剩下的做完。" if in_folder(self.task()) else
                         "The service was interrupted. Continue from where you stopped and complete the task. Do not repeat blocks that were already complete; send again in full any block that was cut off.", keep_span=True)

    def _stalled(self, page, n: int, begun: bool) -> str:
        """Why the page should be loaded anew, '' to leave Gemini alone. While it works it is left alone however long it takes. A message
        it never reacted to may be lost on its way, and a page whose connection broke does not notice by itself."""
        c, now = self.task()["counters"], time.time()
        seen = hashlib.sha256(repr(page.progress).encode()).hexdigest()[:12]  # a task may work for long and only show its steps
        if c.get("seen") != [n, seen]:
            self.set(counters={**c, "seen": [n, seen], "seen_at": now, "offline": 0})
            return ""
        quiet = now - c["seen_at"]
        if quiet <= STALL or now - c.get("probed", 0) < min(STALL, 60):
            return ""
        up = online()
        self.set(counters={**c, "probed": now, "offline": int(not up)})
        if not up and quiet < QUIET:
            self.say("网络断了，等它恢复，先不动 Gemini")
            return ""
        if up and c.get("offline"):
            return "网络恢复了，重新打开对话看看"
        if quiet > (QUIET if begun else STALL) * 2 ** c.get("refreshed", 0):
            return f"Gemini 已经 {quiet / 60:.0f} 分钟没有任何变化，重新打开对话看看" if begun else "消息发出后 Gemini 一直没有反应，重新打开对话看看"
        return ""

    def _refresh(self, task: dict, why: str) -> None:
        """Load the conversation anew, as a person would. An answer that is still being written goes on there. If Gemini
        opens another page instead, or the conversation without our last message, that message never got through and is
        sent once more. A page that merely stays empty says nothing: sending again could have the work done twice."""
        n, conv_id = task["round"], task["conv_id"]
        self.say(why)
        self.count("refreshed")
        self.driver.renew(stop=False)
        with self.driver.session(lock_timeout=30.0, conv_id=conv_id) as ui:
            page = ui.ready()
            if self.driver.surface == "app" and page.conv_id != conv_id:
                with contextlib.suppress(NeedsHuman):  # it is not in the sidebar
                    page = ui.open_conversation(conv_id, task["account"])
            page = ui.until(lambda p: p.conv_id == conv_id and p.turn(self.id, n), 25) or ui.read()
            gone = page.editor is not None and page.conv_id != conv_id
            without = page.conv_id == conv_id and bool(page.turns) and not page.turn(self.id, n)
            self.set(counters={**self.task()["counters"], "seen": None, "seen_at": time.time()})
            if not (gone or without):
                return
        lost = NoAnswer("消息发出去了，但 Gemini 没有收到，对话里没有它")
        if self.count("no_answer") > 1:
            self._give_up(task, lost)
        self.say(f"{lost}，重新发一次")
        self.set(phase="send", sending=0, conv_id=conv_id if n > 1 else "")

    def _is_done(self, page, n: int) -> bool:
        if in_folder(self.task()):
            return page.turn(self.id, n) is not None and bool(self.report(n))
        turn = page.turn(self.id, n)
        return bool(turn) and parse_answer(turn.segments, self.id, n).done

    # ---- process -----------------------------------------------------------------------

    def _settle(self, task: dict) -> tuple[list[str], list[str]]:
        return settle(self.ws, task, still_ours=lambda: self.set(heartbeat=time.time()))  # fails if another worker took over

    def _process_folder(self, task: dict) -> None:
        n, opts, copy = task["round"], task["options"], desk(task)
        changed, others = self._settle(task)
        report = self.report(n)
        if changed:
            self.say(f"第 {n} 轮改了 {len(changed)} 个文件：{'、'.join(changed[:6])}")
        if copy:
            done = set(changed)
            for k in range(n - 1, 0, -1):  # what an earlier round left out counts too, unless a later one got it done
                record = self.dir / f"round-{k}.back.json"
                if record.exists():
                    earlier, left = json.loads(record.read_text("utf-8"))
                    others += [o for o in left if o not in others and o.rpartition("：")[0] not in done]
                    done |= set(earlier)
            if others:
                report += (f"\n\n## 没有带回项目的改动\nGemini 是在工作副本里做的，下面这些没有写进项目，它的版本留在 {self.dir / 'left-out'}：\n"
                           + "\n".join(f"- {o}" for o in others[:50]))
            clash = any("被改过" in o for o in others)
            return self._verify(task, Answer(report=report, status="partial" if clash and report_status(report) != "blocked" else report_status(report)))
        if changed and not opts.get("apply", True):
            report += "\n\n## 说好只出方案，但这些文件变了\n" + "\n".join(f"- {p}" for p in changed) + "\n可以用 revert 撤销。"
        others = self._not_from_others(task, others)
        if others:
            report += "\n\n## 范围之外也有文件变了\n可能是 Gemini 改的，也可能是你自己改的，没有动它们，请检查：\n" + "\n".join(f"- {p}" for p in others[:50])
        self._verify(task, Answer(report=report, status=report_status(report)))

    def _not_from_others(self, task: dict, rels: list[str]) -> list[str]:
        """Without what tasks that ran at the same time were there to change."""
        for t in self.store.recent(200):
            allow, root = t["options"].get("allow"), t["dir"]
            if t["task_id"] == self.id or not allow or not t["started"] or not (t["state"] in ACTIVE or t["finished"] > task["started"]):
                continue
            def theirs(rel: str) -> bool:
                try:
                    inner = os.path.relpath(self.ws.root / rel, root).replace("\\", "/")
                except ValueError:  # another drive
                    return False
                return not inner.startswith("../") and matches(inner, allow)  # noqa: B023
            rels = [r for r in rels if not theirs(r)]
        return rels

    def _process(self, task: dict) -> None:
        if in_folder(task):
            return self._process_folder(task)
        n = task["round"]
        ans = merge([parse_answer([tuple(s) for s in segs], self.id, k) for k, segs in json.loads(self.file(n, "reply.json").read_text("utf-8"))])
        opts = task["options"]

        if ans.problems:
            self._send_back("Your answer could not be read:\n- " + "\n- ".join(ans.problems) + "\nNothing was applied. Send the corrected blocks again, including every change from that answer.")
            return

        changed: list[str] = []
        if ans.has_changes and opts.get("apply", True):
            applied = self.ws.apply(ans, n, still_ours=lambda: self.set(heartbeat=time.time()))  # fails if another worker took over
            changed, errors = applied.changed, applied.errors
            if errors:
                paths = [e.path for e in ans.edits if any(err.startswith(e.path + ":") for err in errors)]
                current, _, _ = self.ws.pack(paths, PROMPT_BUDGET - 5000)
                self._send_back("Your changes were not applied, because:\n- " + "\n- ".join(errors) + "\nNone of the changes in that answer were written. Send all of them again, corrected."
                                + (f"\n\n# Current file contents\n{current}" if current else ""))
                return
            if changed:
                self.ws.write_patch()
                self.say(f"第 {n} 轮已写入 {len(changed)} 个文件：{'、'.join(changed[:6])}")
        elif ans.has_changes:
            self._save_proposal(ans)

        if ans.needs:
            if self.count("needs") > MAX_NEEDS:
                raise Finished("failed", "Gemini 反复索要文件，没有开始动手。", "too_many_needs")
            body, included, notes = self.ws.pack(ans.needs, PROMPT_BUDGET - 5000)
            self.say(f"Gemini 要看 {len(ans.needs)} 项文件，发送了 {len(included)} 个")
            note = "\nNot included:\n- " + "\n- ".join(notes) if notes else ""
            before = "The changes in your last answer were applied. " if changed else ""
            self._next_round(f"{before}Here are the files you asked for. Continue the task.{note}\n\n# Current file contents\n{body or '(none)'}")
            return

        self._verify(task, ans)

    def _verify(self, task: dict, ans: Answer) -> None:
        """Run the acceptance commands on what is in the project now; the end of the task, or another round."""
        n, opts = task["round"], task["options"]
        checks = opts.get("checks") or []
        results = []
        if checks and opts.get("apply", True):
            brief = (self.dir / "brief.md").read_text("utf-8") if (self.dir / "brief.md").exists() else ""
            for again in (False, True):
                failed, results = [], []
                for command in checks:
                    self.say(f"运行验收命令：{command}")
                    ok, output = self.ws.run_check(command, CHECK_TIMEOUT, lambda: self.task()["cancel"])
                    if self.task()["cancel"]:
                        return
                    status = "pass" if ok else self._judge(opts.get("baseline", {}).get(command), output, brief)
                    results.append((command, status, output))
                    if status == "fail":
                        failed.append(f"$ {command}\n{output}")
                others = self._at_work_here(task) if failed and not again else []
                if not others:
                    break
                self.say(f"验收没通过，但任务 {'、'.join(others)} 还在改同一个项目，等它做完再验一次")
                while self._at_work_here(task):  # one that is at its own checks does not count, so two never wait for each other
                    if self.task()["cancel"]:
                        return
                    self.sleep(3)
            self.file(n, "checks.txt").write_text("\n\n".join(f"[{LABELS[s]}] {c}\n{o}" for c, s, o in results), "utf-8")
            if failed:
                if ans.status == "blocked":
                    raise Finished("blocked", self._report(ans, results))
                output = "\n\n````text\n" + "\n\n".join(failed).replace("````", "'```") + "\n````\n\n"
                self._send_back(f"改动已经在项目里了，但下面的验收命令没有通过：{output}找到原因改好，不要改验收命令本身。" if in_folder(task) else
                                f"Your changes were applied, but these acceptance checks fail:{output}"
                                "Fix the cause (not the check) and send the additional changes. SEARCH must match the files as they are now.",
                                give_up=Finished("failed", self._report(ans, results), "checks_failed"))
                return

        if not (ans.report or ans.prose or ans.has_changes):
            self._send_back("Your answer contained no changes and no report. Send the finished work, with the @@report block.")
            return
        raise Finished({"partial": "partial", "blocked": "blocked"}.get(ans.status, "done"), self._report(ans, results))

    @staticmethod
    def _judge(base: dict | None, output: str, brief: str) -> str:
        """A failing check: 'known' if it failed before the task too, and only through tests that can be named and that the
        brief, its checks included, does not mention; else 'fail'. Making that check pass may well be the task."""
        now = failing_tests(output)
        if not base or base["ok"] or not now or not now <= set(base["failed"]):
            return "fail"
        brief = brief.replace("\\", "/")
        named = lambda t: test_name(t) in brief or t.split("::")[0] in brief  # noqa: E731
        return "fail" if any(named(t) for t in now) else "known"

    def _save_proposal(self, ans: Answer) -> None:
        out = self.dir / "proposed"
        parts = [f"@@file: {p}\n{b}@@end" for p, b in ans.files.items()]
        parts += [f"@@edit: {e.path}\n" + "\n".join(f"<<<<<<< SEARCH\n{a}\n=======\n{b}\n>>>>>>> REPLACE" for a, b in e.pairs) + "\n@@end" for e in ans.edits]
        parts += [f"@@delete: {p}\n@@end" for p in ans.deletes]
        out.mkdir(exist_ok=True)
        (out / "changes.txt").write_text("\n\n".join(parts), "utf-8")

    def _send_back(self, body: str, give_up: Finished | None = None) -> None:
        if give_up and time.time() > self.task()["deadline"]:  # there is no time for another round, so say what there is
            raise Finished("timeout", f"到时限了，验收没有通过，来不及再改。\n\n{give_up.report}", "timeout")
        if self.count("revisions") > MAX_REVISIONS:
            raise give_up or Finished("failed", f"改了 {MAX_REVISIONS} 轮仍不合格。最后一次的问题：\n{body[:3000]}", "revisions_exhausted")
        self.say(f"第 {self.task()['round']} 轮不合格，退回给 Gemini 修改")
        self._next_round(body)

    def _next_round(self, body: str, keep_span: bool = False) -> None:
        task = self.task()
        n = task["round"] + 1
        if in_folder(task):
            self._settle(task)  # the next message starts a new comparison
            (self.dir / f"round-{n}.md").write_text(folder_file(body, n, task["options"].get("apply", True)), "utf-8")
        title = task["options"].get("title", "")
        text = folder_message(self.id, n, task["options"].get("inside", ""), f"round-{n}.md", title, task["options"].get("mount", "")) if in_folder(task) else next_message(self.id, n, body, title)
        self.file(n, "prompt.md").write_text(text, "utf-8")
        counters = {**task["counters"], "idle": 0, "nav_away": 0, "send_lookups": 0, "span": task["counters"].get("span", task["round"]) if keep_span else n}
        self.set(round=n, phase="send", sending=0, counters=counters)

    # ---- end ---------------------------------------------------------------------------

    def _report(self, ans: Answer, results: list[tuple[str, str, str]]) -> str:
        parts = [ans.report or ans.prose or "（Gemini 没有写报告）"]
        if results:
            parts.append("## 本地验收\n" + "\n".join(f"- {LABELS[s]}：`{c}`" + (f"（{'、'.join(sorted(failing_tests(o)))}）" if s == "known" else "") for c, s, o in results))
            parts += [f"`{c}` 输出：\n````text\n{out[-2000:]}\n````" for c, s, out in results if s == "fail"]
        return "\n\n".join(parts)

    def _stop_generation(self, task: dict) -> None:
        if task["phase"] != "wait" or not task["conv_id"]:
            return
        try:
            with self.driver.session(lock_timeout=30, conv_id=task["conv_id"]) as ui:
                if ui.open_conversation(task["conv_id"], task["account"]).generating:
                    ui.stop(task["conv_id"])
        except GdockError:
            pass

    def _finish(self, end: Finished) -> str:
        self._close_relay()
        task = self.task()
        if end.state != "done" and not task["conv_id"]:
            self.driver.dismiss()  # nothing was sent there, so nobody needs that window
        left = self.ws.abandon()
        if end.state != "cancelled" or not desk(task):  # half of the work is of use after a timeout, but not to who calls it off
            self._settle(task)
        clear(task)
        touched = self.ws.touched()
        lines = [f"状态: {end.state}", "", end.report.strip()]
        if task["options"].get("low") and task["conv_id"]:
            lines += ["", "## 思考强度", "这次没能用高档，Gemini 的模型菜单里没有这一档。" + ("用户可以自己运行 `geminidock thinking on` 解锁。" if task["surface"] == "app" else "")]
        if touched:
            lines += ["", "## 改动文件"] + [f"- {p}" for p in sorted(touched)]
            lines += ["", f"完整差异见 {self.dir / 'changes.patch'}", f'撤销改动：`python "{LAUNCHER}" revert {self.id}`']
        if left:
            lines += ["", "## 没能恢复的文件", "这些文件写到一半时被占用或被别人改过，请检查："] + [f"- {p}" for p in left]
        if task["conv_id"]:
            lines += ["", f"对话：https://gemini.google.com/app/{task['conv_id']}"]
        (self.dir / "result.md").write_text("\n".join(lines) + "\n\nDONE\n", "utf-8")
        self.set(state=end.state, error=end.error, finished=time.time(), message={"done": "完成", "partial": "部分完成", "blocked": "受阻，需要调用方决定",
                 "failed": "失败", "timeout": "超时", "cancelled": "已取消"}[end.state])
        self.store.log(self.id, f"结束：{end.state}" + (f"（{end.error}）" if end.error else ""))
        return end.state


def merge(answers: list[Answer]) -> Answer:
    """Join an answer that Gemini gave in several parts after being told to continue."""
    out = answers[-1]
    for part in reversed(answers[:-1]):
        out.files = {**part.files, **out.files}
        out.edits = [e for e in part.edits if e not in out.edits] + out.edits
        out.deletes = [d for d in part.deletes if d not in out.deletes] + out.deletes
        out.needs = out.needs or ([] if out.has_changes or out.report else part.needs)
        out.report, out.status = out.report or part.report, out.status or part.status
        out.prose = "\n".join(x for x in (part.prose, out.prose) if x)
    return out
