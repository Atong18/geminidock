import atexit
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
tempfile.tempdir = tempfile.mkdtemp(prefix="gdock-tests-")  # everything below goes in here and is removed at the end
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)
os.environ["GEMINIDOCK_STATE_DIR"] = tempfile.mkdtemp(prefix="gdock-test-state-")

from fake_gemini import REPORT, FakeGemini, block, done  # noqa: E402
from gdock import api, engine, gemini, mcp, setup, workspace  # noqa: E402
from gdock.bridge import Bridge, BridgeDead  # noqa: E402
from gdock.errors import BadRequest, GdockError, LeaseLost  # noqa: E402
from gdock.page import decode_code, read_page  # noqa: E402
from gdock.protocol import check_brief, parse_answer, parse_brief  # noqa: E402
from gdock.store import LEASE_SECONDS, Store  # noqa: E402
from gdock.workspace import Workspace, matches  # noqa: E402

BRIEF = {"background": "一个小项目", "goal": "把 x 改成 2", "scope": "只改 a.py", "acceptance": "a.py 里 x == 2"}
PASS = f'"{sys.executable}" -c "import a; assert a.x == 2"'


class PageTests(unittest.TestCase):
    def test_recorded_pages(self):
        """Snapshots recorded from the real desktop app (1.27.4), with personal data removed."""
        for name, mode_lines in (("chat", 2), ("task", 1)):
            page = read_page(json.loads((HERE / f"recorded_{name}.json").read_text("utf-8")))
            self.assertRegex(page.conv_id, r"^[0-9a-f]{16}$")
            self.assertEqual(page.account_label, "te***@example.com")
            self.assertFalse(page.generating or page.draft or page.dialog)
            self.assertEqual([k for k, _ in page.turns[0].segments], ["code"] * mode_lines + ["text"])
        ans = parse_answer(read_page(json.loads((HERE / "recorded_chat.json").read_text("utf-8"))).turns[0].segments, "probe-1", 1)
        self.assertEqual(ans.files["src/demo.py"], 'def f(a, b):\n    """doc  with  two spaces"""\n    if a < b and a != "<b>":\n\n'
                         '        return {"k": [a, b], \'x\': a*b**2}   # 中文注释 _under_ *star*\n\tkeep_tab = 1\n    return None\n')
        self.assertEqual(ans.edits[0].pairs, [("```bash\npip install x\n```", "```bash\npip install y==1.2\n```")])

    def test_names_and_sign_in(self):
        page = read_page([{"i": 0, "type": "button", "name": "New Chat"}, {"i": 1, "type": "link", "name": "Sign in", "value": "https://accounts.google.com/x"}])
        self.assertEqual((page.new_chat, page.signed_out), (0, True))

    def test_experimental_layout_is_recognised(self):
        self.assertTrue(read_page([{"i": 0, "type": "button", "name": "Selected model: Hydrogen", "aid": "base-ui-_r_b_"}]).unsupported)

    def test_code_newlines(self):
        self.assertEqual(decode_code("\na\n\nb\n\n\nc\n\n\n\n\nd\n\n"), "a\nb\n\nc\n\n\n\nd")
        self.assertEqual(decode_code("a\nb\n\nc"), "a\nb\n\nc")


