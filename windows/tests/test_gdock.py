import atexit
import contextlib
import hashlib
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

from fake_gemini import REPORT, FakeBridge, FakeGemini, block, done  # noqa: E402
from gdock import accounts, api, engine, gemini, mcp, setup, store, workspace  # noqa: E402
from gdock.bridge import Bridge, BridgeDead  # noqa: E402
from gdock.errors import BadRequest, GdockError, LeaseLost  # noqa: E402
from gdock.page import decode_code, read_page  # noqa: E402
from gdock.protocol import check_brief, parse_answer, parse_brief  # noqa: E402
from gdock.store import LEASE_SECONDS, Store  # noqa: E402
from gdock.workspace import Workspace, matches  # noqa: E402

REAL_READY = gemini.Ui.ready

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

    def test_plan_and_model(self):
        """Wordings seen on real accounts."""
        foot = lambda name: {"i": 1, "type": "link", "name": name, "cls": "mavatar-footer-left"}  # noqa: E731
        top = lambda name: {"i": 0, "type": "button", "name": name, "cls": "gb_C"}  # noqa: E731
        for items, plan in (([foot("Google 账号：T (a@b.com) Ultra")], "Ultra"), ([top("Google Account: T \n(a@b.com), Google membership"), foot("Google Account: T (a@b.com) Pro")], "Pro"),
                            ([top("Google 帐户： T \n(a@b.com)"), foot("Google Account: T (a@b.com)")], "Free"), ([top("Google 账号： T \n(a@b.com), Google One 会员"), foot("Google 账号：T (a@b.com)")], "Paid"),
                            ([top("Google Account: T (a@b.com), Google membership")], "")):
            page = read_page(items)
            self.assertEqual((page.plan, page.account_label), (plan, "a***@b.com"), items)
        self.assertEqual([accounts.rank(p) for p in ("Google AI Ultra", "Pro", "Plus", "Paid", "Free", "")], [4, 3, 2, 1, 0, 0])
        for name, model in (("打开模式选择器，当前模式为“Carbon”", "Carbon"), ("打开模式选择器，当前设置为自动", "自动"), ("Open mode picker, currently Gemini Neon", "Gemini Neon")):
            self.assertEqual(read_page([{"i": 0, "type": "button", "name": name}]).model, model)

    def test_sidebar_over_the_conversation(self):
        items = [{"i": 0, "type": "group", "name": "Side Navigation", "cls": "mat-drawer mat-drawer-over"}, {"i": 1, "type": "button", "name": "Close sidebar", "expand": 1}]
        self.assertEqual(read_page(items).covered_by, 1)
        self.assertIsNone(read_page(items[1:]).covered_by)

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


class TaskCase(unittest.TestCase):
    """Whole tasks against the simulated window."""

    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp(prefix="gdock-db-")) / "s.db")
        patches = [mock.patch.object(gemini, "app_path", lambda: Path("x")), mock.patch.object(gemini, "browser_profiles", lambda: []), mock.patch.object(gemini.Ui, "ready", _quick_ready)]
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


class EngineTests(TaskCase):
    def test_edit_checks_and_rework(self):
        """First answer fails the check, the failure goes back to the same conversation, the second passes."""
        def answer(msg, cid):
            value = 2 if "but these acceptance checks fail" in msg else 3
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

    def test_failures_from_before_the_task_are_not_sent_back(self):
        """Seen on a real project: two tests that always failed on this computer sent finished work back twice, then failed it."""
        def answer(msg, cid):
            return f"{block(f'@@edit: a.py{chr(10)}<<<<<<< SEARCH{chr(10)}x = 1{chr(10)}======={chr(10)}x = 2{chr(10)}>>>>>>> REPLACE{chr(10)}@@end')}\n{REPORT}\n{done(msg)}"
        for breaks, brief_names_it, want, sends in ((False, False, "done", 1), (True, False, "failed", 4), (False, True, "failed", 4)):
            root = self.project()
            (root / "check.py").write_text(
                "import sys, a\nfails = ['tests/t.py::test_old']\n"
                f"if a.x == 2 and {breaks}: fails.append('tests/t.py::test_new')\n"
                "print('\\n'.join(f'FAILED {f} - boom' for f in fails)); sys.exit(1)\n")
            page = FakeGemini(answer)
            brief = {**BRIEF, "goal": "把 x 改成 2" + ("，并修好 test_old" if brief_names_it else "")}
            out = api.dispatch(self.store, dir=str(root), brief=brief, worker=self.start(page), surface="app", files=["a.py"], checks=[f'"{sys.executable}" check.py'])
            out = api.wait(self.store, out["task_id"], 40)
            self.assertEqual((out["state"], len(page.sent)), (want, sends), (breaks, brief_names_it))
            self.assertIn("tests/t.py::test_old", page.sent[0][1])  # told before it started
            if want == "done":
                self.assertIn("任务开始前就失败", out["result"])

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


