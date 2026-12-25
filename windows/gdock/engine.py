"""The worker: takes one task from the queue to a finished result and survives restarts.

send -> wait -> process, repeated once per round. Each step is recorded before and after it runs, so
a new worker can continue a task without sending a message twice or applying a change twice.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import accounts
from .errors import AccountChanged, GdockError, LeaseLost, NeedsHuman, SendUncertain, UnsupportedLayout, UserBusy, WindowBusy, WindowUnavailable
from . import gemini
from .gemini import Driver
from .protocol import Answer, marker, next_message, parse_answer
from .store import AUTO, NEEDS_HUMAN, NO_ACCOUNT, QUEUED, RUNNING, Store, nothing_sent, open_choice
from .workspace import Workspace, write_file

LAUNCHER = Path(__file__).resolve().parent.parent / "geminidock.py"

MAX_PARALLEL = max(1, int(os.environ.get("GEMINIDOCK_PARALLEL", "1")))  # more means switching conversations in one window
PROMPT_BUDGET = int(os.environ.get("GEMINIDOCK_PROMPT_CHARS", "100000"))
CHECK_TIMEOUT = 900.0
MAX_REVISIONS = 3  # answers sent back because a change did not apply or a check failed
MAX_NEEDS = 5  # rounds of "please send me these files"
MAX_NUDGES = 2  # answers that stopped without the DONE line
IDLE_POLLS = 5  # quiet polls before an answer counts as stopped
MAX_WINDOW_FAILURES = 6
MAX_WINDOW_FAILURES_AUTO = 3  # before a task that may go to any account tries the next one
MAX_RESPAWNS = 5
HUMAN_WAIT = 2 * 3600.0
LABELS = {"pass": "通过", "fail": "失败", "known": "没有新增失败，这些在任务开始前就失败"}


_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR) (\S+)|^(?:FAIL|ERROR): (.+?)\s*$", re.M)  # pytest's summary, unittest's headers


def failing_tests(output: str) -> set[str]:
    return {a or b for a, b in _FAILED_TEST.findall(output)}


def test_name(test_id: str) -> str:
    """`tests/x.py::Cls::test_a` and `test_a (x.Cls.test_a)` both give `test_a`."""
    return test_id.split("::")[-1].split(" ")[0]


class Finished(Exception):
    def __init__(self, state: str, report: str, error: str = ""):
        self.state, self.report, self.error = state, report, error


class Worker:
    def __init__(self, store: Store, task_id: str, driver: Driver | None = None, pace: float = 1.0, look_after=None):
        self.store = store
        self.id = task_id
        self.owner = uuid.uuid4().hex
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
                if time.time() > task["deadline"]:
                    self._stop_generation(task)
                    raise Finished("timeout", "超过时限仍未完成。", "timeout")
                began = time.time()
                try:
                    {"send": self._send, "wait": self._wait, "process": self._process}[task["phase"]](task)
                    failures = 0
                    if human_since or task["state"] == NEEDS_HUMAN:
                        human_since = 0.0
                        self.set(state=RUNNING)
                        accounts.recovered(self.store, task["surface"])
                        self.say("已恢复，继续执行")
                except UserBusy as exc:
                    self.say(str(exc))
                    self.sleep(5)
                    self._extend(began)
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
                    failures += 1
                    if failures >= MAX_WINDOW_FAILURES_AUTO and self._move_on(exc):
                        failures, human_since = 0, 0.0
                        continue
                    self.say(f"{exc}（第 {failures} 次，自动重试）")
                    if failures >= MAX_WINDOW_FAILURES:
                        raise Finished("failed", str(exc), exc.code) from exc
                    if failures == 3 and self.driver.surface != "app":
                        self.store.kv_set(f"hwnd:{self.driver.surface}", "")  # open a fresh window
                    self.sleep(5 * failures)
        except Finished as end:
            return self._finish(end)
        except LeaseLost:
            raise
        except Exception as exc:
            return self._finish(Finished("failed", f"{type(exc).__name__}: {exc}", getattr(exc, "code", "internal")))

    def _extend(self, began: float) -> None:
        """Time spent waiting for the person does not use up the task's time limit."""
        self.set(deadline=self.task()["deadline"] + (time.time() - began))

    def _wait_turn(self) -> None:
        tick, stuck = time.time(), 0.0
        while True:
            task = self.task()
            if task["cancel"]:
                raise Finished("cancelled", "任务在排队时被取消。")
            if task["deadline"]:  # picked up again: keep the time it had left, queueing does not use it up
                now = time.time()
                task["deadline"], tick = task["deadline"] + now - tick, now
                self.set(deadline=task["deadline"])
            names = accounts.surfaces()
            why = self.store.claim_slot(self.id, self.owner, MAX_PARALLEL, lambda kv: accounts.View(kv, names))
            if not why:
                # Always from the row: a worker that lost its lease in between may still point at another window.
                self.driver.surface = surface = self.task()["surface"]
                known = accounts.view(self.store)
                if open_choice(task) and known.managed:
                    plan = known.rows.get(surface, {}).get("plan")
                    self.say(f"分配给 {surface}" + (f"（{plan}）" if plan else ""))
                if not task["deadline"]:
                    self.set(deadline=time.time() + task["options"]["timeout_min"] * 60)
                return
            stuck = (stuck or time.time()) if why == NO_ACCOUNT else 0.0
            if stuck and time.time() - stuck > HUMAN_WAIT:
                raise Finished("failed", why, "no_account")
            self.say(f"排队中：{why}")
            self.sleep(2)

    def _move_on(self, exc: GdockError) -> bool:
        """The account cannot be used. If it was chosen for this task and nothing was sent yet, line up for another one."""
        task, surface = self.task(), self.driver.surface
        if not (task["options"].get("auto") and nothing_sent(task)) or not accounts.view(self.store).choices(task["mode"], without=surface):
            return False
        if not isinstance(exc, accounts.BLOCKING):
            accounts.trouble(self.store, surface, exc)
        self.store.log(self.id, f"{surface} 用不了，换一个账号：{exc}")
        self._line_up({**task["options"], "skipped": {**task["options"].get("skipped", {}), surface: str(exc)}})
        return True

    def _line_up(self, options: dict) -> None:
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
        base = {}
        for command in checks:
            self.say(f"发送前先在原样的项目上跑一遍验收命令：{command}")
            ok, output = self.ws.run_check(command, CHECK_TIMEOUT, lambda: self.task()["cancel"])
            if self.task()["cancel"]:
                return
            base[command] = {"ok": ok, "failed": sorted(failing_tests(output))}
        broken = [f"- `{c}`" + (": " + ", ".join(b["failed"][:30]) if b["failed"] else " (fails, no test names found)") for c, b in base.items() if not b["ok"]]
        prompt = self.prompt(task)
        if broken and "# Already failing" not in prompt.read_text("utf-8"):
            write_file(prompt, (prompt.read_text("utf-8") + "\n\n# Already failing before your changes\nThese acceptance checks fail on the project as it is now. "
                                "Unless the task is about them, leave them alone and mention them in the report; only new failures are sent back to you.\n"
                                + "\n".join(broken) + "\n").encode("utf-8"))
        self.set(options={**self.task()["options"], "baseline": base})

    def _send(self, task: dict) -> None:
        n = task["round"]
        self._baseline(task)
        task = self.task()
        text = self.prompt(task).read_text("utf-8")
        with self.driver.session() as ui:
            if task["sending"]:
                tries = self.count("send_lookups")
                found = ui.find_round(self.id, n, task["conv_id"], task["account"], search=tries <= 3)
                if found:
                    self._sent(n, found)
                    return
                if tries < 3 and found is None:
                    self.say(f"核对第 {n} 轮消息是否已经发出")
                    self.sleep(4)
                    return
                if found is None:  # sending again could start the same task twice
                    raise NeedsHuman(f"无法确认第 {n} 轮消息是否已经发出。请在 Gemini 里找开头是 {marker(self.id, n)} 的消息并打开那条对话，任务会自动继续；如果确实没有，请先取消任务，再重新派发或追问")
                self.say(f"确认第 {n} 轮消息没有发出，重新发送")
                self.set(sending=0)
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
                    self.sleep(3)
                    return
                if page.turn(self.id, n):  # it had been sent after all and only showed up now
                    self._sent(n, task["conv_id"])
                    return
            else:
                if first and accounts.view(self.store).managed and ui.ready().account != account:
                    self._confirm_account(ui, task)  # before anything on the page is changed
                page = ui.start_conversation(task["mode"])
                ui.check_account(page, account)
                account = account or page.account
                self.set(account=account)
                accounts.recovered(self.store, task["surface"], task_mode=task["mode"] == "task")
            known = accounts.view(self.store).rows.get(task["surface"], {})
            model, locked = ui.use_model([m for m in gemini.MODELS if m not in known.get("locked", [])])
            if locked or model != known.get("model"):
                accounts.remember(self.store, task["surface"], model=model, locked=sorted({*known.get("locked", []), *locked}))
            self.say(f"正在发送第 {n} 轮" + (f"（{model}）" if model else ""))
            self.count("send_lookups", reset=True)
            try:
                # `sending` is recorded right before the click: a crash from there on means "look first".
                conv_id = ui.send(text, self.id, n, task["conv_id"], account, committing=committing)
            except SendUncertain as exc:
                self.say(str(exc))
                return
            self._sent(n, conv_id)

    def _sent(self, n: int, conv_id: str) -> None:
        self.set(conv_id=conv_id, sending=0, phase="wait")
        self.count("idle", reset=True)
        self.say(f"第 {n} 轮已发送，Gemini 处理中")

    # ---- wait --------------------------------------------------------------------------

    def _wait(self, task: dict) -> None:
        n, conv_id, started = task["round"], task["conv_id"], self.prompt(task).stat().st_mtime
        with self.driver.session() as ui:
            page = ui.read()
            if page.conv_id != conv_id:
                page = ui.open_conversation(conv_id, task["account"])
            elif page.dialog or page.signed_out:
                ui.ready()
            if page.turn(self.id, n) is None:
                page = ui.until(lambda p: p.conv_id == conv_id and p.turn(self.id, n), 12)
                if page is None:
                    raise WindowUnavailable(f"对话 {conv_id} 里暂时看不到第 {n} 轮消息")
            if not page.generating:
                # The stop button can vanish a moment before the last line is painted.
                page = ui.until(lambda p: p.generating or self._is_done(p, n), 1.5) or ui.read()
            if page.conv_id != conv_id:
                return  # the person just opened another conversation; nothing on this page is ours
            turns = [t for t in (page.turn(self.id, k) for k in range(task["counters"].get("span", n), n + 1)) if t]
        if not page.generating and self._is_done(page, n):
            write_file(self.file(n, "reply.json"), json.dumps([[t.round, t.segments] for t in turns], ensure_ascii=False).encode("utf-8"))
            self.set(phase="process")
            return
        if page.limit and not page.generating:
            raise Finished("failed", f"Gemini 提示额度或频率受限：{page.limit}", "rate_limited")
        if page.generating:
            self.count("idle", reset=True)
        elif self.count("idle") >= IDLE_POLLS:
            if self.count("nudges") > MAX_NUDGES:
                raise Finished("failed", "Gemini 多次中途停下，没有给出完整结果。", "stalled")
            self.say("Gemini 中途停下了，催它继续")
            self._next_round("You stopped before finishing. Continue from where you stopped and complete the task. "
                             "Do not repeat blocks that were already complete; send again in full any block that was cut off.", keep_span=True)
            return
        crowded = any(t["surface"] == task["surface"] and t["task_id"] != self.id for t in self.store.recent(20, active_only=True))
        elapsed = time.time() - started
        self.sleep((3 if elapsed < 60 else 6 if elapsed < 300 else 12) + (3 if crowded else 0))

    def _is_done(self, page, n: int) -> bool:
        turn = page.turn(self.id, n)
        return bool(turn) and parse_answer(turn.segments, self.id, n).done

    # ---- process -----------------------------------------------------------------------

    def _process(self, task: dict) -> None:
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

        checks = opts.get("checks") or []
        results = []
        if checks and opts.get("apply", True):
            failed = []
            brief = (self.dir / "brief.md").read_text("utf-8") if (self.dir / "brief.md").exists() else ""
            for command in checks:
                self.say(f"运行验收命令：{command}")
                ok, output = self.ws.run_check(command, CHECK_TIMEOUT, lambda: self.task()["cancel"])
                if self.task()["cancel"]:
                    return
                status = "pass" if ok else self._judge(opts.get("baseline", {}).get(command), output, brief)
                results.append((command, status, output))
                if status == "fail":
                    failed.append(f"$ {command}\n{output}")
            self.file(n, "checks.txt").write_text("\n\n".join(f"[{LABELS[s]}] {c}\n{o}" for c, s, o in results), "utf-8")
            if failed:
                if ans.status == "blocked":
                    raise Finished("blocked", self._report(ans, results))
                self._send_back("Your changes were applied, but these acceptance checks fail:\n\n````text\n" + "\n\n".join(failed).replace("````", "'```") +
                                "\n````\n\nFix the cause (not the check) and send the additional changes. SEARCH must match the files as they are now.",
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
        if self.count("revisions") > MAX_REVISIONS:
            raise give_up or Finished("failed", f"改了 {MAX_REVISIONS} 轮仍不合格。最后一次的问题：\n{body[:3000]}", "revisions_exhausted")
        self.say(f"第 {self.task()['round']} 轮不合格，退回给 Gemini 修改")
        self._next_round(body)

    def _next_round(self, body: str, keep_span: bool = False) -> None:
        task = self.task()
        n = task["round"] + 1
        self.file(n, "prompt.md").write_text(next_message(self.id, n, body), "utf-8")
        counters = {**task["counters"], "idle": 0, "send_lookups": 0, "span": task["counters"].get("span", task["round"]) if keep_span else n}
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
            with self.driver.session(lock_timeout=30) as ui:
                if ui.open_conversation(task["conv_id"], task["account"]).generating:
                    ui.stop(task["conv_id"])
        except GdockError:
            pass

    def _finish(self, end: Finished) -> str:
        task = self.task()
        left = self.ws.abandon()
        touched = self.ws.touched()
        lines = [f"状态: {end.state}", "", end.report.strip()]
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