class ProtocolTests(unittest.TestCase):
    def test_brief_needs_all_sections(self):
        with self.assertRaises(BadRequest) as cm:
            check_brief({**BRIEF, "acceptance": " "})
        self.assertIn("验收标准", str(cm.exception))
        self.assertTrue(check_brief({**BRIEF, "goal": "按刚才说的改"}))
        self.assertEqual(check_brief(BRIEF), [])
        parsed = parse_brief("# 背景\nb\n## 目标：\ng\n## 修改范围与约束\ns\n## Acceptance criteria\na\n## 其他\nz\n")
        self.assertEqual([parsed[k] for k in ("background", "goal", "scope", "acceptance")], ["b", "g", "s", "a"])
        self.assertIn("z", parsed["constraints"])

    def test_cut_off_block_is_reported(self):
        ans = parse_answer([("code", "@@file: a.py\nx = 1"), ("text", "GDOCK-DONE t#1")], "t", 1)
        self.assertTrue(ans.done and ans.problems and not ans.files)
        self.assertFalse(parse_answer([("text", "GDOCK-DONE t#1")], "t", 2).done)

    def test_only_the_closing_line_counts_as_done(self):
        for text, want in (("GDOCK-DONE t#10", False), ("I will write GDOCK-DONE t#1 when finished", False), ("All done. GDOCK-DONE t#1", True), ("GDOCK-DONE t#1\nmore", True)):
            self.assertEqual(parse_answer([("text", text)], "t", 1).done, want, text)
        self.assertFalse(parse_answer([("text", "GDOCK-DONE t#1"), ("code", "@@report\nstatus: ok\n@@end")], "t", 1).done)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gdock-ws-"))
        self.task = self.root / ".gemini-task" / "t"
        self.task.mkdir(parents=True)

        self.round = 0

    def apply(self, *blocks, allow=None):
        self.round += 1
        ws = Workspace(self.root, self.task, allow)
        return ws, ws.apply(parse_answer([("code", b) for b in blocks], "t", 1), self.round)

    @staticmethod
    def edit(path, old, new):
        return f"@@edit: {path}\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n@@end"

    def test_edit_keeps_crlf_and_bom_and_reverts(self):
        original = b"\xef\xbb\xbfa = 1\r\nb = 2\r\n"
        (self.root / "a.py").write_bytes(original)
        ws, res = self.apply("@@edit: a.py\n<<<<<<< SEARCH\nb = 2\n=======\nb = 3\nc = 4\n>>>>>>> REPLACE\n@@end", "@@file: new/b.txt\nhi\n@@end")
        self.assertEqual((res.changed, res.errors), (["new/b.txt", "a.py"], []))
        self.assertEqual((self.root / "a.py").read_bytes(), b"\xef\xbb\xbfa = 1\r\nb = 3\r\nc = 4\r\n")
        self.assertIn("+b = 3", ws.write_patch().read_text("utf-8"))
        self.assertEqual(ws.revert(), ["a.py", "new/b.txt"])
        self.assertEqual((self.root / "a.py").read_bytes(), original)
        self.assertFalse((self.root / "new/b.txt").exists())

    def test_all_or_nothing(self):
        (self.root / "a.py").write_text("x\nx\n")
        _, res = self.apply("@@file: ok.txt\nhi\n@@end", "@@edit: a.py\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n@@end")
        self.assertIn("matches 2 places", res.errors[0])
        self.assertFalse((self.root / "ok.txt").exists())

    def test_search_with_stray_blank_lines(self):
        """Seen in a real answer: Gemini added a blank line inside SEARCH."""
        (self.root / "a.py").write_text("def f():\n    return 1\n\n\ndef g():\n    return 1\n")
        _, res = self.apply("@@edit: a.py\n<<<<<<< SEARCH\ndef g():\n\n    return 1\n=======\ndef g():\n    return 2\n>>>>>>> REPLACE\n@@end")
        self.assertEqual(res.errors, [])
        self.assertEqual((self.root / "a.py").read_text(), "def f():\n    return 1\n\n\ndef g():\n    return 2\n")
        _, res = self.apply("@@edit: a.py\n<<<<<<< SEARCH\n\n    return 3\n=======\nx\n>>>>>>> REPLACE\n@@end")
        self.assertIn("not found", res.errors[0])

    def test_refused_paths(self):
        for bad in ("../x", "C:/x", "/etc/x", ".git/config", "vendor/lib/.git/hooks/pre-commit", ".git./config", ".gemini-task/t/x", "a/.env", "k.pem", "a.txt:stream", "nul", "src/con.py"):
            _, res = self.apply(f"@@file: {bad}\nhi\n@@end")
            self.assertTrue(res.errors, bad)
        _, res = self.apply("@@file: src/a.py\nhi\n@@end", allow=["tests/**"])
        self.assertIn("allowed scope", res.errors[0])

    def test_failed_write_undoes_the_round(self):
        """The second file is open in another program."""
        (self.root / "a.txt").write_bytes(b"a\n")
        (self.root / "b.txt").write_bytes(b"b\n")
        real = workspace.os.replace

        def replace(src, dst):
            if Path(dst) == Path(os.path.realpath(self.root)) / "b.txt":
                raise PermissionError("in use")
            real(src, dst)
        with mock.patch.object(workspace.os, "replace", replace), mock.patch.object(workspace.time, "sleep"), self.assertRaises(GdockError):
            self.apply("@@file: a.txt\nA\n@@end", "@@file: new.txt\nN\n@@end", "@@file: b.txt\nB\n@@end")
        self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}, {"a.txt": b"a\n", "b.txt": b"b\n"})
        self.assertEqual(Workspace(self.root, self.task).touched(), {})

    def test_crash_while_writing_does_not_apply_twice(self):
        (self.root / "a.txt").write_bytes(b"x\n")
        (self.root / "b.txt").write_bytes(b"1\n")
        blocks = [self.edit("a.txt", "x", "x\ny"), self.edit("b.txt", "1", "2")]
        with self.dies_before("b.txt"):
            self.apply(*blocks)
        self.assertEqual((self.root / "a.txt").read_bytes(), b"x\ny\n")
        self.round -= 1
        for _ in range(2):
            _, res = self.apply(*blocks)
            self.round -= 1
            self.assertEqual((res.changed, res.errors), (["a.txt", "b.txt"], []))
            self.assertEqual([(self.root / n).read_bytes() for n in ("a.txt", "b.txt")], [b"x\ny\n", b"2\n"])

    @contextlib.contextmanager
    def dies_before(self, name):
        """The process ends right before it writes this project file."""
        real = workspace.write_file

        def write(path, data, **kw):
            if path.name == name and path.parent == Path(os.path.realpath(self.root)):
                raise KeyboardInterrupt
            real(path, data, **kw)
        with mock.patch.object(workspace, "write_file", write), self.assertRaises(KeyboardInterrupt):
            yield

    def half_written(self):
        """a and b are written, c is not."""
        for name in "abc":
            (self.root / f"{name}.txt").write_bytes(b"old\n")
        blocks = [f"@@file: {name}.txt\nnew\n@@end" for name in "abc"]
        with self.dies_before("c.txt"):
            self.apply(*blocks)
        self.assertEqual(self.contents(), [b"new\n", b"new\n", b"old\n"])
        self.round -= 1
        return blocks

    def contents(self):
        return [(self.root / f"{name}.txt").read_bytes() for name in "abc"]

    def test_crash_then_the_person_edits_a_file(self):
        blocks = self.half_written()
        (self.root / "a.txt").write_bytes(b"mine\n")
        with self.assertRaises(GdockError) as cm:
            self.apply(*blocks)
        self.assertIn("a.txt", str(cm.exception))
        self.assertEqual(self.contents(), [b"mine\n", b"old\n", b"old\n"])
        ws = Workspace(self.root, self.task)
        self.assertEqual(ws.touched(), {"a.txt": b"old\n"})  # its original is still kept
        self.assertEqual(ws.abandon(), ["a.txt"])
        _, res = self.apply("@@file: b.txt\nnew\n@@end")  # a later round does the same change again
        self.assertEqual((res.changed, ws.abandon(), self.contents()), (["b.txt"], [], [b"mine\n", b"new\n", b"old\n"]))

    def test_undo_leaves_files_we_never_got_to(self):
        for name in "abc":
            (self.root / f"{name}.txt").write_bytes(b"old\n")
        real = workspace.os.replace

        def replace(src, dst):
            if Path(dst) == Path(os.path.realpath(self.root)) / "a.txt":
                (self.root / "b.txt").unlink(missing_ok=True)  # the person removes b while we wait for a
                raise PermissionError("in use")
            real(src, dst)
        with mock.patch.object(workspace.os, "replace", replace), mock.patch.object(workspace.time, "sleep"), self.assertRaises(GdockError):
            self.apply("@@file: a.txt\nnew\n@@end", "@@delete: b.txt\n@@end")
        self.assertFalse((self.root / "b.txt").exists())

    def test_a_replaced_worker_stops_between_files(self):
        for name in "abc":
            (self.root / f"{name}.txt").write_bytes(b"old\n")
        ws, calls = Workspace(self.root, self.task), []

        def still_ours():
            calls.append(1)
            if len(calls) == 2:
                raise LeaseLost("t")
        ans = parse_answer([("code", f"@@file: {n}.txt\nnew\n@@end") for n in "abc"], "t", 1)
        with self.assertRaises(LeaseLost):
            ws.apply(ans, 1, still_ours)
        self.assertEqual(self.contents(), [b"new\n", b"old\n", b"old\n"])
        self.assertEqual(ws.apply(ans, 1).changed, ["a.txt", "b.txt", "c.txt"])  # its successor finishes the plan

    def test_ending_a_task_undoes_a_half_written_round(self):
        self.half_written()
        ws = Workspace(self.root, self.task)
        ws.abandon()
        self.assertEqual((self.contents(), ws.touched()), ([b"old\n"] * 3, {}))

    def test_failure_before_writing_leaves_no_trace(self):
        real = workspace.write_file

        def write(path, data, **kw):
            if path.name == "plan.json":
                raise OSError("disk full")
            real(path, data, **kw)
        with mock.patch.object(workspace, "write_file", write), self.assertRaises(OSError):
            self.apply("@@file: a.txt\nx\n@@end", "@@file: b.txt\nx\n@@end")
        self.assertEqual(Workspace(self.root, self.task).touched(), {})

    def test_a_save_while_we_wait_for_the_file_is_kept(self):
        path = self.root / "a.txt"
        path.write_bytes(b"old\n")
        with mock.patch.object(workspace.os, "replace", side_effect=PermissionError("in use")), self.assertRaises(GdockError), \
                mock.patch.object(workspace.time, "sleep", lambda s: path.write_bytes(b"saved by the editor\n")):
            workspace.write_file(path, b"new\n", over=(b"old\n",))
        self.assertEqual(path.read_bytes(), b"saved by the editor\n")

    def test_two_spellings_of_one_file(self):
        (self.root / "a.py").write_bytes(b"one\ntwo\n")
        ws, res = self.apply(self.edit("a.py", "one", "1"), self.edit("A.PY", "two", "2"), "@@file: N.txt\nx\n@@end", self.edit("n.txt", "x", "y"))
        self.assertEqual((res.changed, res.errors), (["N.txt", "a.py"], []))
        self.assertEqual(((self.root / "a.py").read_bytes(), (self.root / "N.txt").read_bytes()), (b"1\n2\n", b"y\n"))
        self.assertEqual(ws.revert(), ["N.txt", "a.py"])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".gemini-task", "a.py"])

    def test_linked_folder_follows_the_real_location(self):
        (self.root / "real").mkdir()
        (self.root / "real" / "a.txt").write_bytes(b"x\n")
        outside = Path(tempfile.mkdtemp(prefix="gdock-out-"))
        for link, target in (("link", self.root / "real"), ("out", outside)):
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / link), str(target)], check=True, capture_output=True)
        _, res = self.apply("@@file: link/a.txt\ny\n@@end", allow=["link/**"])
        self.assertIn("allowed scope", res.errors[0])
        _, res = self.apply("@@file: out/a.txt\ny\n@@end")
        self.assertIn("leaves the project", res.errors[0])
        ws, res = self.apply("@@file: link/a.txt\ny\n@@end")
        self.assertEqual(res.changed, ["real/a.txt"])
        ws.revert()
        self.assertEqual((self.root / "link" / "a.txt").read_bytes(), b"x\n")

    def test_check_output_hides_secrets_and_never_hangs(self):
        ws = Workspace(self.root, self.task)
        with mock.patch.dict(os.environ, {"MY_API_KEY": "hunter2hunter2"}):
            ok, out = ws.run_check(f'"{sys.executable}" -c "import os; print(os.environ[\'MY_API_KEY\'], \'ghp_\' + \'a\' * 36)"', 30)
        self.assertTrue(ok and "<MY_API_KEY> <secret>" in out, out)
        began = time.time()
        ok, out = ws.run_check('start /b ping -n 6 127.0.0.1', 30)  # leaves a program running that holds the output
        self.assertTrue(ok and time.time() - began < 4, out)
        self.assertIn("stopped after", ws.run_check("ping -n 30 127.0.0.1", 1)[1])
        self.assertIn("cancelled", ws.run_check("ping -n 30 127.0.0.1", 30, lambda: True)[1])

    def test_globs(self):
        self.assertTrue(matches("src/a/b.py", ["src"]) and matches("src/a/b.py", ["src/**/*.py"]) and matches("src/b.py", ["src/**/*.py"]))
        self.assertFalse(matches("src2/a.py", ["src"]) or matches("src/a/b.py", ["src/*.py"]))

    def test_pack_respects_secrets_and_budget(self):
        for name, body in {"a.py": "a" * 50, "b.py": "b" * 500, ".env": "KEY=1"}.items():
            (self.root / name).write_text(body)
        text, included, notes = Workspace(self.root, self.task).pack([".env", "*.py", "nope.py"], 300)
        self.assertEqual(included, ["a.py"])
        self.assertNotIn("KEY", text)
        self.assertEqual(len(notes), 3)