class AccountTests(TaskCase):
    """Tasks that leave the account open."""

    ALL = {"app": "app", "default": "web:Default", "p1": "web:Profile 1", "p3": "web:Profile 3"}

    def setUp(self):
        super().setUp()
        for target, name, value in ((accounts, "surfaces", lambda: list(self.ALL.values())), (gemini, "owns_profile", lambda *a: True), (gemini, "browser_path", lambda: Path("chrome.exe"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def plans(self, **plans):
        """app="Pro", default="Ultra", … as if a scan had found them, each signed in as <name>@x.com."""
        for name, plan in plans.items():
            accounts.remember(self.store, self.ALL[name], ready=True, problem="", plan=plan, task_mode=True, account=_account(name), enrolled=_account(name), scanned=1.0)
            self.store.kv_set(f"hwnd:{self.ALL[name]}", "7")
        self.store.kv_set("account-scanned", "1")

    def choices(self, mode="task"):
        return list(accounts.view(self.store).choices(mode))

    def add(self, **kw):
        out = api.dispatch(self.store, dir=str(self.project()), brief={**BRIEF, "goal": f"{self.id()} {time.time_ns()}"}, worker=lambda t: None, **kw)
        self.store.take_lease(out["task_id"], "w")
        return out["task_id"]

    def claim(self, task_id):
        """Ask for a slot once. Returns the account, or what the task waits for."""
        why = self.store.claim_slot(task_id, "w", 2, lambda kv: accounts.View(kv, accounts.surfaces()))
        return why or self.store.get(task_id)["surface"]

    def test_best_plan_first_then_the_least_busy(self):
        self.plans(app="Pro", default="Ultra", p1="Plus", p3="Ultra")
        self.assertEqual([self.claim(self.add()) for _ in range(7)],
                         ["web:Default", "web:Profile 3", "web:Default", "web:Profile 3", "app", "app", "web:Profile 1"])

    def test_accounts_that_do_not_count(self):
        self.plans(app="Ultra", default="Ultra", p1="Pro", p3="Pro")
        accounts.remember(self.store, "web:Default", **_signed_in("app"))
        accounts.remember(self.store, "web:Profile 1", task_mode=False)
        self.assertEqual(self.choices(), ["app", "web:Profile 3"])
        self.assertEqual(self.choices("chat"), ["app", "web:Profile 1", "web:Profile 3"])
        accounts.switch(self.store, "web:Profile 3", False)
        accounts.remember(self.store, "app", ready=False, problem="没登录")
        self.assertEqual(self.choices(), ["web:Default"])
        with mock.patch.object(accounts, "RETRY_AFTER", -1):
            self.assertIn("app", self.choices())
        states = {a["surface"]: a["state"] for a in accounts.listing(self.store)}
        self.assertEqual((states["app"], states["web:Default"], states["web:Profile 3"]), ("没登录", "可用", "已停用"))

    def test_one_google_account_in_two_windows_has_one_limit(self):
        self.plans(app="Ultra", default="Ultra", p3="Pro")
        accounts.remember(self.store, "web:Default", **_signed_in("app"))
        self.assertEqual([self.claim(self.add(surface="web:Default")) for _ in range(2)], ["web:Default"] * 2)
        self.assertEqual(self.claim(self.add()), "web:Profile 3")
        self.assertIn("已有 2 个任务", self.claim(self.add(surface="app")))

    def test_nobody_is_held_up_or_overtaken(self):
        self.plans(app="Ultra", p1="Pro")
        accounts.remember(self.store, "web:Profile 1", task_mode=False)
        running = [self.add() for _ in range(2)]
        self.assertEqual([self.claim(t) for t in running], ["app"] * 2)
        waiting = self.add()
        self.assertIn("已有 2 个任务", self.claim(waiting))
        self.assertEqual(self.claim(self.add(mode="chat")), "web:Profile 1")  # could not have served the one before it
        late = self.add(surface="app")
        self.store.update(running[0], state="done")
        self.assertIn("前面还有 1 个任务", self.claim(late))
        self.assertEqual(self.claim(self.add(mode="chat")), "前面还有 2 个任务")  # both could start, and want the same accounts
        self.assertEqual(self.claim(waiting), "app")

    def test_a_late_task_does_not_push_out_an_earlier_one(self):
        self.plans(app="Pro", default="Pro")
        self.claim(self.add(surface="app"))
        first, second, third = self.add(), self.add(surface="app"), self.add()
        self.assertIn("前面还有", self.claim(third))
        self.assertIn("前面还有", self.claim(second))
        self.assertEqual([self.claim(t) for t in (first, second, third)], ["web:Default", "app", "web:Default"])

    def test_switched_off_accounts_are_never_used(self):
        self.plans(app="Ultra")
        task = self.add()
        accounts.switch(self.store, "app", False)  # after the dispatch, before its turn
        self.assertEqual(self.claim(task), store.NO_ACCOUNT)
        with self.assertRaises(GdockError) as cm:
            self.add()
        self.assertIn("app 已停用", str(cm.exception))
        self.store.kv_set("account-scanned", "")  # a first scan that is not finished yet
        with self.assertRaises(GdockError):
            self.add()
        accounts.switch(self.store, "app", True)
        accounts.switch(self.store, "web:Profile 3", False)
        with mock.patch.object(gemini, "app_path", lambda: None), self.assertRaises(GdockError):
            self.add()  # plain "web" may well be Profile 3

    def test_switched_off_after_a_crash(self):
        self.plans(app="Pro", default="Ultra")
        task = self.add()
        self.assertEqual(self.claim(task), "web:Default")
        accounts.switch(self.store, "web:Default", False)
        for sending, want in ((0, "app"), (1, "web:Default")):  # with the click recorded it has to look there first
            self.store.update(task, surface="web:Default", state="running", sending=sending, heartbeat=time.time() - LEASE_SECONDS - 1)
            self.assertEqual(self.store.revive(task, 5), "start")
            self.store.take_lease(task, "w")
            self.assertEqual(self.claim(task), want)

    def test_switched_off_while_queued_from_before_the_scan(self):
        task, named = self.add(), self.add(surface="app")
        self.assertEqual(self.store.get(task)["surface"], "app")
        self.plans(app="Ultra", default="Plus")
        accounts.switch(self.store, "app", False)
        self.assertEqual((self.claim(task), self.claim(named)), ("web:Default", "app"))

    def test_before_a_scan_notes_from_check_do_not_count(self):
        for name in ("app", "default"):
            accounts.remember(self.store, self.ALL[name], ready=True, account=_account("app"))
        self.assertEqual([self.claim(self.add(surface="web:Default")) for _ in range(2)], ["web:Default"] * 2)
        self.assertEqual(self.claim(self.add()), "app")

    def test_switched_off_at_the_last_moment(self):
        self.plans(app="Pro", default="Ultra")
        for step in ("while it waits", "while it types"):
            accounts.switch(self.store, "web:Default", True)
            off, good = self.page("default"), self.page("app")
            if step == "while it types":
                off.on_fill = lambda p: accounts.switch(self.store, "web:Default", False)
            else:
                off.draft = "还没发出的话"

                def later():
                    accounts.switch(self.store, "web:Default", False)
                    off.draft = ""
                threading.Timer(0.5, later).start()
            out, _ = self.run_auto({"app": good, "web:Default": off})
            self.assertEqual((out["state"], out["surface"], off.sent, off.draft, len(good.sent)), ("done", "app", [], "", 1), step)

    def test_switched_off_counts_when_the_browser_cannot_be_read(self):
        self.plans(app="Pro", default="Ultra")
        accounts.switch(self.store, "web:Default", False)
        with mock.patch.object(accounts, "surfaces", lambda: ["app"]):
            self.assertTrue(accounts.view(self.store).barred("web:Default"))

    def test_only_its_own_draft_is_cleared(self):
        page = self.page("app")
        with gemini.Driver("app", self.store, page.bridge).session() as ui:
            for draft, left in (("[GDOCK task=other round=1] x", "[GDOCK task=other round=1] x"), ("[GDOCK task=mine round=1] x", "")):
                page.draft = draft
                ui.drop_draft(ui.read(), "mine", 1)
                self.assertEqual(page.draft, left)

    def test_switched_off_while_it_was_unclear_whether_it_was_sent(self):
        self.plans(app="Pro", default="Ultra")
        off, good = self.page("default"), self.page("app")
        task = self.add(files=["a.py"])
        self.claim(task)
        off.draft = (Path(self.store.get(task)["task_dir"]) / "round-1.prompt.md").read_text("utf-8")
        self.store.update(task, sending=1, owner="", heartbeat=0)
        accounts.switch(self.store, "web:Default", False)
        driver = gemini.Driver("web:Default", self.store)
        driver._factory = lambda: _BridgeBySurface(driver, {"app": good, "web:Default": off})
        self.assertEqual(engine.Worker(self.store, task, driver, pace=0.01).run(), "done")
        self.assertEqual((off.sent, off.draft, len(good.sent)), ([], "", 1))

    def test_asking_again_finds_the_running_task(self):
        self.plans(app="Ultra")
        root = self.project()
        first = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=lambda t: None)
        accounts.remember(self.store, "app", ready=False, problem="confirm")
        again = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=lambda t: None)
        self.assertEqual((again["task_id"], again["duplicate"]), (first["task_id"], True))

    def test_without_a_scan_nothing_changes(self):
        accounts.remember(self.store, "web:Profile 3", ready=True, plan="Ultra", task_mode=True, account="x")  # someone only ran `check`
        self.assertEqual(api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, worker=lambda t: None)["surface"], "app")
        self.plans(app="Pro")
        self.assertEqual(self.choices(), ["app"])
        self.assertIn("web:Profile 3", accounts.view(self.store).unscanned())

    def run_auto(self, pages, **kw):
        """`pages`: the fake page behind every account."""
        def worker(task):
            driver = gemini.Driver(task["surface"], self.store)
            driver._factory = lambda: _BridgeBySurface(driver, pages)
            threading.Thread(target=engine.Worker(self.store, task["task_id"], driver, pace=0.01).run, daemon=True).start()
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, files=["a.py"], worker=worker, **kw)
        return api.wait(self.store, out["task_id"], 40), worker

    @staticmethod
    def page(name):
        return FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", account=f"{name}@x.com")

    def test_free_accounts_are_not_used(self):
        self.plans(app="Free", default="Pro", p1="")
        self.assertEqual(self.choices(), ["web:Default"])
        with self.assertRaises(GdockError) as cm:
            self.add(surface="app")
        self.assertIn("免费", str(cm.exception))
        with mock.patch.object(accounts, "ALLOW_FREE", True):
            self.assertEqual(self.choices(), ["app", "web:Default", "web:Profile 1"])

    def test_best_model_is_chosen_before_sending(self):
        self.plans(app="Pro")
        for offered, want in (({"Hydrogen": True, "Neon": True, "Carbon": True}, "Carbon"), ({"Hydrogen": True, "Neon": True, "Carbon": False}, "Neon")):
            page = self.page("app")
            page.model, page.models = "Hydrogen", offered
            out, _ = self.run_auto({"app": page})
            self.assertEqual((out["state"], page.model, page.picker), ("done", want, False))

    def test_model_of_a_bigger_plan_is_declined_and_remembered(self):
        """Seen on a Pro account: choosing Carbon brings up "Unlock 4 Carbon", which is turned down."""
        self.plans(app="Pro")
        page = self.page("app")
        page.model, page.models, page.thinking = "Hydrogen", {"Hydrogen": True, "Neon": True, "Carbon": "upsell"}, "低"
        out, worker = self.run_auto({"app": page})
        self.assertEqual((out["state"], page.model, page.thinking, page.offer), ("done", "Neon", "高", False))
        self.assertEqual(accounts.view(self.store).rows["app"]["locked"], ["Carbon"])
        page.models["Carbon"] = "never asked again"
        page.model = "Hydrogen"
        api.followup(self.store, out["task_id"], "再来", worker=worker)
        self.assertEqual((_until_final(self.store, out["task_id"])["state"], page.model), ("done", "Neon"))

    def test_an_offer_left_on_the_page_is_turned_down(self):
        page = self.page("app")
        page.offer = True
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertIsNotNone(ui.ready().editor)
        self.assertFalse(page.offer)

    def test_offers_are_turned_down_but_consent_is_left_to_the_person(self):
        page = self.page("app")
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page.bridge).session() as ui:
            page.dialog, page.dialog_buttons = "解锁最适合你的 Gemini", ["不关联内容应用，直接使用", "继续"]
            self.assertIsNotNone(ui.ready().editor)
            self.assertEqual(page.answer_given, "不关联内容应用，直接使用")
            page.dialog, page.dialog_buttons, page.answer_given = "Hand off tasks to Gemini", ["No thanks", "Continue"], None
            with self.assertRaises(gemini.AccountBlocked) as cm:
                ui.ready()
            self.assertIn("Continue", str(cm.exception))
            self.assertEqual((page.answer_given, page.flashed), (None, 1))
            page.foreground, page.idle_ms = True, 0  # the person is at it: nothing is clicked for them
            page.dialog, page.dialog_buttons = "Unlock", ["Not now"]
            with self.assertRaises(gemini.AccountBlocked):
                ui.ready()
            self.assertIsNone(page.answer_given)

    def test_consent_is_given_only_when_allowed(self):
        page = self.page("app")
        page.dialog, page.dialog_buttons = "Hand off tasks to Gemini", ["No thanks", "Continue"]
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), mock.patch.object(gemini, "ACCEPT_CONSENT", True), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertIsNotNone(ui.ready().editor)
        self.assertEqual(page.answer_given, "Continue")

    def test_a_running_chat_of_the_person_is_not_left(self):
        page = self.page("app")
        page.conversations["0000000000000001"] = [["我自己的问题", "回答", 50]]
        page.current = "0000000000000001"
        with gemini.Driver("app", self.store, page.bridge).session() as ui, self.assertRaises(gemini.UserBusy):
            ui.start_conversation("task")
        self.assertEqual(page.current, "0000000000000001")

    def test_another_account_signed_in_is_noticed_before_the_page_changes(self):
        self.plans(app="Pro", default="Pro")
        accounts.remember(self.store, "app", **_signed_in("someone"))
        other, good = self.page("app"), self.page("default")
        other.conversations["0000000000000001"] = [["我自己的问题", "回答", 0]]
        other.current = "0000000000000001"
        with mock.patch.object(gemini.Ui, "describe", lambda ui: {"account": ui.read().account, "label": "", "plan": "Pro", "model": "", "task_mode": True, "conversation": ""}):
            out, _ = self.run_auto({"app": other, "web:Default": good})
        self.assertEqual((out["state"], out["surface"], other.current, other.sent), ("done", "web:Default", "0000000000000001", []))

    def test_account_without_the_models_is_left_out(self):
        self.plans(app="Ultra", default="Pro")
        poor, good = self.page("app"), self.page("default")
        poor.model, poor.models = "Hydrogen", {"Hydrogen": True, "Neon": "upsell", "Carbon": "missing"}
        out, _ = self.run_auto({"app": poor, "web:Default": good})
        self.assertEqual((out["state"], out["surface"], poor.sent, poor.offer), ("done", "web:Default", [], False))
        self.assertIn("套餐不够", accounts.view(self.store).why_not("app", "task"))

    def test_no_good_model_means_no_send(self):
        self.plans(app="Ultra", default="Pro")
        poor, good = self.page("app"), self.page("default")
        poor.model, poor.models = "Hydrogen", {"Hydrogen": True, "Neon": False, "Carbon": False}
        out, _ = self.run_auto({"app": poor, "web:Default": good})
        self.assertEqual((out["state"], out["surface"], poor.sent, poor.draft, len(good.sent)), ("done", "web:Default", [], "", 1))
        self.assertIn("Carbon或Neon", out["skipped_accounts"]["app"])

    def test_moves_on_before_the_first_message_only(self):
        self.plans(app="Pro", default="Ultra")
        good, bad = self.page("app"), self.page("default")
        bad.dialog = "Let's get started"
        out, worker = self.run_auto({"app": good, "web:Default": bad})
        self.assertEqual((out["state"], out["surface"], len(good.sent), bad.sent), ("done", "app", 1, []))
        self.assertIn("Let's get started", out["skipped_accounts"]["web:Default"])
        self.assertEqual(self.choices(), ["app"])
        good.dialog, bad.dialog = "confirm", ""  # from now on the task belongs to this account
        api.followup(self.store, out["task_id"], "再来", worker=worker)
        self.assertEqual(_until_human(self.store, out["task_id"])["state"], "needs_human")
        self.assertEqual(bad.sent, [])
        good.dialog = ""
        self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")

    def test_another_person_signed_in_since_the_scan(self):
        self.plans(app="Pro", default="Ultra")
        accounts.remember(self.store, "web:Default", **_signed_in("before"))
        mine, other = self.page("app"), self.page("default")
        with _short_waits():
            out, _ = self.run_auto({"app": mine, "web:Default": other})
        self.assertEqual((out["state"], out["surface"], other.sent), ("done", "app", []))
        self.assertEqual((self.choices(), accounts.view(self.store).unscanned()), (["app"], ["web:Default", "web:Profile 1", "web:Profile 3"]))

    def test_the_only_account_changed_hands(self):
        self.plans(default="Ultra")
        accounts.remember(self.store, "web:Default", **_signed_in("before"))
        page = self.page("default")
        with _short_waits(), mock.patch.object(engine, "HUMAN_WAIT", 0.2):
            out, _ = self.run_auto({"web:Default": page})
        self.assertEqual((out["state"], out["error"], page.sent), ("failed", "no_account", []))

    def test_every_account_that_blocks_asks_again(self):
        """Blocked on one account, moved on, blocked on the next: the caller has to hear about the second one too."""
        self.plans(app="Pro", default="Ultra")
        first, second = self.page("default"), self.page("app")
        first.lose_clicks, first.on_fill, second.dialog = 1, lambda p: setattr(p, "dialog", "one"), "two"
        with _short_waits():
            out, _ = self.run_auto({"web:Default": first, "app": second})
            self.assertEqual(out["state"], "needs_human")
            self.store.update(out["task_id"], sending=0)  # as if it was found not to be sent
            end = time.time() + 10
            while "two" not in self.store.get(out["task_id"])["message"] and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(_until_human(self.store, out["task_id"])["surface"], "app")
            second.dialog = ""
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")

    def test_second_window_of_the_same_account_steps_in(self):
        self.plans(app="Ultra", default="Ultra")
        accounts.remember(self.store, "web:Default", **_signed_in("app"))
        broken, page = self.page("app"), self.page("app")
        broken.down = 999
        with mock.patch.object(gemini.time, "sleep", lambda s: None):
            out, _ = self.run_auto({"app": broken, "web:Default": page})
        self.assertEqual((out["state"], out["surface"], len(page.sent)), ("done", "web:Default", 1))

    def test_task_mode_that_showed_up_later(self):
        self.plans(app="Ultra")
        accounts.remember(self.store, "app", task_mode=False)
        self.run_auto({"app": self.page("app")}, surface="app")
        self.assertEqual(self.choices(), ["app"])

    def test_blocked_while_sending_keeps_the_task_but_not_the_next_ones(self):
        """Seen on a real account: the first Task message brought up a consent dialog instead of being sent."""
        self.plans(app="Pro", default="Ultra")
        page = self.page("default")
        page.lose_clicks, page.on_fill = 1, lambda p: setattr(p, "dialog", "Hand off tasks to Gemini")
        with _short_waits():
            out, _ = self.run_auto({"web:Default": page, "app": None})
            self.assertEqual((out["state"], out["surface"], page.sent), ("needs_human", "web:Default", []))
            self.assertEqual(self.choices(), ["app"])
            page.dialog = ""
            out = _until_final(self.store, out["task_id"])
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))
        self.assertEqual(self.choices(), ["app", "web:Default"])

    def test_a_named_account_waits_and_is_reported_too(self):
        self.plans(app="Ultra", p3="Pro")
        page = self.page("app")
        page.dialog = "confirm"
        out, _ = self.run_auto({"app": page}, surface="app")
        self.assertEqual((out["state"], out["surface"], self.choices()), ("needs_human", "app", ["web:Profile 3"]))
        page.dialog = ""
        self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual(self.choices(), ["app", "web:Profile 3"])

    def test_a_short_window_failure_does_not_condemn_the_account(self):
        self.plans(app="Ultra", p3="Pro")
        page = self.page("app")
        with mock.patch.object(gemini.Ui, "open_conversation", _failing_first(gemini.Ui.open_conversation, 4)):
            out, worker = self.run_auto({"app": page})
            page.current = None
            api.followup(self.store, out["task_id"], "再来", worker=worker)
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual(self.choices(), ["app", "web:Profile 3"])

    def test_lease_lost_right_after_the_claim(self):
        """The computer slept between taking the slot and pointing the driver at it."""
        self.plans(app="Pro", default="Ultra")
        page, real = self.page("default"), self.store.claim_slot

        def claim(task_id, *a):
            why = real(task_id, *a)
            self.store.claim_slot = real
            self.store.update(task_id, heartbeat=time.time() - LEASE_SECONDS - 1)
            raise LeaseLost(why)
        self.store.claim_slot = claim
        out, _ = self.run_auto({"web:Default": page, "app": None})
        self.assertEqual((out["state"], out["surface"], len(page.sent)), ("done", "web:Default", 1))

    def test_scan_goes_on_where_it_stopped(self):
        looked = []

        def look(store, surface, enroll, limit):
            looked.append((surface, limit))
            accounts.remember(store, surface, ready=True, plan="Pro", task_mode=True, account=surface, enrolled=surface, scanned=time.time())
            return {"ready": True}
        accounts.switch(self.store, "web:Profile 1", False)
        self.assertEqual(accounts.scan(self.store, accounts.SCAN_ONE - 1, look), 2)  # no time for a second one
        self.assertEqual(self.choices(), [])
        accounts.remember(self.store, "web:Profile 3", ready=True)  # a task passing by is not a look
        self.assertEqual(accounts.scan(self.store, 1000, look), 0)
        self.assertEqual(looked, [(s, accounts.SCAN_ONE) for s in ("app", "web:Default", "web:Profile 3")])
        self.assertEqual(len(self.choices()), 3)
        self.assertEqual(accounts.scan(self.store, look=look), 0)
        self.assertEqual((len(looked), looked[-1][1]), (6, float("inf")))

    def test_scan_is_not_complete_while_a_window_is_busy(self):
        busy = {"ready": False, "busy": True, "problem": ""}
        self.assertEqual(accounts.scan(self.store, 1000, lambda *a, **kw: busy), 4)
        self.assertFalse(accounts.view(self.store).managed)
        self.assertEqual(accounts.scan(self.store, look=lambda *a, **kw: busy), 4)  # tries again, but not forever

    def test_a_look_that_tells_nothing_changes_nothing(self):
        self.plans(app="Ultra")
        before = accounts.view(self.store).rows["app"]
        with mock.patch.object(gemini.Driver, "session", side_effect=gemini.WindowBusy("busy")):
            self.assertFalse(accounts.inspect(self.store, "app", enroll=True)["ready"])
        self.assertEqual(accounts.view(self.store).rows["app"], before)
        seen = {"account": _account("app"), "label": "", "plan": "", "model": "", "task_mode": None, "conversation": "c1"}
        with mock.patch.object(gemini.Ui, "describe", lambda ui: seen), \
                mock.patch.object(gemini.Driver, "session", lambda d, **kw: contextlib.nullcontext(gemini.Ui(None, 7, "app"))):
            accounts.inspect(self.store, "app")
            self.assertEqual((accounts.view(self.store).rows["app"]["plan"], self.choices()), ("Ultra", ["app"]))
            seen.update(plan="Free")
            accounts.inspect(self.store, "app", limit=0)  # out of time, the plan may not have been painted yet
            self.assertEqual(accounts.view(self.store).rows["app"]["plan"], "Ultra")
            seen.update(account=_account("else"))
            accounts.inspect(self.store, "app")  # `check` on a window where someone else signed in
            self.assertEqual(self.choices(), [])
            seen.update(plan="Pro")
            accounts.inspect(self.store, "app", enroll=True)
            self.assertEqual(self.choices("chat"), ["app"])

    def test_only_an_untouched_window_is_closed(self):
        page = self.page("default")
        driver = gemini.Driver("web:Default", self.store, page.bridge)
        for used, draft, opened, closed in ((True, "", True, False), (False, "hi", True, False), (False, "", False, False), (False, "", True, True)):
            self.store.kv_set("hwnd:web:Default", "7")
            page.foreground, page.idle_ms, page.draft, page.closed = used, 0, draft, 0
            with driver.session() as ui:
                driver.opened = opened
                driver.close_window(ui)
            self.assertEqual((page.closed, self.store.kv_get("hwnd:web:Default")), (int(closed), "" if closed else "7"))