class EngineTests(unittest.TestCase):
    """Whole tasks against the simulated window."""

    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp(prefix="gdock-db-")) / "s.db")
        patches = [mock.patch.object(gemini, "app_path", lambda: Path("x")), mock.patch.object(gemini.Ui, "ready", _quick_ready)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.workers = []

    def project(self, content="x = 1\n"):
        root = Path(tempfile.mkdtemp(prefix="gdock-proj-"))
        (root / "a.py").write_text(content, newline="\n")
        return root

    def start(self, page):
        def worker(task):
            w = engine.Worker(self.store, task["task_id"], gemini.Driver(task["surface"], self.store, page.bridge), pace=0.01)
            th = threading.Thread(target=w.run, daemon=True)
            th.start()
            self.workers.append(th)
        return worker

    def run_task(self, page, root=None, **kw):
        root = root or self.project()
        out = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=self.start(page), **{"surface": "app", "files": ["a.py"], **kw})
        return root, api.wait(self.store, out["task_id"], 40)

    def test_edit_checks_and_rework(self):
        """First answer fails the check, the failure goes back to the same conversation, the second passes."""
        def answer(msg, cid):
            value = 2 if "acceptance checks fail" in msg else 3
            before = 3 if value == 2 else 1
            return f"{block(f'@@edit: a.py{chr(10)}<<<<<<< SEARCH{chr(10)}x = {before}{chr(10)}======={chr(10)}x = {value}{chr(10)}>>>>>>> REPLACE{chr(10)}@@end')}\n{REPORT}\n{done(msg)}"
        page = FakeGemini(answer)
        root, out = self.run_task(page, checks=[PASS])
        self.assertEqual(out["state"], "done", out)
        self.assertEqual((root / "a.py").read_text(), "x = 2\n")
        self.assertEqual(len({cid for cid, _ in page.sent}), 1)
        self.assertEqual(len(page.sent), 2)
        first = page.sent[0][1]
        for part in ("一个小项目", "把 x 改成 2", "只改 a.py", "a.py 里 x == 2", "x = 1", PASS):
            self.assertIn(part, first)
        self.assertEqual(api.revert(self.store, out["task_id"])["restored"], ["a.py"])
        self.assertEqual((root / "a.py").read_text(), "x = 1\n")

    def test_need_files_then_followup_stays_in_conversation(self):
        def answer(msg, cid):
            if "round=1]" in msg:
                return f"{block('@@need' + chr(10) + 'a.py' + chr(10) + '@@end')}\n{done(msg)}"
            return f"{REPORT}\n{done(msg)}"
        page = FakeGemini(answer)
        root, out = self.run_task(page, files=[])
        self.assertEqual(out["state"], "done")
        self.assertIn("x = 1", page.sent[1][1])
        # another task moves the window to a different conversation before the follow-up
        self.run_task(page, root=self.project("y = 1\n"))
        again = api.followup(self.store, out["task_id"], "再检查一遍", worker=self.start(page))
        self.assertEqual(api.wait(self.store, again["task_id"], 40)["state"], "done")
        self.assertEqual(page.sent[-1][0], page.sent[0][0])
        self.assertNotEqual(page.sent[0][0], page.sent[2][0])

    def test_parallel_tasks_do_not_mix(self):
        def answer(msg, cid):
            name = "one" if "项目一" in msg else "two"
            return f"{block(f'@@file: out.txt{chr(10)}{name}{chr(10)}@@end')}\n{REPORT}\n{done(msg)}"
        page = FakeGemini(answer, busy_polls=6)
        roots = [self.project(), self.project()]
        ids = [api.dispatch(self.store, dir=str(r), brief={**BRIEF, "background": b}, surface="app", worker=self.start(page))["task_id"]
               for r, b in zip(roots, ("项目一", "项目二"))]
        self.assertEqual([api.wait(self.store, i, 40)["state"] for i in ids], ["done", "done"])
        self.assertEqual([(r / "out.txt").read_text() for r in roots], ["one\n", "two\n"])
        self.assertEqual(len(page.sent), 2)

    def test_same_brief_is_not_sent_twice(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=30)
        root = self.project()
        kw = dict(dir=str(root), brief=BRIEF, surface="app", worker=self.start(page))
        first, second = api.dispatch(self.store, **kw), api.dispatch(self.store, **kw)
        self.assertEqual(first["task_id"], second["task_id"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(api.wait(self.store, first["task_id"], 40)["state"], "done")
        self.assertEqual(len(page.sent), 1)

    def test_crash_right_after_click_does_not_resend(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.fail_after_send = 1
        _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))

    def test_old_conversation_is_found_again(self):
        """The worker died right after the click and other chats pushed that conversation down the sidebar."""
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.fail_after_send = 1

        def bury(p):
            for n in range(6):
                p.conversations[f"{n + 100:016x}"] = [["someone else's chat", "ok", 0]]
            p.current = f"{105:016x}"
        with mock.patch.object(gemini.Ui, "find_round", _once_before(gemini.Ui.find_round, lambda: bury(page))):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))

    def test_unclear_send_asks_instead_of_sending_twice(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.fail_after_send = 1
        hidden = {}

        def hide():
            hidden.update(page.conversations)
            page.conversations.clear()
            page.current = None
        with _short_waits(), mock.patch.object(gemini.Ui, "find_round", _once_before(gemini.Ui.find_round, hide)):
            _, out = self.run_task(page)
            self.assertEqual((out["state"], len(page.sent)), ("needs_human", 1))
            self.assertIn(f"[GDOCK task={out['task_id']} round=1]", out["action_required"])
            page.conversations.update(hidden)
            page.current = next(iter(hidden))  # the person opens it
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual(len(page.sent), 1)

    def test_unclear_followup_is_not_sent_twice(self):
        """The conversation is open, but the message we may have sent does not show."""
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        _, out = self.run_task(page)
        page.fail_after_send, lost = 1, []
        with _short_waits(), mock.patch.object(gemini.Ui, "find_round", _once_before(gemini.Ui.find_round, lambda: lost.append(page.conversations[page.current].pop()))):
            api.followup(self.store, out["task_id"], "继续", worker=self.start(page))
            res = api.wait(self.store, out["task_id"], 40)
            self.assertEqual((res["state"], len(page.sent)), ("needs_human", 2))
            page.conversations[page.current].append(lost[0])
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual(len(page.sent), 2)

    def test_followup_that_shows_up_late_is_not_sent_twice(self):
        """After a crash the old history shows first, with our text still in the box; then the sent message appears."""
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        _, out = self.run_task(page)
        page.fail_after_send = 1
        real, state = gemini.Ui.find_round, {}

        def find_round(ui, *a, **kw):
            if not state:
                state["turn"] = page.conversations[page.current].pop()
                page.draft = state["turn"][0]
                found = real(ui, *a, **kw)
                page.draft = ""
                page.conversations[page.current].append(state["turn"])
                return found
            return real(ui, *a, **kw)
        with mock.patch.object(gemini.Ui, "find_round", find_round):
            api.followup(self.store, out["task_id"], "继续", worker=self.start(page))
            self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")
        self.assertEqual(len(page.sent), 2)

    def test_account_stays_fixed_before_the_first_message(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")

        def switch(p):
            p.account = "other@example.com"
        page.on_fill = switch
        _, out = self.run_task(page)
        self.assertEqual((out["state"], page.sent), ("needs_human", []))
        page.account = "tester@example.com"
        self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")

    def test_recovery_checks_the_account(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.fail_after_send = 1
        with mock.patch.object(gemini.Ui, "find_round", _once_before(gemini.Ui.find_round, lambda: setattr(page, "account", "other@example.com"))):
            _, out = self.run_task(page)
            self.assertEqual((out["state"], len(page.sent)), ("needs_human", 1))
            self.assertIn("另一个账号", out["action_required"])
            page.account = "tester@example.com"
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")

    def test_frozen_worker_lines_up_again(self):
        """The computer slept: the lease ran out, but nobody took the task over."""
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=8)
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=self.start(page))
        while not page.sent:
            time.sleep(0.02)
        owner = self.store.get(out["task_id"])["owner"]
        self.store.update(out["task_id"], heartbeat=time.time() - LEASE_SECONDS - 1)
        with self.assertRaises(LeaseLost):
            self.store.update(out["task_id"], owner, heartbeat=time.time())
        self.workers[0].join(40)  # only look, do not call wait: that would start a replacement
        self.assertEqual(self.store.get(out["task_id"])["state"], "done")
        self.assertEqual((len(page.sent), self.store.get(out["task_id"])["respawns"]), (1, 1))

    def test_cancel_after_the_worker_died_while_writing(self):
        root = self.project("old\n")
        out = api.dispatch(self.store, dir=str(root), brief=BRIEF, surface="app", worker=lambda t: None)
        stage = root / ".gemini-task" / out["task_id"] / "round-1.stage"
        stage.mkdir()
        (stage / "0.old").write_bytes(b"old\n")
        (stage / "0.new").write_bytes(b"new\n")
        (stage / "plan.json").write_text('[{"path": "a.py", "first": true}]')
        (stage / "begun").write_text("1")
        (root / "a.py").write_bytes(b"new\n")
        self.assertEqual(api.cancel(self.store, out["task_id"])["state"], "cancelled")
        self.assertEqual((root / "a.py").read_bytes(), b"old\n")

    def test_person_switching_chats_while_we_type(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.conversations["f" * 16] = [["private chat", "ok", 0]]
        page.on_fill = lambda p: setattr(p, "current", "f" * 16)
        _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent), len(page.conversations["f" * 16])), ("done", 1, 1))
        page.on_fill = lambda p: setattr(p, "current", "f" * 16)
        api.followup(self.store, out["task_id"], "继续", worker=self.start(page))
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")
        self.assertEqual((page.sent[0][0], len(page.conversations["f" * 16])), (page.sent[1][0], 1))

    def test_window_is_put_back_after_the_bridge_died(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.parked, page.die_parked = 1, 1
        _, out = self.run_task(page)
        self.assertEqual((out["state"], page.at_edge), ("done", False))
        self.assertGreater(page.parked, 2)

    def test_revived_task_queues_for_its_folder(self):
        root = self.project()
        ids = [api.dispatch(self.store, dir=str(root), brief={**BRIEF, "goal": g}, surface="app", worker=lambda t: None)["task_id"] for g in ("一", "二")]
        self.assertTrue(self.store.take_lease(ids[0], "A"))
        self.assertEqual(self.store.claim_slot(ids[0], "A", 2), "")
        self.store.update(ids[0], heartbeat=time.time() - LEASE_SECONDS - 1, deadline=1000.0)
        self.assertTrue(self.store.take_lease(ids[1], "B"))
        self.assertEqual(self.store.claim_slot(ids[1], "B", 2), "")
        self.assertEqual(self.store.revive(ids[0], 5), "start")
        self.assertGreater(self.store.get(ids[0])["deadline"], 1000 + LEASE_SECONDS)
        self.assertTrue(self.store.take_lease(ids[0], "A2"))
        self.assertIn("同一个目录", self.store.claim_slot(ids[0], "A2", 2))

    def test_same_files_spelled_differently(self):
        root = self.project()
        kw = dict(dir=str(root), surface="app", worker=lambda t: None)
        first = api.dispatch(self.store, brief=BRIEF, files=["src/b.py", "a.py"], allow=["src/**"], **kw)
        second = api.dispatch(self.store, brief=BRIEF, files=["./A.py", "src\\b.py"], allow=["src\\**"], **kw)
        self.assertEqual(first["task_id"], second["task_id"])
        (root / "src").mkdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "link"), str(root / "src")], check=True, capture_output=True)
        third = api.dispatch(self.store, brief=BRIEF, files=["a.py", "link/b.py"], allow=["src/**"], **kw)
        self.assertEqual(first["task_id"], third["task_id"])

    def test_two_followups_at_once(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        root, out = self.run_task(page)
        real = self.store.reopen

        def reopen(*a, **kw):  # the second caller gets in between writing and reopening
            self.store.reopen = real
            api.followup(self.store, out["task_id"], "乙的追问", worker=lambda t: None)
            return real(*a, **kw)
        self.store.reopen = reopen
        with self.assertRaises(GdockError):
            api.followup(self.store, out["task_id"], "甲的追问", worker=self.start(page))
        folder = root / ".gemini-task" / out["task_id"]
        prompts = list(folder.glob("round-2.prompt*"))
        self.assertEqual([p.name for p in prompts], [self.store.get(out["task_id"])["options"]["prompts"]["2"]])
        self.assertIn("乙的追问", prompts[0].read_text("utf-8"))

    def test_relative_or_missing_folder_is_refused(self):
        for bad in ("", "  ", ".", "src"):
            with self.assertRaises(BadRequest):
                api.dispatch(self.store, dir=bad, brief=BRIEF, worker=lambda t: None)

    def test_browser_windows_belong_to_a_profile(self):
        for aumid, profile, want in (("Chrome.gemini.gooe.com_/app.UserData.Profile3", "Profile 3", True), ("Chrome.gemini.gooe.com_/app.UserData.Profile3", "Profile 13", False),
                                     ("Chrome.gemini.google.com_/app", "Profile 3", False), ("Chrome.gemini.google.com_/app", "Default", True), ("Chrome.UserData.Profile2", "", True),
                                     ("", "Profile 3", False), ("Chrome.UserData.Profile3", "Profile 3", False), ("Chrome", "Default", False),
                                     ("Chrome.gemini.gooe.com_/app.UserData.Pofile12345", "Profile 12345", True), ("Chrome.gemini.gooe.com_/app.UserData.Profile3", "Profile 12345", False)):
            self.assertEqual(gemini.owns_profile(aumid, profile), want, (aumid, profile))

    def test_lost_click_is_sent_again(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.lose_clicks = 1
        with _short_waits():
            _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))

    def test_dead_worker_is_replaced(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=lambda t: None)
        self.assertEqual(api.wait(self.store, out["task_id"], 0.2)["state"], "queued")
        self.store.update(out["task_id"], owner="dead", heartbeat=time.time() - LEASE_SECONDS - 1)
        self.assertEqual(self.store.revive(out["task_id"], 5), "start")
        self.assertEqual(self.store.revive(out["task_id"], 5), "")  # only one caller may restart it
        self.store.update(out["task_id"], heartbeat=time.time() - LEASE_SECONDS - 1)
        api.status(self.store, worker=self.start(page))  # looking at the list is enough
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")

    def test_stops_without_done_is_nudged(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}" if "stopped before finishing" in m else None)
        _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent)), ("done", 2))

    def test_dialog_waits_for_the_person(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.dialog = "要同意条款吗"
        _, out = self.run_task(page)
        self.assertEqual(out["state"], "needs_human")
        self.assertIn("要同意条款吗", out["action_required"])
        page.dialog = ""
        self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")

    def test_leaves_the_persons_draft_alone(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.draft = "我自己正在写的话"
        root = self.project()
        out = api.dispatch(self.store, dir=str(root), brief=BRIEF, surface="app", worker=self.start(page))
        time.sleep(0.6)
        self.assertEqual((page.draft, page.sent), ("我自己正在写的话", []))
        page.draft = ""
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")

    def test_waits_while_the_person_uses_the_window(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.foreground, page.idle_ms = True, 0
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=self.start(page))
        time.sleep(0.6)
        self.assertEqual(page.sent, [])
        page.foreground = False
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")

    def test_wrong_account_is_not_used(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        _, out = self.run_task(page)
        page.account = "other@example.com"
        sent = len(page.sent)
        api.followup(self.store, out["task_id"], "继续", worker=self.start(page))
        res = api.wait(self.store, out["task_id"], 40)
        self.assertEqual((res["state"], len(page.sent)), ("needs_human", sent))
        api.cancel(self.store, out["task_id"])

    def test_cancel_stops_generation(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=10 ** 6)
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=self.start(page))
        while not page.sent:
            time.sleep(0.02)
        self.assertEqual(api.cancel(self.store, out["task_id"])["state"], "cancelled")
        self.assertEqual(page.conversations[page.current][-1][2], 0)

    def test_proposal_mode_writes_nothing(self):
        page = FakeGemini(lambda m, c: f"{block('@@file: a.py' + chr(10) + 'x = 9' + chr(10) + '@@end')}\n{REPORT}\n{done(m)}")
        root, out = self.run_task(page, apply=False)
        self.assertEqual((out["state"], (root / "a.py").read_text()), ("done", "x = 1\n"))
        self.assertIn("x = 9", (Path(out["result_path"]).parent / "proposed/changes.txt").read_text("utf-8"))


def _short_waits():
    real = gemini.Ui.until
    return mock.patch.object(gemini.Ui, "until", lambda s, t, timeout, step=0.15: real(s, t, min(timeout, 0.3), 0.01))


def _once_before(method, action):
    pending = [action]

    def wrapped(*a, **kw):
        if pending:
            pending.pop()()
        return method(*a, **kw)
    return wrapped


def _quick_ready(self):
    page = self.read()
    if page.dialog:
        raise gemini.NeedsHuman(page.dialog)
    return page


def _until_final(store, task_id, limit=40):
    end = time.time() + limit
    while time.time() < end:
        out = api.wait(store, task_id, 1)
        if out["state"] not in ("queued", "running", "needs_human"):
            return out
        time.sleep(0.1)
    return out


class BridgeTests(unittest.TestCase):
    def test_a_stuck_bridge_is_given_up(self):
        """It neither reads nor answers; a long message would block on the pipe."""
        bridge = Bridge(Path(sys.executable), "-c", "import time; time.sleep(60)")
        began = time.time()
        with self.assertRaises(BridgeDead):
            bridge.call("set_value", timeout=1, text="x" * 2_000_000)
        self.assertLess(time.time() - began, 10)
        bridge.close()


class SetupTests(unittest.TestCase):
    E = {"command": "py", "args": ["mcp"]}

    def test_codex_tables_around_ours_survive(self):
        old = 'model = "x"\n[mcp_servers.geminidock] # mine\ncommand = "old"\nargs = [\n  "a",\n]\n  [mcp_servers.other]\n  command = "keep"\n'
        new = setup._codex(old, self.E)
        self.assertEqual(new.count("geminidock"), 1)
        self.assertIn('  [mcp_servers.other]\n  command = "keep"', new)
        self.assertNotIn("old", new)
        self.assertEqual(setup._codex(new, self.E), new)

    def test_codex_settings_the_person_added_survive(self):
        new = setup._codex('[mcp_servers.geminidock]\ncommand = "old"\nenabled = false\nenv_vars = ["A"]\n[mcp_servers.geminidock.env]\nX = "1"\n', self.E)
        self.assertIn('"enabled" = false\n"env_vars" = ["A"]', new)
        self.assertIn('[mcp_servers.geminidock.env]\nX = "1"', new)

    def test_codex_config_it_cannot_edit_is_left_alone(self):
        for old in ('mcp_servers = { geminidock = { command = "x" } }\n', 'mcp_servers = { other = { command = "x" } }\n', 'broken = \n', 'mcp_servers.geminidock.command = "x"\n'):
            with self.assertRaises(GdockError):
                setup._codex(old, self.E)


class McpTests(unittest.TestCase):
    def test_bad_requests_do_not_end_the_server(self):
        bad = [None, 5, {"id": 1}, {"id": 2, "method": "initialize", "params": [1]}, {"id": 3, "method": "tools/call", "params": {"name": "nope"}}, {"id": 5, "method": "tools/call", "params": {"name": []}},
               {"id": 4, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}]
        proc = subprocess.run([sys.executable, str(HERE.parent / "geminidock.py"), "mcp"], input=b"oops\n" + b"\n".join(json.dumps(b).encode() for b in bad) + b"\n", capture_output=True, timeout=30)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["error"]["code"] for r in replies if r["id"] is None], [-32700, -32600, -32600])
        by_id = {r["id"]: r for r in replies if r["id"] is not None}
        self.assertEqual([by_id[n]["error"]["code"] for n in (1, 2, 3, 5)], [-32600, -32602, -32602, -32602])
        self.assertEqual(by_id[4]["result"]["protocolVersion"], "2025-06-18")

    def test_arguments_are_checked(self):
        store = Store(Path(tempfile.mkdtemp(prefix="gdock-db-")) / "s.db")
        for name, args in (("dispatch", {**BRIEF}), ("dispatch", {**BRIEF, "dir": str(HERE), "apply": "false"}), ("wait", {}), ("status", {"nope": 1}), ("dispatch", {**BRIEF, "dir": str(HERE), "files": [42]})):
            with self.assertRaises(BadRequest):
                mcp.call_tool(store, name, args)
    def test_handshake_and_errors(self):
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "dispatch", "arguments": {"dir": str(HERE), "goal": "只有目标"}}}]
        proc = subprocess.Popen([sys.executable, str(HERE.parent / "geminidock.py"), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        for m in msgs:
            proc.stdin.write(json.dumps(m, ensure_ascii=False).encode() + b"\n")
        proc.stdin.flush()
        replies = {r["id"]: r for r in (json.loads(proc.stdout.readline()) for _ in range(3))}
        proc.stdin.close()
        proc.wait(10)
        proc.stdout.close()
        self.assertIn("background", replies[1]["result"]["instructions"])
        self.assertEqual({t["name"] for t in replies[2]["result"]["tools"]}, {t["name"] for t in mcp.TOOLS})
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertIn("背景", replies[3]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