def _account(name):
    return hashlib.sha256(f"{name}@x.com".encode()).hexdigest()[:12]


def _signed_in(name):
    return {"account": _account(name), "enrolled": _account(name)}


def _until_human(store, task_id, limit=10):
    end = time.time() + limit
    while store.get(task_id)["state"] != "needs_human" and time.time() < end:
        time.sleep(0.05)
    return store.get(task_id)


def _failing_first(method, times):
    left = [times]

    def wrapped(*a, **kw):
        if left[0]:
            left[0] -= 1
            raise gemini.WindowUnavailable("not now")
        return method(*a, **kw)
    return wrapped


class _BridgeBySurface(FakeBridge):
    def __init__(self, driver, pages):
        self.driver, self.pages = driver, pages

    @property
    def page(self):
        return self.pages[self.driver.surface]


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
        raise gemini.AccountBlocked(page.dialog)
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

    def test_listing_files_does_not_wait_for_the_host(self):
        """Seen in agy: while the server's main thread waits for the next message, git (started through Git\\cmd)
        hung on the inherited input until the host gave up after three minutes, so dispatch never answered in time."""
        root = Path(tempfile.mkdtemp(prefix="gdock-git-"))
        (root / "a.py").write_text("x = 1\n")
        subprocess.run(["git", "init", "-q"], cwd=root, capture_output=True)
        code = ("import sys, threading; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from gdock.workspace import Workspace\n"
                "threading.Thread(target=lambda: (print(len(Workspace(Path(sys.argv[2]), Path(sys.argv[2])).all_files()), flush=True)), daemon=True).start()\n"
                "sys.stdin.buffer.readline()\n")
        wrapper = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git" / "cmd"
        env = {**os.environ, "PATH": f"{wrapper};{os.environ['PATH']}"}
        proc = subprocess.Popen([sys.executable, "-c", code, str(HERE.parent), str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        got = []
        reader = threading.Thread(target=lambda: got.append(proc.stdout.readline()), daemon=True)
        reader.start()
        reader.join(10)
        proc.stdin.close()
        proc.wait(30)
        proc.stdout.close()
        self.assertEqual(got, [b"1\r\n"])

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
