import atexit
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import struct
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

from fake_gemini import REPORT, FakeBridge, FakeGemini, NewGemini, block, done  # noqa: E402
from gdock import accounts, api, cli, engine, folders, gemini, mcp, menu, protocol, setup, store, tools, workspace  # noqa: E402
from gdock.bridge import Bridge, BridgeDead  # noqa: E402
from gdock.errors import AccountChanged, BadRequest, GdockError, LeaseLost  # noqa: E402
from gdock.page import decode_code, read_page  # noqa: E402
from gdock.protocol import check_brief, folder_message, parse_answer, parse_brief, whose  # noqa: E402
from gdock.store import ACTIVE, LEASE_SECONDS, Store  # noqa: E402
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
        page = [{"i": 0, "type": "button", "name": "Selected model: Hydrogen", "aid": "base-ui-_r_b_"}, {"i": 1, "type": "edit", "name": "Ask Gemini", "value": "\n"}]
        self.assertTrue(read_page(page).unsupported)
        self.assertEqual(read_page(page).model, "Hydrogen")
        with_helper = read_page([*page, {"i": 2, "type": "edit", "name": "GeminiDock relay", "aid": "geminidock-relay"}])
        self.assertEqual((with_helper.unsupported, with_helper.editor, with_helper.relay, with_helper.draft), (False, 1, 2, ""))
        self.assertFalse(read_page(page[:1]).unsupported)  # a menu hides both for as long as it is open
        old = [{"i": 0, "type": "edit", "name": "Ask", "cls": "ql-editor ql-blank"}, {"i": 1, "type": "edit", "name": "GeminiDock relay", "aid": "geminidock-relay"}]
        self.assertEqual((read_page(old).editor, read_page(old).relay), (0, None))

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

    def test_helium_and_choose_model_suffix(self):
        for name, model in (
            ("Neon, Choose model", "Neon"),
            ("Helium, Select model", "Helium"),
            ("Open mode picker, currently Neon High, Choose model", "Neon High"),
            ("4 氦, 选择模式", "4 氦"),
            ("Save, Choose model", ""),
        ):
            self.assertEqual(read_page([{"i": 0, "type": "button", "name": name}]).model, model, name)
        page = read_page([
            {"i": 0, "type": "radio", "name": "4 Helium", "selected": True},
            {"i": 1, "type": "radio", "name": "4 氦"},
        ])
        self.assertEqual(len(page.model_options), 2)

    def test_dialog_and_upsell_are_bounded_by_rect(self):
        items = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [100, 100, 400, 300]},
            {"i": 1, "type": "text", "name": "要删除对话吗？", "rect": [120, 130, 200, 30]},
            {"i": 2, "type": "button", "name": "取消", "rect": [220, 320, 80, 36]},
            {"i": 3, "type": "button", "name": "删除", "rect": [320, 320, 80, 36]},
            {"i": 4, "type": "text", "name": "Gemini", "rect": [0, 0, 1200, 800]},
            {"i": 5, "type": "button", "name": "Skip", "rect": [900, 20, 60, 30]},
            {"i": 6, "type": "button", "name": "Main menu", "rect": [12, 12, 40, 40]},
        ]
        page = read_page(items)
        self.assertEqual(page.dialog, "要删除对话吗？ / 取消 / 删除")
        self.assertIsNone(page.decline)
        self.assertEqual([n for _, n in page.consent_buttons], ["取消", "删除"])
        upsell_items = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container upsell-sheet", "rect": [100, 100, 400, 300]},
            {"i": 1, "type": "button", "name": "Not now", "rect": [200, 300, 80, 36]},
            {"i": 2, "type": "button", "name": "Not now", "rect": [900, 20, 80, 36]},
        ]
        self.assertEqual(read_page(upsell_items).upsell, 1)

    def test_header_upsell_separate_consent_and_degenerate_rects(self):
        header_and_consent = [
            {"i": 0, "type": "button", "name": "Upgrade", "cls": "upsell-button", "rect": [1100, 12, 120, 36]},
            {"i": 1, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [300, 200, 500, 300]},
            {"i": 2, "type": "text", "name": "Hand off tasks to Gemini", "rect": [320, 230, 300, 30]},
            {"i": 3, "type": "button", "name": "No thanks", "rect": [420, 420, 100, 36]},
            {"i": 4, "type": "button", "name": "Continue", "rect": [540, 420, 100, 36]},
        ]
        p = read_page(header_and_consent)
        self.assertTrue(p.consent)
        self.assertIsNone(p.upsell)
        self.assertIsNone(p.decline)
        self.assertIn("Hand off tasks to Gemini", p.dialog)

        separate_dialogs = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container upsell-sheet", "rect": [100, 100, 300, 200]},
            {"i": 1, "type": "button", "name": "Not now", "rect": [150, 240, 80, 36]},
            {"i": 2, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [500, 200, 400, 300]},
            {"i": 3, "type": "text", "name": "Hand off tasks to Gemini", "rect": [520, 230, 200, 30]},
            {"i": 4, "type": "button", "name": "Continue", "rect": [600, 420, 80, 36]},
        ]
        p2 = read_page(separate_dialogs)
        self.assertTrue(p2.consent)
        self.assertIsNone(p2.upsell)
        self.assertIn("Hand off tasks to Gemini", p2.dialog)

        zero_rect_leak = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [300, 200, 500, 300]},
            {"i": 1, "type": "text", "name": "要删除对话吗？", "rect": [320, 230, 200, 30]},
            {"i": 2, "type": "text", "name": "Mini chat now opens with Alt + G.", "rect": [0, 0, 0, 0]},
        ]
        self.assertEqual(read_page(zero_rect_leak).dialog, "要删除对话吗？")

        degenerate_container = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [0, 0, 0, 0]},
            {"i": 1, "type": "group", "cls": "mat-mdc-dialog-title", "rect": [320, 220, 300, 40]},
            {"i": 2, "type": "text", "name": "确认操作", "rect": [330, 225, 100, 30]},
            {"i": 3, "type": "button", "name": "Continue", "rect": [500, 420, 100, 36]},
        ]
        p3 = read_page(degenerate_container)
        self.assertEqual([n for _, n in p3.consent_buttons], ["Continue"])

        upsell_and_confirm = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container upsell-sheet", "rect": [100, 100, 300, 200]},
            {"i": 1, "type": "button", "name": "Not now", "rect": [150, 240, 80, 36]},
            {"i": 2, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [500, 200, 400, 300]},
            {"i": 3, "type": "text", "name": "要删除对话吗？", "rect": [520, 230, 200, 30]},
            {"i": 4, "type": "button", "name": "取消", "rect": [600, 420, 80, 36]},
        ]
        p4 = read_page(upsell_and_confirm)
        self.assertEqual(p4.upsell, 1)
        self.assertIn("要删除对话吗？", p4.dialog)

    def test_selected_conversations_are_tracked(self):
        items = [
            {"i": 0, "type": "link", "name": "pinned", "value": "https://gemini.google.com/app/1111111111111111"},
            {"i": 1, "type": "link", "name": "current", "value": "https://gemini.google.com/app/2222222222222222", "selected": True},
        ]
        page = read_page(items)
        self.assertEqual(page.selected_conversations, {"2222222222222222"})

    def test_dialog_small_upsell_child_unbounded_second_dialog_and_scrollable_dialog(self):
        small_upsell_in_dialog = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [100, 100, 400, 300]},
            {"i": 1, "type": "group", "cls": "upsell-badge", "rect": [120, 120, 24, 24]},
            {"i": 2, "type": "text", "name": "要删除对话吗？", "rect": [120, 160, 200, 30]},
            {"i": 3, "type": "button", "name": "Not now", "rect": [220, 320, 80, 36]},
        ]
        p = read_page(small_upsell_in_dialog)
        self.assertIsNone(p.upsell)
        self.assertEqual(p.dialog, "要删除对话吗？ / Not now")

        second_unbounded = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container upsell-sheet", "rect": [100, 100, 300, 200]},
            {"i": 1, "type": "button", "name": "Not now", "rect": [150, 240, 80, 36]},
            {"i": 2, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [0, 0, 0, 0]},
            {"i": 3, "type": "text", "name": "确认删除这条记录", "rect": [520, 230, 200, 30]},
            {"i": 4, "type": "button", "name": "取消", "rect": [600, 420, 80, 36]},
        ]
        p2 = read_page(second_unbounded)
        self.assertEqual(p2.upsell, 1)
        self.assertEqual(p2.dialog, "确认删除这条记录 / 取消")

        scrollable_dialog = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [300, 200, 500, 300]},
            {"i": 1, "type": "text", "name": "长说明文本", "rect": [320, 230, 460, 400]},
            {"i": 2, "type": "button", "name": "Continue", "rect": [540, 480, 100, 40]},
            {"i": 3, "type": "text", "name": "Gemini", "rect": [0, 0, 1200, 800]},
            {"i": 4, "type": "button", "name": "Below", "rect": [400, 700, 80, 36]},
        ]
        p3 = read_page(scrollable_dialog)
        self.assertEqual(p3.dialog, "长说明文本 / Continue")
        self.assertEqual([n for _, n in p3.consent_buttons], ["Continue"])

        sidebar_items = [
            {"i": 0, "type": "group", "name": "Side Navigation", "cls": "sidenav-open", "rect": [0, 54, 432, 1000]},
            {"i": 1, "type": "group", "cls": "top-action-list-scrollable", "scrollable": True, "scroll_pct": 0.0, "rect": [12, 200, 408, 240]},
            {"i": 2, "type": "text", "name": "Conversation with Gemini", "cls": "cdk-visually-hidden", "scrollable": True, "scroll_pct": 0.0, "rect": [430, 52, 2, 2]},
            {"i": 3, "type": "group", "cls": "cdk-visually-hidden", "scrollable": True, "scroll_pct": 0.0, "rect": [400, 60, 200, 200]},
            {"i": 4, "type": "group", "cls": "infinite-scroller", "scrollable": True, "scroll_pct": 25.0, "rect": [12, 460, 408, 500]},
            {"i": 5, "type": "button", "name": "Close sidebar", "expand": 1, "rect": [366, 66, 54, 54]},
        ]
        p4 = read_page(sidebar_items)
        self.assertTrue(p4.sidebar_open)
        self.assertEqual((p4.sidebar_scroller, p4.sidebar_scroll_pct), (4, 25.0))

        only_hidden = [sidebar_items[0], sidebar_items[2], sidebar_items[5]]
        self.assertIsNone(read_page(only_hidden).sidebar_scroller)

    def test_review_fixes_page_boundaries_scroller_rank_and_account_button(self):
        zero_area_and_upsell_text = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [100, 100, 400, 300]},
            {"i": 1, "type": "text", "name": "要删除对话吗？", "rect": [120, 120, 200, 30]},
            {"i": 2, "type": "text", "name": "HiddenWidth", "rect": [150, 160, 0, 20]},
            {"i": 3, "type": "text", "name": "HiddenHeight", "rect": [150, 160, 20, 0]},
            {"i": 4, "type": "text", "name": "Upgrade details", "cls": "upsell-desc", "rect": [120, 180, 360, 100]},
            {"i": 5, "type": "button", "name": "Not now", "rect": [200, 210, 80, 36]},
        ]
        p = read_page(zero_area_and_upsell_text)
        self.assertIsNone(p.upsell)
        self.assertEqual(p.dialog, "要删除对话吗？ / Upgrade details / Not now")

        intro_before_upsell = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [500, 200, 400, 300]},
            {"i": 1, "type": "text", "name": "Connected Apps", "rect": [520, 220, 200, 30]},
            {"i": 2, "type": "button", "name": "Skip", "rect": [600, 420, 80, 36]},
            {"i": 3, "type": "group", "cls": "mat-mdc-dialog-container upsell-sheet", "rect": [100, 100, 300, 200]},
            {"i": 4, "type": "button", "name": "Not now", "rect": [150, 240, 80, 36]},
        ]
        p2 = read_page(intro_before_upsell)
        self.assertEqual((p2.upsell, p2.decline), (4, 2))

        welcome_then_delete = [
            {"i": 0, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [100, 100, 300, 200]},
            {"i": 1, "type": "text", "name": "Welcome to Gemini", "rect": [120, 120, 200, 30]},
            {"i": 2, "type": "group", "cls": "mat-mdc-dialog-container", "rect": [500, 200, 400, 300]},
            {"i": 3, "type": "text", "name": "要删除对话吗？", "rect": [520, 220, 200, 30]},
            {"i": 4, "type": "button", "name": "Close", "rect": [600, 420, 80, 36]},
        ]
        self.assertIsNone(read_page(welcome_then_delete).decline)

        ranked_scrollers = [
            {"i": 0, "type": "group", "name": "Side Navigation", "cls": "sidenav-open", "scrollable": True, "scroll_pct": 0.0, "rect": [0, 54, 432, 1000]},
            {"i": 1, "type": "group", "cls": "infinite-scroller", "scrollable": True, "scroll_pct": float("nan"), "rect": [12, 460, 408, 500]},
        ]
        p3 = read_page(ranked_scrollers)
        self.assertEqual((p3.sidebar_scroller, p3.sidebar_scroll_pct), (1, -1.0))

        desktop_ultra = read_page([
            {"i": 0, "type": "button", "name": "Google Account: Tester (tester@example.com) Ultra", "cls": "account-switcher-trigger ng-star-inserted"},
        ])
        self.assertEqual((desktop_ultra.plan, desktop_ultra.account_label), ("Ultra", "te***@example.com"))
        top_member = read_page([
            {"i": 0, "type": "button", "name": "Google Account: Tester (tester@example.com), Google membership", "cls": "account-switcher-trigger"},
        ])
        self.assertEqual(top_member.plan, "")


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

    def test_a_long_report_is_cut_but_not_what_was_found_here(self):
        short = "状态: done\n\n状态：完成\n\n做好了\n\nDONE\n"
        self.assertEqual(protocol.digest(short), "状态: done\n\n状态：完成\n\n做好了")
        text = protocol.digest("状态: failed\n\n状态：完成\n\n## 摘要\n要你决定：用甲还是乙\n\n## 细节\n" + "很长的经过" * 2000
                               + "\n\n## 本地验收\n- 没通过：`t`\n\n" + "x" * 5000 + "AssertionError: 最后一行\n\n## 思考强度\n这次没能用高档\n\n## 改动文件\n- a.py\n\nDONE\n")
        for part in ("要你决定：用甲还是乙", "没通过：`t`", "AssertionError: 最后一行", "没能用高档", "- a.py", "result_path"):
            self.assertIn(part, text)
        self.assertLess(len(text), 3000)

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

    def test_a_project_that_the_repository_around_it_ignores(self):
        """Seen on 29 December 2026: a project under an ignored tmp/ has no files for git, and changes in it went unnoticed."""
        base = Path(tempfile.mkdtemp(prefix="gdock-ignored-"))
        root = base / "tmp/p"
        root.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(base)], check=True, stdin=subprocess.DEVNULL)
        (base / ".gitignore").write_text("tmp/\n")
        (root / "a.py").write_text("x = 1\n")
        ws = Workspace(root, root / ".gemini-task/t")
        self.assertEqual(ws.all_files(), ["a.py"])
        ws.snapshot(base / "store")
        (root / "new.md").write_text("new")
        self.assertEqual(ws.collect(base / "store"), (["new.md"], []))

    def test_a_large_project_lends_what_the_task_needs_first(self):
        base = Path(tempfile.mkdtemp(prefix="gdock-lend-"))
        root, desk, store_ = base / "p", base / "desk", base / "store"
        root.mkdir()
        for name, size in (("small.txt", 10), ("data.bin", 60), ("needed.txt", 50), ("huge.bin", 500)):
            (root / name).write_bytes(b"x" * size)
        ws = Workspace(root, base / "t")
        with mock.patch.object(workspace, "MAX_LENT_BYTES", 100), mock.patch.object(workspace, "MAX_KEPT_BYTES", 400):
            self.assertEqual(ws.lend(desk, store_, ["needed.txt"]), ["data.bin", "huge.bin"])
            (root / "small.txt").unlink()
            (root / "needed.txt").write_bytes(b"new")
            self.assertEqual(ws.lend(desk, store_, ["needed.txt"]), ["huge.bin"])
        self.assertEqual({p.name: p.stat().st_size for p in desk.iterdir()}, {"data.bin": 60, "needed.txt": 3})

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
        patches = [mock.patch.object(Bridge, "call", side_effect=AssertionError("a test must not touch the real desktop")), mock.patch.object(gemini, "app_path", lambda: Path("x")),
                   mock.patch.object(folders, "available", lambda: False), mock.patch.object(gemini, "browser_profiles", lambda: []), mock.patch.object(gemini.Ui, "ready", _quick_ready),
                   mock.patch.object(engine, "online", lambda: True),
                   mock.patch.object(api, "RECOVER", 0.0), mock.patch.dict(accounts.PREFS, where="auto")]  # what most of these are about; see WebOffTests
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
            if whose(msg)[1] == 1:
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
            self.assertIn(out["task_id"], out["action_required"])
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

    def test_who_may_work_in_one_project_at_the_same_time(self):
        t = lambda allow, d="C:/p", **o: {"dir": d, "options": {"allow": allow, **o}}  # noqa: E731
        for a, b, clashes in ((["p01/**"], ["p02/**"], False), (["p1"], ["p10/x.md"], False), (["p1"], ["P1/x.md"], True), (["p1/"], ["./p1/**"], True), (["a.py"], ["A.py"], True),
                              (["p0*/a.md"], ["p02/**"], True), (["**/a.md"], ["p02/b.md"], True), (["src/a.py", "b.py"], ["src/c.py", "d.py"], False), ([], ["a.py"], True), (["."], ["a.py"], True)):
            with self.subTest(a=a, b=b):
                self.assertEqual([store.clash(t(a), t(b)), store.clash(t(b), t(a))], [clashes] * 2)
        self.assertFalse(store.clash(t([], apply=False), t([], apply=False)))  # nobody writes
        self.assertTrue(store.clash(t([], apply=False), t(["a.py"])))
        self.assertEqual([store.clash(t(["sub/**"]), t([a], "C:/p/sub")) for a in ("a.py",)], [True])
        self.assertFalse(store.clash(t(["a.py"]), t(["a.py"], "C:/p/sub")))
        self.assertFalse(store.clash(t([]), t([], "C:/q")))

    def test_how_many_at_a_time(self):
        prefs = accounts.set_prefs(self.store, parallel=4)
        with mock.patch.object(folders, "available", lambda: True):
            self.assertEqual([accounts.slots(prefs, s) for s in ("app", "web:Default")], [4, 1])
            with mock.patch.object(accounts, "PARALLEL", 2):
                self.assertEqual([accounts.slots(prefs, s) for s in ("app", "web:Default")], [2, 2])
        with mock.patch.object(folders, "available", lambda: False):
            self.assertEqual(accounts.slots(prefs, "app"), 1)
        for bad in (0, 16, 2.5, True, "3"):
            with self.assertRaises(BadRequest):
                api.settings(self.store, parallel=bad)
        self.assertEqual(api.settings(self.store)["parallel"], 4)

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
                                     ("Chrome.gemini.goo6789abcdef.UserData.Profile2", "Profile 2", True), ("Chrome.gemini.goo6789abcdef.UserData.Profile2", "Profile 3", False),
                                     ("Chrome.gemini.goo6789abcdef.UserData.Profile2", "Default", False), ("Chrome.gemini.google.com_/app/0123456789abcdef", "Default", True),
                                     ("Chrome.docs.googl6789abcdef.UserData.Profile2", "Profile 2", False),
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

    def test_send_waits_for_full_draft_instead_of_failing_on_partial_draft(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        real_read = gemini.Ui.read
        calls = [0]

        def flaky_read(ui):
            p = real_read(ui)
            if p.draft and calls[0] < 2:
                calls[0] += 1
                p.draft = p.draft[:12]
            return p
        with mock.patch.object(gemini.Ui, "read", flaky_read):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent), calls[0]), ("done", 1, 2))

    def test_send_breaks_immediately_when_dialog_appears_after_click(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.lose_clicks = 1
        real_call = FakeBridge.call

        def pop_after_send(self_b, cmd, timeout=30, **a):
            out = real_call(self_b, cmd, timeout=timeout, **a)
            if cmd == "invoke" and self_b.page.map.get(a.get("i")) == "send":
                self_b.page.dialog = "Hand off tasks to Gemini"
            return out

        began = time.monotonic()
        with mock.patch.object(FakeBridge, "call", pop_after_send), gemini.Driver("app", self.store, page.bridge).session() as ui, self.assertRaises(gemini.SendUncertain) as cm:
            ui.send("[GDOCK task=t1 round=1] hello", "t1", 1)
        self.assertLess(time.monotonic() - began, 3.0)
        self.assertIn("Hand off tasks to Gemini", str(cm.exception))

    def test_send_aborts_before_click_on_fill_dialog_and_reports_conv_id_dialog(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.on_fill = lambda p: setattr(p, "dialog", "Hand off tasks to Gemini")
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(gemini.AccountBlocked) as cm:
                ui.send("[GDOCK task=t1 round=1] hello", "t1", 1)
        self.assertIn("第一次用任务模式", str(cm.exception))
        self.assertEqual((page.sent, page.draft), ([], ""))

        page2 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        real_read = gemini.Ui.read
        sent_seen = [False]

        def read_with_dialog_on_cid(ui):
            pg = real_read(ui)
            if sent_seen[0]:
                pg.conv_id = ""
                pg.dialog = "Verify it's you"
            return pg

        real_call = FakeBridge.call

        def mark_sent(self_b, cmd, timeout=30, **a):
            out = real_call(self_b, cmd, timeout=timeout, **a)
            if cmd == "invoke" and self_b.page.map.get(a.get("i")) == "send":
                sent_seen[0] = True
            return out

        with _short_waits(), mock.patch.object(FakeBridge, "call", mark_sent), mock.patch.object(gemini.Ui, "read", read_with_dialog_on_cid), \
                gemini.Driver("app", self.store, page2.bridge).session() as ui, self.assertRaises(gemini.SendUncertain) as cm2:
            ui.send("[GDOCK task=t1 round=1] hi\u200b\ufeff", "t1", 1)
        self.assertIn("Verify it's you", str(cm2.exception))
        self.assertEqual(gemini._squash("a b\u200b\ufeffc"), "abc")

    def test_start_conversation_chat_blank_and_dialog_on_toggle(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.current = None
        orig_items = FakeGemini.items

        def no_task_or_new(self_p):
            return [o for o in orig_items(self_p) if o.get("name") not in ("任务", "发起新对话")]

        with mock.patch.object(FakeGemini, "items", no_task_or_new), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertEqual(ui.start_conversation("chat").conv_id, "")

        page2 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page2.current = None
        real_call = FakeBridge.call

        def pop_on_toggle(self_b, cmd, timeout=30, **a):
            out = real_call(self_b, cmd, timeout=timeout, **a)
            if cmd == "toggle":
                self_b.page.mode = "chat"
                self_b.page.dialog = "Hand off tasks to Gemini"
            return out

        began = time.monotonic()
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), mock.patch.object(FakeBridge, "call", pop_on_toggle), \
                gemini.Driver("app", self.store, page2.bridge).session() as ui, self.assertRaises(gemini.AccountBlocked):
            ui.start_conversation("task")
        self.assertLess(time.monotonic() - began, 3.0)

        page3 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page3.current = "0000000000000001"
        page3.conversations[page3.current] = [["old", "ok", 0]]
        page3.sidebar = True
        orig_until = gemini.Ui.until
        read_calls = [0]
        orig_read = gemini.Ui.read

        def count_read(ui):
            read_calls[0] += 1
            return orig_read(ui)

        def timeout_task_wait(ui, test, timeout, step=0.15):
            if timeout == 6:
                page3.current = None
                read_calls[0] = 0
                return None
            return orig_until(ui, test, timeout, step)

        with mock.patch.object(gemini.Ui, "until", timeout_task_wait), mock.patch.object(gemini.Ui, "read", count_read), \
                gemini.Driver("app", self.store, page3.bridge).session() as ui:
            ui.start_conversation("task")
        self.assertGreaterEqual(read_calls[0], 1)

    def test_find_round_propagates_bridge_dead(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.conversations["0000000000000001"] = [["x", "y", 0]]
        page.conversations["0000000000000002"] = [["x", "y", 0]]
        calls = [0]

        def dead_open(ui, cid, account=""):
            calls[0] += 1
            raise BridgeDead("bridge crashed")

        with mock.patch.object(gemini.Ui, "open_conversation", dead_open), gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(BridgeDead):
                ui.find_round("missing", 1, "")
        self.assertEqual(calls[0], 1)

    def test_send_reports_expected_and_actual_length_on_truncation(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        real_read = gemini.Ui.read

        def truncated(ui):
            p = real_read(ui)
            if p.draft:
                p.draft = p.draft[:40]
            return p
        with _short_waits(), mock.patch.object(gemini.Ui, "read", truncated), gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(gemini.WindowUnavailable) as cm:
                ui.send("[GDOCK task=t1 round=1] " + "x" * 200, "t1", 1)
        self.assertIn("预期 224", str(cm.exception))
        self.assertIn("实际 40", str(cm.exception))
        self.assertEqual(page.draft, "")

    def test_open_sidebar_does_not_toggle_an_already_open_sidebar(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.sidebar = True
        page.conversations["1" * 16] = [["old", "ok", 0]]
        invokes = []
        real_call = FakeBridge.call

        def spy(self_b, cmd, timeout=30, **a):
            if cmd in ("expand", "invoke") and self_b.page.map.get(a.get("i")) == "sidebar":
                invokes.append(cmd)
            return real_call(self_b, cmd, timeout=timeout, **a)
        with _short_waits(), mock.patch.object(FakeBridge, "call", spy), gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(gemini.NeedsHuman) as cm:
                ui.open_conversation("2" * 16)
        self.assertIn("当前可见 1 条", str(cm.exception))
        self.assertEqual(invokes, [])

    def test_ready_waits_for_fading_upsell_and_allows_generating_chat(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.offer = True
        invokes = []
        real_call = FakeBridge.call

        def sticky_upsell(self_b, cmd, timeout=30, **a):
            if cmd == "invoke" and self_b.page.map.get(a.get("i")) == "not-now":
                invokes.append(1)
                if len(invokes) == 1:
                    return {}
            return real_call(self_b, cmd, timeout=timeout, **a)
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), mock.patch.object(FakeBridge, "call", sticky_upsell), gemini.Driver("app", self.store, page.bridge).session() as ui:
            orig = gemini.Ui.read
            def fade(u):
                p = orig(u)
                if invokes:
                    p.upsell = None
                return p
            with mock.patch.object(gemini.Ui, "read", fade):
                self.assertIsNotNone(ui.ready().editor)
        self.assertEqual(len(invokes), 1)
        gen_page = read_page([
            {"i": 0, "type": "document", "value": "https://gemini.google.com/app/abcdef1234567890"},
            {"i": 1, "type": "button", "name": "停止回答"},
        ])
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), mock.patch.object(gemini.Ui, "read", lambda u: gen_page), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertTrue(ui.ready().generating)

    def test_model_matching_exact_helium_disabled_thinking_and_select_fallback(self):
        self.assertTrue(gemini.TOP_LEVEL.search("Carbon (High)"))
        self.assertTrue(gemini.TOP_LEVEL.search("Neon（高）"))
        self.assertTrue(gemini.TOP_LEVEL.search("Carbon Max"))
        self.assertFalse(gemini.TOP_LEVEL.search("High Speed"))
        self.assertTrue(gemini.is_model("4 氦", "Helium"))
        self.assertTrue(gemini.is_model("4 Helium", "氦"))
        self.assertFalse(gemini._matches_exact("Neon High", "Neon", strip_level=False))
        self.assertTrue(gemini._matches_exact("Neon High", "Neon", strip_level=True))
        self.assertFalse(gemini._matches_exact("Neon Lite", "Neon", strip_level=True))

        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.model, page.models, page.thinking = "Hydrogen", {"Hydrogen": True, "Neon": True, "Neon High": True, "Helium": True}, "低"
        select_used = []
        real_call = FakeBridge.call
        real_items = FakeGemini.items

        def items_with_disabled_top(self_p):
            out = real_items(self_p)
            if self_p.levels_open:
                for o in out:
                    if o.get("type") == "radio" and o.get("name", "").startswith("高 "):
                        o["disabled"] = True
            return out

        def need_select_for_radio(self_b, cmd, timeout=30, **a):
            act = self_b.page.map.get(a.get("i"))
            if cmd == "invoke" and isinstance(act, tuple) and act[0] in ("model", "level"):
                raise gemini.BridgeError("invoke: InvalidOperationException: pattern not supported by element")
            if cmd == "select":
                select_used.append(act)
            return real_call(self_b, cmd, timeout=timeout, **a)

        with mock.patch.object(FakeGemini, "items", items_with_disabled_top), mock.patch.object(FakeBridge, "call", need_select_for_radio), \
                gemini.Driver("app", self.store, page.bridge).session() as ui:
            chosen, locked = ui.use_model(["Neon"])
        self.assertEqual((chosen, locked, page.thinking), ("Neon 中", [], "中"))
        self.assertIn(("model", "Neon"), select_used)
        self.assertIn(("level", "中"), select_used)

        page2 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page2.model, page2.models = "Hydrogen", {"Hydrogen": True, "Helium": True}
        with gemini.Driver("app", self.store, page2.bridge).session() as ui:
            self.assertEqual(ui.use_model(["Helium"]), ("Helium", []))

    def test_find_round_prioritizes_selected_and_skips_broken_chats(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        for i in range(15):
            cid = f"{i + 1:016x}"
            page.conversations[cid] = [["other", "ok", 0]]
        target = f"{1:016x}"
        page.conversations[target] = [["[GDOCK task=sel round=1] hi", "ok", 0]]
        real_read = gemini.Ui.read
        real_open = gemini.Ui.open_conversation
        opened = []

        def mark_selected(ui):
            p = real_read(ui)
            if target in p.conversations:
                p.selected_conversations.add(target)
            return p

        def open_with_one_failure(ui, cid, account=""):
            opened.append(cid)
            if cid == f"{15:016x}":
                raise gemini.WindowUnavailable("broken")
            return real_open(ui, cid, account)

        with mock.patch.object(gemini.Ui, "read", mark_selected), mock.patch.object(gemini.Ui, "open_conversation", open_with_one_failure), \
                gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertEqual(ui.find_round("sel", 1, ""), target)
        self.assertEqual(opened[0], target)

        page.conversations[target] = [["other", "ok", 0]]
        with mock.patch.object(gemini.Ui, "open_conversation", open_with_one_failure), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertIsNone(ui.find_round("missing", 1, ""))

    def test_wait_handles_upsell_and_reports_draft_still_in_box(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=10)
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=lambda t: None)
        self.store.take_lease(out["task_id"], "w")
        cid = "00000000000000bb"
        page.current = cid
        page.conversations[cid] = []
        page.draft = f"[GDOCK task={out['task_id']} round=1] hi"
        self.store.update(out["task_id"], "w", conv_id=cid, phase="wait", state="running", deadline=time.time() + 60)
        worker = engine.Worker(self.store, out["task_id"], gemini.Driver("app", self.store, page.bridge), pace=0.01)
        worker.owner = "w"
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), _short_waits(), self.assertRaises(gemini.WindowUnavailable) as cm:
            worker._wait(self.store.get(out["task_id"]))
        self.assertIn("仍在输入框里", str(cm.exception))

    def test_wait_dismisses_upsell_and_handles_missing_turn_detail(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=5)
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=lambda t: None)
        self.store.take_lease(out["task_id"], "w")
        cid = "00000000000000aa"
        page.current = cid
        page.conversations[cid] = [[f"[GDOCK task={out['task_id']} round=1] hi", "ok", 5]]
        self.store.update(out["task_id"], "w", conv_id=cid, phase="wait", state="running", deadline=time.time() + 60)
        page.offer = True
        worker = engine.Worker(self.store, out["task_id"], gemini.Driver("app", self.store, page.bridge), pace=0.01)
        worker.owner = "w"
        with mock.patch.object(gemini.Ui, "ready", REAL_READY):
            worker._wait(self.store.get(out["task_id"]))
        self.assertFalse(page.offer)
        page.conversations[cid] = [[f"[GDOCK task={out['task_id']} round=1] hi", "ok", 0]]
        (Path(self.store.get(out["task_id"])["task_dir"]) / "round-2.prompt.md").write_text("[GDOCK task=x round=2] hi", "utf-8")
        self.store.update(out["task_id"], "w", round=2)
        with _short_waits(), self.assertRaises(gemini.WindowUnavailable) as cm:
            worker._wait(self.store.get(out["task_id"]))
        self.assertIn("可见轮次：[1]", str(cm.exception))

    def test_wait_raises_user_busy_when_upsell_cannot_be_dismissed(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=10)
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=lambda t: None)
        self.store.take_lease(out["task_id"], "w")
        cid = "00000000000000cc"
        page.current = cid
        page.conversations[cid] = []
        page.offer = True
        page.foreground, page.idle_ms = True, 0
        self.store.update(out["task_id"], "w", conv_id=cid, phase="wait", state="running", deadline=time.time() + 60)
        worker = engine.Worker(self.store, out["task_id"], gemini.Driver("app", self.store, page.bridge), pace=0.01)
        worker.owner = "w"
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), self.assertRaises(gemini.UserBusy):
            worker._wait(self.store.get(out["task_id"]))

    def test_send_interrupted_runs_ready_before_drop_draft_and_handles_in_use(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        order = []
        real_call = FakeBridge.call

        def pop_offer_and_block_draft(self_b, cmd, timeout=30, **a):
            if cmd == "set_value" and a.get("text") == "" and self_b.page.offer:
                order.append("drop_draft_blocked")
                raise gemini.BridgeError("set_value blocked by modal")
            out = real_call(self_b, cmd, timeout=timeout, **a)
            if cmd == "set_value" and a.get("text"):
                self_b.page.offer = True
            if cmd == "set_value" and a.get("text") == "" and not self_b.page.offer:
                order.append("drop_draft_ok")
            return out

        def spy_ready(ui):
            order.append("ready")
            return REAL_READY(ui)

        with mock.patch.object(gemini.Ui, "ready", spy_ready), mock.patch.object(FakeBridge, "call", pop_offer_and_block_draft), \
                gemini.Driver("app", self.store, page.bridge).session() as ui, self.assertRaises(gemini.WindowUnavailable) as cm:
            ui.send("[GDOCK task=t1 round=1] hello", "t1", 1)
        self.assertIn("已清理提示", str(cm.exception))
        self.assertEqual(order, ["ready", "drop_draft_ok"])
        self.assertEqual((page.offer, page.draft, page.sent), (False, "", []))

        page2 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page2.on_fill = lambda p: (setattr(p, "offer", True), setattr(p, "foreground", True), setattr(p, "idle_ms", 0))
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page2.bridge).session() as ui, \
                self.assertRaises(gemini.UserBusy) as cm2:
            ui.send("[GDOCK task=t2 round=1] hello", "t2", 1)
        self.assertNotIn("已清理提示", str(cm2.exception))
        self.assertTrue(page2.offer)

    def test_open_sidebar_no_expand_invokes_once_and_scrolls_sidebar(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        invokes = []
        real_call = FakeBridge.call

        def no_expand_bridge(self_b, cmd, timeout=30, **a):
            if cmd == "expand" and self_b.page.map.get(a.get("i")) == "sidebar":
                raise gemini.BridgeError("expand: InvalidOperationException: pattern not supported by element")
            if cmd == "invoke" and self_b.page.map.get(a.get("i")) == "sidebar":
                invokes.append(1)
                return {}
            return real_call(self_b, cmd, timeout=timeout, **a)

        with _short_waits(), mock.patch.object(FakeBridge, "call", no_expand_bridge), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertIsNone(ui._open_sidebar(ui.read(), lambda p: bool(p.conversations)))
        self.assertEqual(len(invokes), 1)

        page2 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page2.sidebar = True
        target = "a" * 16
        scrolls = []
        orig_items = FakeGemini.items
        state = {"pos": 30.0}

        def items_with_scroller(self_p):
            out = orig_items(self_p)
            out.append({"i": len(out), "type": "group", "name": "Side Navigation", "cls": "sidenav-open", "rect": [0, 50, 400, 800]})
            sc_i = len(out)
            self_p.map[sc_i] = "scroller"
            out.append({"i": sc_i, "type": "group", "cls": "infinite-scroller", "scrollable": True, "scroll_pct": state["pos"], "rect": [10, 100, 380, 600]})
            if state["pos"] >= 60.0:
                lk_i = len(out)
                self_p.map[lk_i] = ("open", target)
                out.append({"i": lk_i, "type": "link", "name": "target", "value": f"https://gemini.google.com/app/{target}", "rect": [20, 200, 300, 40]})
            return out

        def scroll_bridge(self_b, cmd, timeout=30, **a):
            if cmd == "scroll":
                d = a["direction"]
                scrolls.append(d)
                state["pos"] = 0.0 if d == "top" else min(100.0, state["pos"] + 40.0)
                return {"percent": state["pos"], "scrollable": True}
            if cmd == "invoke" and self_b.page.map.get(a.get("i")) == ("open", target):
                self_b.page.conversations[target] = [["hi", "ok", 0]]
            return real_call(self_b, cmd, timeout=timeout, **a)

        with _short_waits(), mock.patch.object(FakeGemini, "items", items_with_scroller), mock.patch.object(FakeBridge, "call", scroll_bridge), \
                gemini.Driver("app", self.store, page2.bridge).session() as ui:
            got = ui.open_conversation(target)
        self.assertEqual(got.conv_id, target)
        self.assertEqual(scrolls, ["top", "down", "down"])

        scrolls.clear()
        state["pos"] = 0.0
        page2.current = None
        page2.conversations.clear()
        dead_calls = [0]

        def dead_scroll_bridge(self_b, cmd, timeout=30, **a):
            if cmd == "scroll":
                dead_calls[0] += 1
                raise BridgeDead("dead during scroll")
            return real_call(self_b, cmd, timeout=timeout, **a)

        with _short_waits(), mock.patch.object(FakeGemini, "items", items_with_scroller), mock.patch.object(FakeBridge, "call", dead_scroll_bridge), \
                gemini.Driver("app", self.store, page2.bridge).session() as ui, self.assertRaises(BridgeDead):
            ui.open_conversation(target)
        self.assertEqual(dead_calls[0], 1)

    def test_web_reopen_preserves_conv_id_and_recovers_missing_sidebar_conv(self):
        spawned = []
        cid = "00000000000000ff"

        def fake_windows(self_d):
            return [] if len(spawned) == seen_before[0] else [{"hwnd": 7 + len(spawned), "title": "Gemini", "class": "Chrome_WidgetWin_1", "w": 1000, "aumid": "Chrome.gemini.gooe.com_/app.UserData.Profile3"}]

        seen_before = [0]
        with mock.patch.object(gemini, "browser_path", lambda: Path("chrome.exe")), \
                mock.patch.object(gemini, "spawn_detached", lambda args, **kw: spawned.append(args)), \
                mock.patch.object(gemini.Driver, "_windows", fake_windows), \
                mock.patch.object(gemini.time, "sleep", lambda s: None):
            d = gemini.Driver("web:Profile 3", self.store, FakeGemini(lambda m, c: "ok").bridge)
            seen_before[0] = 0
            d._open_window(cid)
            seen_before[0] = 1
            d._open_window("not-a-conv-id")
        self.assertIn(f"--app=https://gemini.google.com/app/{cid}", spawned[0])
        self.assertIn("--profile-directory=Profile 3", spawned[0])
        self.assertIn(f"--app={gemini.HOME_URL}", spawned[1])

        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        reopened = []
        driver = gemini.Driver("web:Profile 3", self.store, page.bridge)
        with mock.patch.object(driver, "_find_window", lambda: 7), mock.patch.object(driver, "_reopen_conversation", lambda ui, c, a="": (reopened.append(c), setattr(page, "current", c), page.conversations.setdefault(c, [["hi", "ok", 0]]), ui.read())[3]):
            with _short_waits(), driver.session(conv_id=cid) as ui:
                self.assertEqual(ui.open_conversation(cid).conv_id, cid)
                reopened.clear()
                page.current = None
                page.conversations["1" * 16] = [["other", "ok", 0]]
                page.conversations["2" * 16] = [["other", "ok", 0]]
                self.assertIsNone(ui.find_round("missing", 1, ""))
        self.assertEqual(reopened, [])

        page_fail = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        driver_fail = gemini.Driver("web:Profile 3", self.store, page_fail.bridge)
        self.store.kv_set("hwnd:web:Profile 3", "7")

        def launch_99(c):
            self.store.claim_window("web:Profile 3", 99)
            driver_fail.opened = True
            return 99

        with _short_waits(), mock.patch.object(driver_fail, "_find_window", lambda: int(self.store.kv_get("hwnd:web:Profile 3") or 0)), \
                mock.patch.object(driver_fail, "_launch_fresh", launch_99), \
                mock.patch.object(driver_fail, "_park", lambda h: None), \
                mock.patch.object(driver_fail, "_unpark", lambda: None), \
                driver_fail.session() as ui:
            with self.assertRaises(gemini.NeedsHuman):
                driver_fail._reopen_conversation(ui, cid)
            self.assertEqual((ui.hwnd, page_fail.closed, self.store.kv_get("hwnd:web:Profile 3")), (7, 1, "7"))
            orig_read = ui.read
            with mock.patch.object(ui, "read", lambda: gemini.Page(url="about:blank")):
                with self.assertRaises(gemini.WindowUnavailable):
                    driver_fail._reopen_conversation(ui, cid)
            self.assertEqual((ui.hwnd, page_fail.closed, self.store.kv_get("hwnd:web:Profile 3")), (7, 2, "7"))
            ui.read = orig_read

        out_w = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="web:Profile 3", worker=lambda t: None)
        self.store.take_lease(out_w["task_id"], "w")
        self.store.update(out_w["task_id"], "w", conv_id=cid, phase="wait", state="running", deadline=time.time() + 60)
        seen_conv_ids = []
        d_w = gemini.Driver("web:Profile 3", self.store, page_fail.bridge)
        orig_session = d_w.session

        @contextlib.contextmanager
        def spy_session(lock_timeout=600.0, conv_id=""):
            seen_conv_ids.append(conv_id)
            with orig_session(lock_timeout=lock_timeout, conv_id=conv_id) as ui:
                yield ui

        page_fail.current = cid
        page_fail.conversations[cid] = [[f"[GDOCK task={out_w['task_id']} round=1] hi", "ok", 5]]
        with mock.patch.object(d_w, "_find_window", lambda: 7), mock.patch.object(d_w, "session", spy_session):
            worker = engine.Worker(self.store, out_w["task_id"], d_w, pace=0.01)
            worker.owner = "w"
            worker._wait(self.store.get(out_w["task_id"]))
        self.assertEqual(seen_conv_ids, [cid])

    def test_wait_single_ready_and_nav_away_cap(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=10)
        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=lambda t: None)
        self.store.take_lease(out["task_id"], "w")
        cid = "00000000000000dd"
        page.current = cid
        page.conversations[cid] = []
        page.offer = True
        page.foreground, page.idle_ms = True, 0
        self.store.update(out["task_id"], "w", conv_id=cid, phase="wait", state="running", deadline=time.time() + 60)
        worker = engine.Worker(self.store, out["task_id"], gemini.Driver("app", self.store, page.bridge), pace=0.01)
        worker.owner = "w"
        ready_calls = [0]

        def count_ready(ui):
            ready_calls[0] += 1
            return REAL_READY(ui)

        with mock.patch.object(gemini.Ui, "ready", count_ready), self.assertRaises(gemini.UserBusy):
            worker._wait(self.store.get(out["task_id"]))
        self.assertEqual(ready_calls[0], 1)

        page.foreground = False
        ready_calls[0] = 0
        with mock.patch.object(gemini.Ui, "ready", lambda ui: (ready_calls.__setitem__(0, ready_calls[0] + 1), ui.read())[1]), \
                self.assertRaises(gemini.WindowUnavailable):
            worker._wait(self.store.get(out["task_id"]))
        self.assertEqual(ready_calls[0], 1)

        page.offer = False
        real_read = gemini.Ui.read
        reads = [0]

        def flip_away(ui):
            p = real_read(ui)
            reads[0] += 1
            if reads[0] % 2 == 0:
                p.conv_id = "other"
            return p

        with mock.patch.object(gemini.Ui, "until", lambda ui, test, t, step=0.15: None), mock.patch.object(gemini.Ui, "read", flip_away):
            for _ in range(4):
                worker._wait(self.store.get(out["task_id"]))
            with self.assertRaises(gemini.WindowUnavailable) as cm:
                worker._wait(self.store.get(out["task_id"]))
        self.assertIn("持续离开对话", str(cm.exception))

    def test_use_model_checks_thinking_level_for_bare_model_name(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.model, page.models, page.thinking = "Carbon", {"Hydrogen": True, "Neon": True, "Carbon": True}, "低"
        real_items = FakeGemini.items
        orig_read = gemini.Ui.read

        def bare_picker_items(self_p):
            out = real_items(self_p)
            for o in out:
                if o.get("type") == "button" and o.get("name", "").startswith("打开模式选择器"):
                    o["name"] = f"打开模式选择器，当前模式为“{self_p.model}”"
            return out

        with mock.patch.object(FakeGemini, "items", bare_picker_items), gemini.Driver("app", self.store, page.bridge).session() as ui:
            chosen, locked = ui.use_model(["Carbon"])
            self.assertTrue(ui.high)
        self.assertEqual((chosen, locked, page.thinking), ("Carbon", [], "高"))

        page2 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page2.model, page2.models, page2.thinking = "Carbon", {"Hydrogen": True, "Neon": True, "Carbon": True}, "高"
        picker_opens = []
        real_call = FakeBridge.call

        def spy_picker(self_b, cmd, timeout=30, **a):
            if cmd in ("expand", "invoke") and self_b.page.map.get(a.get("i")) == "picker":
                picker_opens.append(cmd)
            return real_call(self_b, cmd, timeout=timeout, **a)

        with mock.patch.object(FakeBridge, "call", spy_picker), gemini.Driver("app", self.store, page2.bridge).session() as ui:
            self.assertEqual(ui.use_model(["Carbon"]), ("Carbon 高", []))
        self.assertEqual(picker_opens, [])

        page3 = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page3.model, page3.models, page3.thinking = "Carbon", {"Hydrogen": True, "Neon": True, "Carbon": True}, None
        with mock.patch.object(gemini.Ui, "read", orig_read), gemini.Driver("app", self.store, page3.bridge).session() as ui:
            self.assertEqual(ui.use_model(["Carbon"]), ("Carbon", []))
            self.assertFalse(ui.high)
        self.assertFalse(page3.picker)

    def test_the_result_says_if_there_was_no_high_level(self):
        """An update of the desktop app may take the thinking levels of Task mode away again."""
        for level, said in (("低", False), (None, True)):
            page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
            page.thinking = level
            _, out = self.run_task(page)
            log = "".join(x for _, x in self.store.events(out["task_id"], 50))
            self.assertEqual((out["state"], "没能用高档" in out["result"], "没有高思考档" in log, page.thinking), ("done", said, said, level and "高"))
        for name, high in (("Selected High Extra thorough", True), ("高 说明", True), ("Medium Balanced depth", False), ("Higher", False)):
            self.assertEqual(bool(gemini._HIGH.match(name)), high, name)

    def test_reopen_cooldown_non_gemini_close_user_busy_and_scroll_lazy_load(self):
        cid = "00000000000000ff"
        launches = [0]
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        driver = gemini.Driver("web:Profile 3", self.store, page.bridge)
        self.store.kv_set("hwnd:web:Profile 3", "7")

        def launch_new(c):
            launches[0] += 1
            self.store.claim_window("web:Profile 3", 99)
            driver.opened = True
            return 99

        def only_old_gemini_window(self_d):
            return [{"hwnd": 7, "title": "Gemini", "class": "Chrome_WidgetWin_1", "w": 1000, "aumid": "Chrome.gemini.gooe.com_/app.UserData.Profile3"}]

        with _short_waits(), mock.patch.object(driver, "_windows", only_old_gemini_window.__get__(driver, gemini.Driver)), \
                mock.patch.object(driver, "_launch_fresh", launch_new), \
                mock.patch.object(driver, "_park", lambda h: None), \
                mock.patch.object(driver, "_unpark", lambda: None), \
                driver.session() as ui:
            with self.assertRaises(gemini.NeedsHuman):
                ui.open_conversation(cid)
            with self.assertRaises(gemini.NeedsHuman):
                ui.open_conversation(cid)
        self.assertEqual((launches[0], page.closed, self.store.kv_get("hwnd:web:Profile 3")), (1, 1, "7"))

        busy_page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        busy_page.draft = "unsent user draft"
        driver_busy = gemini.Driver("web:Profile 3", self.store, busy_page.bridge)
        self.store.kv_set("hwnd:web:Profile 3", "7")

        def launch_88(c):
            self.store.claim_window("web:Profile 3", 88)
            driver_busy.opened = True
            return 88

        with _short_waits(), mock.patch.object(driver_busy, "_find_window", lambda: 7), \
                mock.patch.object(driver_busy, "_launch_fresh", launch_88), \
                mock.patch.object(driver_busy, "_park", lambda h: None), \
                mock.patch.object(driver_busy, "_unpark", lambda: None), \
                driver_busy.session() as ui:
            with self.assertRaises(gemini.UserBusy):
                driver_busy._reopen_conversation(ui, cid)
            self.assertEqual((ui.hwnd, busy_page.closed, self.store.kv_get("hwnd:web:Profile 3")), (88, 0, "88"))

        scroll_page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        scroll_page.sidebar = True
        target = "b" * 16
        step = [0]
        orig_items = FakeGemini.items
        real_call = FakeBridge.call

        def lazy_items(self_p):
            out = orig_items(self_p)
            out.append({"i": len(out), "type": "group", "name": "Side Navigation", "cls": "sidenav-open", "rect": [0, 50, 400, 800]})
            sc_i = len(out)
            self_p.map[sc_i] = "scroller"
            pct = 0.0 if step[0] == 0 else 55.0 if step[0] == 1 else 80.0
            out.append({"i": sc_i, "type": "group", "cls": "infinite-scroller", "scrollable": True, "scroll_pct": pct, "rect": [10, 100, 380, 600]})
            if step[0] >= 1:
                lk1 = len(out)
                self_p.map[lk1] = ("open", "c" * 16)
                out.append({"i": lk1, "type": "link", "name": "batch2", "value": f"https://gemini.google.com/app/{'c' * 16}", "rect": [20, 200, 300, 40]})
            if step[0] >= 2:
                lk2 = len(out)
                self_p.map[lk2] = ("open", target)
                out.append({"i": lk2, "type": "link", "name": "target", "value": f"https://gemini.google.com/app/{target}", "rect": [20, 260, 300, 40]})
            return out

        def lazy_scroll(self_b, cmd, timeout=30, **a):
            if cmd == "scroll":
                step[0] += 1
                if step[0] == 2:
                    self_b.page.conversations[target] = [["hi", "ok", 0]]
                return {"percent": 100.0, "scrollable": True}
            return real_call(self_b, cmd, timeout=timeout, **a)

        with _short_waits(), mock.patch.object(FakeGemini, "items", lazy_items), mock.patch.object(FakeBridge, "call", lazy_scroll), \
                gemini.Driver("app", self.store, scroll_page.bridge).session() as ui:
            got = ui.open_conversation(target)
        self.assertEqual((got.conv_id, step[0]), (target, 2))

    def test_send_non_interrupted_draft_error_close_thinking_and_wait_single_ready_repop(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        real_call = FakeBridge.call

        def fail_clear(self_b, cmd, timeout=30, **a):
            if cmd == "set_value" and a.get("text") == "":
                raise gemini.BridgeError("blocked draft clear")
            return real_call(self_b, cmd, timeout=timeout, **a)

        with mock.patch.object(FakeBridge, "call", fail_clear), gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(AccountChanged):
                ui.send("[GDOCK task=t1 round=1] hi", "t1", 1, committing=lambda: (_ for _ in ()).throw(AccountChanged("switched")))

        collapsed = []
        sub_page = gemini.Page(model_button=5, thinking_options=[(6, "高", True, True)])
        sub_page2 = gemini.Page(model_button=5)
        reads = [sub_page, sub_page2]
        with mock.patch.object(gemini.Ui, "read", lambda ui: reads.pop(0) if len(reads) > 1 else reads[0]), \
                mock.patch.object(gemini.Ui, "_press", lambda ui, i, *w: collapsed.append((i, w))), \
                mock.patch.object(gemini.Ui, "until", lambda ui, test, t, step=0.15: sub_page2), \
                gemini.Driver("app", self.store, page.bridge).session() as ui:
            ui._close_model_menu()
        self.assertEqual(collapsed, [(5, ("collapse", "invoke"))])

        out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="app", worker=lambda t: None)
        self.store.take_lease(out["task_id"], "w")
        cid = "00000000000000ee"
        self.store.update(out["task_id"], "w", conv_id=cid, phase="wait", state="running", deadline=time.time() + 60)
        w = engine.Worker(self.store, out["task_id"], gemini.Driver("app", self.store, page.bridge), pace=0.01)
        w.owner = "w"
        ready_calls = [0]
        p_upsell = gemini.Page(conv_id=cid, upsell=1)
        p_clear = gemini.Page(conv_id=cid)
        seq = [p_upsell, p_upsell]
        with mock.patch.object(gemini.Ui, "read", lambda ui: seq.pop(0) if len(seq) > 1 else seq[0]), \
                mock.patch.object(gemini.Ui, "until", lambda ui, test, t, step=0.15: p_upsell), \
                mock.patch.object(gemini.Ui, "ready", lambda ui: (ready_calls.__setitem__(0, ready_calls[0] + 1), p_clear)[1]), \
                mock.patch.object(gemini.Ui, "in_use", lambda ui: False), \
                self.assertRaises(gemini.WindowUnavailable):
            w._wait(self.store.get(out["task_id"]))
        self.assertEqual(ready_calls[0], 1)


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
        accounts.set_prefs(self.store, together=True)  # most of these tests are about how tasks spread

    def test_what_comes_next_knows_the_free_slots(self):
        self.plans(app="Ultra", default="Pro")
        self.settings(default="app", rotate="first", parallel=2)
        with mock.patch.object(folders, "available", lambda: True):
            for expected in ("app", "app", "web:Default"):
                self.assertEqual(accounts.next_up(self.store), expected)
                self.assertEqual(self.claim(self.add()), expected)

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
        self.assertEqual(self.choices(), ["web:Default", "web:Profile 3"])  # a window of our own, not the person's app
        self.assertEqual(self.choices("chat"), ["web:Default", "web:Profile 1", "web:Profile 3"])
        accounts.switch(self.store, "web:Profile 3", False)
        accounts.remember(self.store, "web:Default", ready=False, problem="没登录")
        self.assertEqual(self.choices(), ["app"])
        with mock.patch.object(accounts, "RETRY_AFTER", -1):
            self.assertIn("web:Default", self.choices())
        accounts.remember(self.store, "app", ready=False, problem="没登录")
        accounts.remember(self.store, "web:Default", ready=True, problem="")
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
        accounts.set_prefs(self.store, together=True)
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
                accounts.give_way(self.store, "app")  # so the task stays and waits for the draft to go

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
        worker = self.starter(pages)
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
            self.assertEqual(self.choices(), ["web:Default", "web:Profile 1", "app"])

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
        mine, other = self.page("app"), self.page("stranger")
        with _short_waits():
            out, _ = self.run_auto({"app": mine, "web:Default": other})
        self.assertEqual((out["state"], out["surface"], other.sent), ("done", "app", []))
        self.assertEqual((self.choices(), accounts.view(self.store).unscanned()), (["app"], ["web:Default", "web:Profile 1", "web:Profile 3"]))

    def test_a_scanned_account_may_sign_in_somewhere_else(self):
        """Seen on a real computer: the person changed the account of the desktop app, and it was never used again."""
        self.plans(app="Free", default="Free", p1="Pro")
        accounts.remember(self.store, "app", locked=["Carbon"])
        accounts.remember(self.store, "app", account=_account("default"), plan="Ultra")
        view = accounts.view(self.store)
        self.assertEqual((view.why_not("app", "task"), view.rows["app"]["locked"], view.unscanned()), ("", [], ["web:Profile 3"]))
        self.assertEqual(view.rows["web:Default"]["plan"], "Ultra")  # the plan goes with the account, whichever window showed it last
        self.assertEqual(self.choices(), ["web:Default", "web:Profile 1"])
        accounts.switch(self.store, "web:Default", False)
        self.assertIn("已停用", accounts.view(self.store).why_not("app", "task"))
        accounts.switch(self.store, "web:Default", True)
        accounts.remember(self.store, "app", account=_account("stranger"))
        self.assertIn("重新扫描", accounts.view(self.store).why_not("app", "task"))

    def test_an_account_that_moved_in_gets_the_task(self):
        self.plans(app="Ultra", p1="Plus")
        self.store.kv_set(f"account-id:{_account('late')}", "1")
        page = self.page("late")
        with mock.patch.object(gemini.Ui, "describe", lambda ui: {"account": ui.read().account, "label": "", "plan": "Pro", "model": "", "task_mode": True, "conversation": ""}):
            out, _ = self.run_auto({"app": page, "web:Profile 1": self.page("p1")})
        self.assertEqual((out["state"], out["surface"], len(page.sent)), ("done", "app", 1))

    def test_the_chosen_account_comes_first(self):
        self.plans(app="Ultra", default="Pro", p1="Pro", p3="Ultra")
        self.assertEqual(self.settings(default="web:Profile 1")["next"], "web:Profile 1")
        self.assertEqual([self.claim(self.add()) for _ in range(3)], ["web:Profile 1", "web:Profile 1", "web:Profile 3"])  # `claim` allows two each
        self.assertEqual(accounts.next_up(self.store), "app")  # the others are busy
        accounts.switch(self.store, "web:Profile 1", False)
        self.assertNotIn("web:Profile 1", self.choices())
        self.assertIn("已停用", api.settings(self.store)["note"])
        self.assertNotIn("note", self.settings(default="web:Profile 1"))  # choosing it switches it on again
        self.assertEqual(self.settings(default="auto")["default"], "auto")

    def test_only_the_chosen_account(self):
        self.plans(app="Ultra", default="Pro", p1="Pro")
        with self.assertRaises(BadRequest):
            self.settings(rotate="only")  # which one?
        self.settings(default="web:Profile 1", rotate="only")
        self.assertEqual(self.choices(), ["web:Profile 1"])
        tasks = [self.add() for _ in range(3)]
        self.assertEqual([self.claim(t) for t in tasks[:2]], ["web:Profile 1"] * 2)
        self.assertIn("已有 2 个任务", self.claim(tasks[2]))
        accounts.remember(self.store, "web:Profile 1", ready=False, problem="没登录")
        with self.assertRaises(GdockError) as cm, mock.patch.object(gemini.Driver, "signed_in", lambda d: _account("app")):
            self.add()
        self.assertIn("web:Profile 1 没登录", str(cm.exception))
        self.assertIn("app 设置成只用默认账号", str(cm.exception))
        self.settings(default="auto")
        self.assertEqual(accounts.view(self.store).prefs["rotate"], "first")

    def test_the_persons_own_account_is_never_used(self):
        """The person works in the desktop app with one account and wants tasks on another one only."""
        self.plans(app="Ultra", p1="Ultra")
        self.settings(default="app", rotate="only")
        page, other = self.page("someone"), self.page("p1")  # they have just switched the app over to their own account
        with _short_waits():
            out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, worker=self.starter({"app": page, "web:Profile 1": other}))
            end = time.time() + 10
            while "没有能接这个任务的账号" not in self.store.get(out["task_id"])["message"] and time.time() < end:
                time.sleep(0.05)
        self.assertIn("没有能接这个任务的账号", self.store.get(out["task_id"])["message"])
        self.assertEqual((page.sent, other.sent, self.choices()), ([], [], []))
        page.account, page.plan = "app@x.com", " Ultra"  # they switch back, and the waiting task goes on by itself
        real = gemini.Driver
        with mock.patch.object(engine, "LOOK_AGAIN", 0), mock.patch.object(gemini, "Driver", lambda surface, store: real(surface, store, page.bridge)), _short_waits():
            page.answer = lambda m, c: f"{REPORT}\n{done(m)}"
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual((len(page.sent), other.sent), (1, []))
        accounts.remember(self.store, "app", **_signed_in("someone"))
        accounts.remember(self.store, "web:Profile 1", **_signed_in("app"))  # the chosen account shows up in the browser
        self.assertEqual(self.choices(), ["web:Profile 1"])

    def starter(self, pages):
        def worker(task):
            driver = gemini.Driver(task["surface"], self.store)
            driver._factory = lambda: _BridgeBySurface(driver, pages)
            threading.Thread(target=engine.Worker(self.store, task["task_id"], driver, pace=0.01).run, daemon=True).start()
        return worker

    def test_accounts_take_turns(self):
        self.plans(app="Ultra", default="Pro", p1="Plus")
        self.settings(rotate="turns", default="web:Default")
        self.assertIn("轮流", api.settings(self.store)["note"])
        order = []
        for _ in range(6):
            t = self.add()
            order.append(self.claim(t))
            self.store.update(t, state="done")
        self.assertEqual(order[:3], order[3:])
        self.assertEqual(sorted(order[:3]), ["app", "web:Default", "web:Profile 1"])

    def test_one_account_at_a_time(self):
        self.plans(app="Ultra", default="Pro")
        accounts.set_prefs(self.store, together=False)
        first, second, third = self.add(), self.add(), self.add()
        self.assertEqual([self.claim(first), self.claim(second)], ["app", "app"])  # the same account may still take what its limit allows
        self.assertIn("一次只用一个账号", self.claim(third))
        named = self.add(surface="web:Default")
        self.assertIn("一次只用一个账号", self.claim(named))
        self.store.update(first, state="needs_human")  # waits for the person and sends nothing
        self.store.update(second, state="done")
        self.assertEqual(self.claim(third), "app")
        self.store.update(third, state="done")
        self.assertEqual(self.claim(named), "web:Default")
        self.assertIn("一次只用一个账号", self.claim(self.add(surface="app")))

    def test_web_or_desktop_app(self):
        self.plans(app="Ultra", default="Ultra", p1="Pro")
        accounts.remember(self.store, "web:Default", **_signed_in("app"))  # the same account in both places
        for where, want in (("auto", ["web:Default", "web:Profile 1"]), ("app-first", ["app", "web:Profile 1"]), ("web", ["web:Default", "web:Profile 1"]), ("app", ["app"])):
            self.settings(where=where)
            self.assertEqual(sorted(self.choices()), want)
        self.assertIn("登录的不是默认账号", self.settings(where="app", default="web:Profile 1")["note"])
        self.assertEqual(self.settings(where="web", default="app")["next"], "web:Default")  # the account was chosen, not the window
        accounts.remember(self.store, "app", **_signed_in("other"), plan="Plus")
        self.assertEqual(self.settings(where="app-first", default="auto")["next"], "app")

    def test_accounts_are_found_by_name(self):
        self.plans(app="Pro", default="Pro", p1="Pro")
        accounts.remember(self.store, "app", **_signed_in("default"))
        people = {"Default": ("Work", "default@x.com"), "Profile 1": ("Home", "p1@x.com"), "Profile 3": ("Anna", "anna001@x.com")}
        with mock.patch.object(gemini, "profile_people", lambda: people):
            for word, want in (("default", "web:Default"), ("home", "web:Profile 1"), ("P1@x.com", "web:Profile 1"), ("anna", "web:Profile 3"), ("Profile 3", "web:Profile 3"), ("app", "app")):
                self.assertEqual(accounts.find(self.store, word), want)
            for word in ("x.com", "nobody", " "):
                with self.assertRaises(BadRequest):
                    accounts.find(self.store, word)
            self.assertEqual(accounts.people(self.store)["app"]["mail"], "default@x.com")
            self.assertNotIn("x.com", json.dumps(api.settings(self.store, default="anna")))  # a host agent sees no address

    def test_the_chosen_model_is_the_default_for_tasks(self):
        self.plans(app="Pro")
        self.settings(model="Helium, Neon")
        task = lambda **kw: self.store.get(self.add(**kw))["options"].get("models")  # noqa: E731
        self.assertEqual((task(), task(model="Carbon")), (["Helium", "Neon"], ["Carbon"]))
        accounts.remember(self.store, "app", locked=["Carbon", "Neon"])
        self.assertEqual(self.choices(), ["app"])
        self.assertEqual(self.settings(model="auto")["model"], "Carbon,Neon")
        self.assertEqual(self.choices(), [])

    def test_free_accounts_can_be_allowed(self):
        self.plans(app="Free")
        self.assertEqual(self.choices(), [])
        self.settings(free=True)
        self.assertEqual(self.choices(), ["app"])
        self.assertEqual(self.claim(self.add(surface="app")), "app")

    def settings(self, **kw):
        with mock.patch.object(gemini, "profile_people", dict):
            return api.settings(self.store, **kw)

    def test_the_menu(self):
        self.plans(app="Ultra", default="Pro", p1="Pro")
        accounts.remember(self.store, "web:Profile 1", ready=False, problem="新界面", needs_extension=True)
        screens, copied = [], []

        def press(*keys):
            keys = iter(keys)
            with mock.patch.object(gemini, "profile_people", lambda: {"Profile 1": ("Home", "p1@x.com")}):
                menu.Menu(self.store, key=lambda: next(keys), write=screens.append, size=lambda: os.terminal_size((70, 24))).run()
            return accounts.view(self.store).prefs
        D, U, L, R, OK, ESC = menu.DOWN, menu.UP, menu.LEFT, menu.RIGHT, menu.ENTER, menu.BACK
        self.assertEqual(press(OK, D, OK, ESC)["default"], "app")
        with mock.patch.object(menu, "copy", copied.append), mock.patch.object(menu, "open_browser", copied.append):
            self.assertEqual(press("1", OK, "4", OK, OK, "4", menu.QUIT)["default"], "web:Profile 1")
        self.assertEqual(copied, ["chrome://extensions", "web:Profile 1", str(gemini.EXTENSION)])
        self.assertIn("p1@x.com", "".join(screens))
        self.assertIn("就绪 · 当前使用 ", screens[-2])
        screens.clear()
        self.assertEqual(press("2", R, D, L, D, D, R, D, OK, D, R, ESC),
                         {"default": "web:Profile 1", "account": _account("p1"), "where": "app-first", "rotate": "only", "together": True, "parallel": 5, "models": ["Carbon"], "free": True, "remote": False})
        plain = menu._STYLE.sub("", screens[-2])
        for shown in (
            "GeminiDock",
            "默认账号",
            "运行位置    仅网页  仅桌面端  网页优先  [桌面优先]",
            "账号切换    [固定单号]  故障时换  多号轮换",
            "并发策略    单号运行  [多号并行]",
            "同时任务    1 个  2 个  3 个  [5 个]  8 个",
            "默认模型    Carbon/Neon  [仅 Carbon]  仅 Neon  仅 Helium",
            "免费账号    禁用  [允许]",
            "远程运行    [每次询问]  自动同意",
            "账号开关    已启用 4 个",
            "重新扫描",
            "退出",
            "↑↓ 移动   ←→ 切换（立即生效）   Enter 进入   Esc 退出",
        ):
            self.assertIn(shown, plain)
        self.assertEqual(menu.fields(self.store)[0].line(30), "[桌面优先]  ←→ 还有 3 个可选")
        self.assertIn("不可用：", plain)  # only an account that needs the extension
        press("9", OK, D, OK, ESC, U, D, ESC)
        self.assertEqual(len(accounts.view(self.store).off), 1)
        self.assertIn("已启用 3 个，已停用 1 个", menu._STYLE.sub("", screens[-2]))
        for screen in screens:
            for line in screen.replace("\x1b[H\x1b[J", "").split("\r\n"):
                self.assertLessEqual(menu.width(line), 70, line)
        self.assertEqual([screens[0], screens[-1]], ["\x1b[?1049h\x1b[?25l", "\x1b[?25h\x1b[?1049l"])
        self.assertEqual([menu.brief(x) for x in ("还没登录", "没有加载出来", "Exception: boom", "套餐不够")],
                         ["未登录", "页面未加载", "上次打开出错，可重扫", "套餐不支持所选模型"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            menu.print_overview(self.store)
        for part in ("默认账号", "可选：", "运行 geminidock 打开交互配置。"):
            self.assertIn(part, buf.getvalue())

    def test_a_slow_page_does_not_turn_a_paid_account_into_a_free_one(self):
        """Seen on 28 December 2026: just after unlocking, the plan was still missing behind the name of an Ultra account."""
        self.plans(app="Ultra")
        page = self.page("app")
        real = gemini.Driver
        with mock.patch.object(gemini, "Driver", lambda surface, store: real(surface, store, page.bridge)), _short_waits():
            for tail, upgrade, want in (("", False, "Ultra"), ("", True, "Free"), ("", False, "Free"), (" Pro", True, "Pro")):
                page.plan, page.upgrade = tail, upgrade
                accounts.inspect(self.store, "app", enroll=True)
                self.assertEqual(accounts.view(self.store).rows["app"]["plan"], want)

    def test_an_offer_that_covers_the_page_is_turned_down(self):
        self.plans(app="Pro")
        page = self.page("app")
        page.model, page.models = "Hydrogen", {"Hydrogen": True, "Neon": True, "Carbon": "covering"}
        out, _ = self.run_auto({"app": page})
        self.assertEqual((out["state"], page.model, page.offer, accounts.view(self.store).rows["app"]["locked"]), ("done", "Neon", False, ["Carbon"]))

    def test_a_page_that_hangs_is_replaced(self):
        """Seen on 28 December 2026: the message was on the page, and for six minutes nothing came back, not even an address."""
        self.plans(app="Pro", default="Ultra")
        reopened = lambda driver, conv_id="": (self.store.kv_set("hwnd:web:Default", "7"), 7)[1]  # noqa: E731
        with mock.patch.object(gemini.Driver, "_open_window", reopened), _short_waits():
            page, other = self.page("default"), self.page("app")
            page.stuck = 1
            out, _ = self.run_auto({"web:Default": page, "app": other})
            self.assertEqual((out["state"], out["surface"], page.closed, len(page.sent), len(other.sent)), ("done", "web:Default", 1, 1, 0))
            page.stuck = 99
            out, _ = self.run_auto({"web:Default": page, "app": other})
            self.assertEqual((out["state"], out["error"], len(other.sent)), ("failed", "no_answer", 0))  # not passed around
            self.assertEqual(self.choices(), ["app"])  # the account is left in peace for a while
            other.stuck = 99  # the desktop app cannot be closed
            out, _ = self.run_auto({"web:Default": page, "app": other})
            self.assertEqual((out["state"], out["error"], self.choices()), ("failed", "no_answer", []))

    def test_an_answer_that_is_lost_on_its_way(self):
        """Seen on 28 December 2026: "Thinking…" for six minutes, and the server knew nothing of the conversation."""
        self.plans(default="Ultra")
        reopened = lambda driver, conv_id="": (self.store.kv_set("hwnd:web:Default", "7"), 7)[1]  # noqa: E731
        for lost, sent in ((True, 2), (False, 1)):  # not there: sent again; there: the page was only stuck
            page = self.page("default")
            page.lost, page.busy_polls = lost, 10**6

            def reload(driver, conv_id=""):
                page.busy_polls = 1
                for turn in page.conversations.get(page.current, []):
                    turn[2] = 0
                return reopened(driver)
            with mock.patch.object(gemini.Driver, "_open_window", reload), mock.patch.object(engine, "STALL", 0.05), _short_waits():
                out, _ = self.run_auto({"web:Default": page})
            self.assertEqual((out["state"], out["round"], len(page.sent), page.closed), ("done", 1, sent, 1))
        page = self.page("default")  # the conversation is opened, but nothing of it shows up: that proves nothing

        def empty(driver, conv_id=""):
            shown, page.conversations[page.current] = page.conversations[page.current], []
            threading.Timer(1.0, lambda: (shown[-1].__setitem__(2, 0), page.conversations.__setitem__(page.current, shown))).start()
            return reopened(driver)
        page.busy_polls = 10**6
        with mock.patch.object(gemini.Driver, "_open_window", empty), mock.patch.object(engine, "STALL", 0.05), _short_waits():
            out, _ = self.run_auto({"web:Default": page})
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))
        page = self.page("default")
        page.lost, page.busy_polls = True, 10**6
        with mock.patch.object(gemini.Driver, "_open_window", reopened), mock.patch.object(engine, "STALL", 0.05), _short_waits():
            out, _ = self.run_auto({"web:Default": page})
        self.assertEqual((out["state"], out["error"], len(page.sent)), ("failed", "no_answer", 2))

    def test_an_answer_that_is_only_an_error(self):
        self.plans(app="Pro", default="Ultra")
        answers = ["I seem to be encountering an error. Can I try something else for you?"]
        page = self.page("default")
        page.answer = lambda m, c: answers.pop() if answers else f"{REPORT}\n{done(m)}"
        with _short_waits():
            out, _ = self.run_auto({"web:Default": page, "app": None})
        self.assertEqual((out["state"], out["surface"], out["round"], len(page.sent)), ("done", "web:Default", 2, 2))
        page, other = self.page("default"), self.page("app")
        page.answer = lambda m, c: "我好像遇到了一个错误。"
        with _short_waits():
            out, _ = self.run_auto({"web:Default": page, "app": other})
        self.assertEqual((out["state"], out["error"], len(page.sent), len(other.sent)), ("failed", "no_answer", 2, 0))
        self.assertIn("休息一小时", out["result"])

    def test_the_new_input_box_can_be_cleared(self):
        page = NewGemini(lambda m, c: "", account="app@x.com")
        with gemini.Driver("app", self.store, page.bridge).session() as ui:
            ui._fill(ui.read(), "[GDOCK task=t round=1]\nhello")
            self.assertIn("hello", ui.read().draft)
            ui.drop_draft(ui.read(), "t", 1)
            self.assertEqual(ui.read().draft, "")

    def test_a_window_the_person_uses_is_left_to_them(self):
        self.plans(app="Ultra", p1="Pro")
        mine, other = self.page("app"), self.page("p1")
        mine.foreground, mine.idle_ms = True, 0
        out, _ = self.run_auto({"app": mine, "web:Profile 1": other})
        self.assertEqual((out["state"], out["surface"], mine.sent, len(other.sent)), ("done", "web:Profile 1", [], 1))
        self.assertIn("正在使用", out["skipped_accounts"]["app"])
        self.assertEqual(self.choices(), ["web:Profile 1"])
        self.assertIn("你正在用", {a["surface"]: a["state"] for a in accounts.listing(self.store)}["app"])
        accounts.give_way(self.store, "web:Profile 1")
        self.assertEqual(sorted(self.choices()), ["app", "web:Profile 1"])  # both in use: better to wait than to refuse
        with mock.patch.object(accounts, "YIELD_FOR", -1):
            accounts.give_way(self.store, "app")
        self.assertEqual(self.choices(), ["app"])

    def test_windows_that_are_of_no_use_are_closed(self):
        page = self.page("default")
        driver = gemini.Driver("web:Default", self.store, page.bridge)
        for mine, used, draft, only_mine, closed in ((True, False, "", True, 1), (False, False, "", True, 0), (False, False, "", False, 1), (True, True, "", True, 0),
                                                     (True, False, "hi", True, 0), (True, False, "[GDOCK task=a round=1] x", True, 1)):
            self.store.kv_set("hwnd:web:Default", "7")
            driver._mine = {7} if mine else set()
            page.foreground, page.idle_ms, page.draft, page.closed = used, 0, draft, 0
            driver.dismiss(only_mine)
            self.assertEqual((page.closed, self.store.kv_get("hwnd:web:Default")), (closed, "" if closed else "7"), (mine, used, draft, only_mine))

    def test_a_whole_task_on_the_new_layout(self):
        """Files, blank lines, a second round, model, thinking level and mode, although every result shows up one action late."""
        def answer(msg, cid):
            if "but these acceptance checks fail" in msg:
                return f"Fixed.\n{block(chr(10).join(['@@edit: a.py', '<<<<<<< SEARCH', 'x = 3', '=======', 'x = 2', '>>>>>>> REPLACE', '@@end']))}\n{REPORT}\n{done(msg)}"
            return f"Here it is.\n{block(chr(10).join(['@@file: a.py', 'x = 3', '', '', 'def f():', '    return 1', '@@end']))}\n{REPORT}\n{done(msg)}"
        self.store.kv_set("hwnd:web:Default", "7")
        page = NewGemini(answer, account="default@x.com")
        page.model = "Neon"
        page.conversations["0000000000000001"], page.current = [["我自己的问题", "回答", 0]], "0000000000000001"
        with mock.patch.object(gemini.Ui, "ready", REAL_READY):
            root, out = self.run_task(page, surface="web:Default", checks=[PASS])
        self.assertEqual((out["state"], page.model, page.level, page.mode, page.menu), ("done", "Carbon", "High", "task", False), out)
        self.assertEqual((root / "a.py").read_text(), "x = 2\n\n\ndef f():\n    return 1\n")
        self.assertEqual([c for c, _ in page.sent], ["0000000000000002"] * 2)

    def test_on_the_new_layout_the_message_is_a_sentence_and_a_file(self):
        self.plans(app="Ultra")
        page = NewGemini(lambda m, c: f"{block(chr(10).join(['@@edit: a.py', '<<<<<<< SEARCH', 'x = 1', '=======', f'x = {whose(m)[1] + 1}', '>>>>>>> REPLACE', '@@end']))}\n{REPORT}\n{done(m)}"
                         if whose(m)[1] == 2 else f"{REPORT}\n{done(m)}", account="app@x.com")
        page.takes_files = True
        page.files = {"说明-1228-000000-abcdef-1.md": "left behind by a task that crashed"}
        out, _ = self.run_auto({"app": page}, checks=[f'"{sys.executable}" -c "import a; assert a.x == 3"'])
        self.assertEqual((out["state"], out["round"]), ("done", 2))
        for n, ((_, typed), files) in enumerate(zip(page.sent, page.sent_files), 1):
            name = f"说明-{out['task_id']}-{n}.md"
            self.assertEqual((list(files), len(typed) < 100, whose(typed)), ([name], True, (out["task_id"], n)))
        self.assertIn("x = 1", page.sent_files[0][f"说明-{out['task_id']}-1.md"])
        self.assertIn("AssertionError", page.sent_files[1][f"说明-{out['task_id']}-2.md"])

    def test_a_stock_refusal_is_answered(self):
        """Seen on 28 December 2026 for a function that adds up prices, with and without the task's name in front."""
        self.plans(app="Pro")
        no = "请恕我爱莫能助，我只是一个语言模型，不能理解或回复你的这个问题。"
        for refusals, want in ((1, ("done", None, 2)), (99, ("failed", "refused", 3))):
            left, page = [no] * refusals, self.page("app")
            page.answer = lambda m, c: left.pop() if left else f"{REPORT}\n{done(m)}"
            with _short_waits():
                out, _ = self.run_auto({"app": page})
            self.assertEqual((out["state"], out.get("error"), out["round"]), want)
            self.assertEqual(len({cid for cid, _ in page.sent}), 1)
            self.assertIn("改代码的活", page.sent[1][1])
        self.assertIn("换个说法", out["result"])
        self.assertEqual(self.choices(), ["app"])  # that says nothing about the account

    def test_a_failed_click_names_the_control_but_nothing_private(self):
        page = self.page("app")
        with self.assertRaises(gemini.BridgeError) as cm, gemini.Driver("app", self.store, page.bridge).session() as ui:
            ui.read()
            failed = gemini.BridgeError("invoke: pattern not supported")
            failed.index = next(o["i"] for o in ui.items if o["name"] == "发起新对话")
            raise failed
        self.assertNotIn("发起新对话", str(cm.exception))  # a link, as the conversations are
        ui.items = [{"i": 1, "type": "button", "name": "Send message"}, {"i": 2, "type": "button", "name": "Google Account: A (a@example.com)"},
                    {"i": 3, "type": "button", "name": "More options for my diary"}, {"i": 4, "type": "link", "name": "my diary"}]
        self.assertEqual([ui.control(i) for i in (1, 2, 3, 4, 5, None)], ["Send message", "", "", "", "", ""])

    def test_the_conversation_is_named_after_the_task(self):
        self.plans(app="Ultra")
        for can_rename, given, name in ((True, "修复登录：超时", "修复登录 超时"), (True, "", "把 x 改成 2"), (False, "改不了名", None)):
            page = NewGemini(lambda m, c: f"{REPORT}\n{done(m)}", account="app@x.com")
            page.can_rename = can_rename
            page.titles = {f"{1:016x}": "Gemini 自己起的名字"}
            with _short_waits():
                out, worker = self.run_auto({"app": page}, title=given)
                self.assertEqual((out["state"], page.titles[page.current], page.naming, page.actions), ("done", name or "Gemini 自己起的名字", None, False))
                title = out["title"]
                self.assertTrue(page.sent[0][1].startswith(f"{title}（任务 {out['task_id']}-1）："), page.sent[0][1][:80])
                page.titles[page.current] = "我改的名字"  # from now on it is the person's
                api.followup(self.store, out["task_id"], "再看一遍", worker=worker)
                self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
            self.assertEqual(page.titles[page.current], "我改的名字")
            self.assertTrue(page.sent[1][1].startswith(f"{title}（任务 {out['task_id']}-2）："))
        page.naming = "half typ"  # a run was killed while the dialog was open
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertIsNotNone(ui.ready().editor)
        self.assertEqual((page.naming, page.titles[page.current]), (None, "我改的名字"))

    def test_a_file_of_the_person_is_left_alone(self):
        page = NewGemini(lambda m, c: "", account="app@x.com")
        page.takes_files, page.files = True, {"thesis.pdf": ""}
        with gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(gemini.UserBusy):
                ui.start_conversation("chat")
        self.assertEqual(list(page.files), ["thesis.pdf"])
        self.store.kv_set("hwnd:web:Default", "7")
        with mock.patch.object(gemini, "owns_profile", lambda *a: True):
            gemini.Driver("web:Default", self.store, page.bridge).dismiss(only_mine=False)
        self.assertEqual(page.closed, 0)

    def test_the_new_layout_without_the_extension(self):
        self.store.kv_set("hwnd:web:Default", "7")
        page = NewGemini(lambda m, c: "", helper=False, account="default@x.com")
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), _short_waits(), gemini.Driver("web:Default", self.store, page.bridge).session() as ui:
            with self.assertRaises(gemini.UnsupportedLayout) as cm:
                ui.ready()
            self.assertIn("chrome://extensions", str(cm.exception))
            page.helper = True
            page = ui.ready()
            self.assertEqual((page.plan, page.unsupported), ("Paid", False))

    def test_lines_must_survive_the_new_input_box(self):
        text = "[GDOCK task=t round=1]\n\ndef f():\n    return 1"
        for draft, relay, same in ((text, 1, True), (text.replace("\n\n", "\n"), 1, True), (text.replace("\n", ""), 1, False), (text.replace("\n", ""), None, True)):
            self.assertEqual(gemini._same_text(gemini.Page(draft=draft, relay=relay), text), same)

    def test_a_locked_computer_costs_neither_the_task_nor_the_account(self):
        """Seen on a real computer: pages opened behind the lock screen stay empty, and good accounts were given up."""
        self.plans(app="Ultra", p1="Pro")
        page = self.page("app")
        page.locked = 30
        before = accounts.view(self.store).rows["app"]
        real = gemini.Driver
        with mock.patch.object(gemini, "Driver", lambda surface, store: real(surface, store, page.bridge)):
            self.assertTrue(accounts.inspect(self.store, "app", enroll=True)["busy"])
        self.assertEqual(accounts.view(self.store).rows["app"], before)
        out, _ = self.run_auto({"app": page, "web:Profile 1": None})
        self.assertEqual((out["state"], out["surface"], len(page.sent), page.locked), ("done", "app", 1, 0))
        self.assertIn("锁屏", "".join(text for _, text in self.store.events(out["task_id"], 50)))
        self.assertNotIn("skipped_accounts", out)

    def test_a_hung_window_is_replaced(self):
        page = self.page("default")
        page.hung = True
        self.store.kv_set("hwnd:web:Default", "7")
        with mock.patch.object(gemini.time, "sleep", lambda s: None), mock.patch.object(gemini.time, "monotonic", iter(range(0, 10**6, 2)).__next__):
            self.assertIsNone(gemini.Driver("web:Default", self.store, page.bridge)._live_window())
            self.assertEqual((page.closed, self.store.kv_get("hwnd:web:Default")), (1, ""))
            with self.assertRaises(gemini.WindowUnavailable):
                gemini.Driver("app", self.store, page.bridge)._live_window()
        self.assertEqual(page.closed, 1)

    def test_the_only_account_changed_hands(self):
        self.plans(default="Ultra")
        accounts.remember(self.store, "web:Default", **_signed_in("before"))
        page = self.page("stranger")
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
        page.lose_clicks = 1
        real_call = FakeBridge.call
        popped = [False]

        def pop_after_send(self_b, cmd, timeout=30, **a):
            out = real_call(self_b, cmd, timeout=timeout, **a)
            if not popped[0] and cmd == "invoke" and self_b.page.map.get(a.get("i")) == "send" and self_b.page is page:
                popped[0] = True
                page.dialog = "Hand off tasks to Gemini"
            return out

        with _short_waits(), mock.patch.object(FakeBridge, "call", pop_after_send):
            out, _ = self.run_auto({"web:Default": page, "app": None})
            self.assertEqual((out["state"], out["surface"], page.sent), ("needs_human", "web:Default", []))
            self.assertEqual(self.choices(), ["app"])
            page.dialog = ""
            out = _until_final(self.store, out["task_id"])
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))
        self.assertEqual(self.choices(), ["web:Default", "app"])

    def test_a_named_account_waits_and_is_reported_too(self):
        self.plans(app="Ultra", p3="Pro")
        page = self.page("app")
        page.dialog = "confirm"
        out, _ = self.run_auto({"app": page}, surface="app")
        self.assertEqual((out["state"], out["surface"], self.choices()), ("needs_human", "app", ["web:Profile 3"]))
        page.dialog = ""
        self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual(self.choices(), ["web:Profile 3", "app"])

    def test_a_short_window_failure_does_not_condemn_the_account(self):
        self.plans(app="Ultra", p3="Pro")
        page = self.page("app")
        with mock.patch.object(gemini.Ui, "open_conversation", _failing_first(gemini.Ui.open_conversation, 4)):
            out, worker = self.run_auto({"app": page})
            page.current = None
            api.followup(self.store, out["task_id"], "再来", worker=worker)
            self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertEqual(self.choices(), ["web:Profile 3", "app"])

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

    def test_per_task_model_routes_and_keeps_account_healthy_for_default_models(self):
        self.plans(app="Ultra", p3="Pro")
        accounts.remember(self.store, "web:Profile 3", locked=["Carbon"])
        ultra, pro = self.page("app"), self.page("p3")
        ultra.model, ultra.models = "Hydrogen", {"Hydrogen": True, "Neon": True, "Carbon": True}
        pro.model, pro.models = "Hydrogen", {"Hydrogen": True, "Neon": True, "Carbon": "upsell"}
        out, worker = self.run_auto({"app": ultra, "web:Profile 3": pro}, model="Carbon")
        self.assertEqual((out["state"], out["surface"], ultra.model, pro.sent), ("done", "app", "Carbon", []))
        self.assertIn("web:Profile 3", self.choices())

        ultra.model = "Hydrogen"
        api.followup(self.store, out["task_id"], "再改一下", worker=worker)
        self.assertEqual((_until_final(self.store, out["task_id"])["state"], ultra.model), ("done", "Carbon"))

        named_pro = self.page("p3")
        named_pro.model, named_pro.models = "Hydrogen", {"Hydrogen": True, "Neon": True, "Carbon": "upsell"}
        out2 = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="web:Profile 3", model="Carbon", worker=lambda t: None)
        self.store.take_lease(out2["task_id"], "w")
        w = engine.Worker(self.store, out2["task_id"], gemini.Driver("web:Profile 3", self.store, named_pro.bridge), pace=0.01)
        w.owner = "w"
        self.store.update(out2["task_id"], "w", state="running", deadline=time.time() + 60)
        with self.assertRaises(gemini.NoModel):
            w._send(self.store.get(out2["task_id"]))
        self.assertEqual(named_pro.sent, [])
        accounts.trouble(self.store, "web:Profile 3", gemini.NoModel("no carbon", ["Carbon"]))
        self.assertIn("web:Profile 3", self.choices())
        self.assertNotIn("web:Profile 3", accounts.view(self.store).choices("task", models=["Carbon"]))

    def test_per_task_model_helium_works_on_new_chat(self):
        self.plans(p3="Pro")
        pro = self.page("p3")
        pro.model, pro.models = "Hydrogen", {"Hydrogen": True, "Neon": True, "Helium": True}
        out, _ = self.run_auto({"web:Profile 3": pro}, model="Helium")
        self.assertEqual((out["state"], pro.model), ("done", "Helium"))

    def test_locked_model_matching_ignores_case_alias_and_empty_default_models(self):
        self.plans(p3="Pro")
        accounts.remember(self.store, "web:Profile 3", locked=["Carbon"], model="Gemini Neon")
        v = accounts.view(self.store)
        self.assertTrue(v.why_not("web:Profile 3", "task", models=["carbon"]))
        self.assertTrue(v.why_not("web:Profile 3", "task", models=["碳"]))
        with mock.patch.object(gemini, "MODELS", []):
            accounts.trouble(self.store, "web:Profile 3", gemini.NoModel("no carbon", ["carbon"]))
        row = accounts.view(self.store).rows["web:Profile 3"]
        self.assertEqual((row["ready"], row["locked"]), (True, ["Carbon"]))
        root = self.project()
        t1 = api.dispatch(self.store, dir=str(root), brief=BRIEF, surface="web:Profile 3", model="Carbon, Neon", worker=lambda t: None)
        t2 = api.dispatch(self.store, dir=str(root), brief=BRIEF, surface="web:Profile 3", model="carbon,neon,碳", worker=lambda t: None)
        self.assertEqual(t1["task_id"], t2["task_id"])
        with mock.patch.object(gemini, "MODELS", []):
            out = api.dispatch(self.store, dir=str(self.project()), brief=BRIEF, surface="web:Profile 3", worker=lambda t: None)
            self.store.take_lease(out["task_id"], "w")
            pro = self.page("p3")
            pro.model = "Hydrogen"
            w = engine.Worker(self.store, out["task_id"], gemini.Driver("web:Profile 3", self.store, pro.bridge), pace=0.01)
            w.owner = "w"
            self.store.update(out["task_id"], "w", state="running", deadline=time.time() + 60)
            w._send(self.store.get(out["task_id"]))
        self.assertEqual(accounts.view(self.store).rows["web:Profile 3"]["model"], "Gemini Neon")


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


class FolderTests(TaskCase):
    """The desktop app with a connected folder: Gemini edits the project itself, and one sentence is all that is typed."""

    def setUp(self):
        super().setUp()
        self.root = Path(os.path.realpath(self.project()))  # written out, as tasks have it: TEMP may be a short name like RUNNER~1
        (self.root / "b.txt").write_text("mine", newline="\n")
        self.mounted, self.after_send = [self.root], [self.root]
        for name, value in (("available", lambda: True), ("covering", lambda project: next((m for m in self.mounted if m == Path(project) or m in Path(project).parents), None)),
                            ("attached", lambda conv_id: self.after_send), ("roomiest", lambda: self.mounted[0] if self.mounted else None)):
            p = mock.patch.object(folders, name, value)
            p.start()
            self.addCleanup(p.stop)

    def gemini(self, *work):
        """Every message gets the next piece of `work`, called with the task's folder and the round."""
        steps = list(work)

        def answer(message, conversation):
            task_id, n = whose(message)
            steps.pop(0)(self.root / ".gemini-task" / task_id, n)
            return "好了"
        page = FakeGemini(answer)
        page.folders = [str(self.root / "inner"), str(self.root), str(self.root.parent / "other" / self.root.name)]  # one inside it, one of the same name
        page.chosen = [page.folders[0]]  # what was chosen last
        return page

    def edit(self, value, report="状态：完成\n改了 x"):
        def work(folder, n):
            (self.root / "a.py").write_text(f"x = {value}\n", newline="\n")
            (folder / f"report-{n}.md").write_text(report, "utf-8")
        return work

    def test_one_sentence_then_the_files_speak(self):
        page = self.gemini(self.edit(3), self.edit(2))
        _, out = self.run_task(page, root=self.root, checks=[PASS], allow=["a.py"])
        self.assertEqual((out["state"], out["round"], page.mode, page.chosen), ("done", 2, "task", [str(self.root)]))
        for _, message in page.sent:
            self.assertLess(len(message), 200)
            self.assertNotRegex(message, r"GDOCK|@@|subagent|\n")
        folder = Path(self.store.get(out["task_id"])["task_dir"])
        brief, again = (folder / "brief.md").read_text("utf-8"), (folder / "round-2.md").read_text("utf-8")
        self.assertIn("- a.py", brief)
        self.assertIn("report-1.md", brief)
        self.assertIn("AssertionError", again)
        self.assertIn("改了 x", out["result"])
        self.assertIn("-x = 1\n+x = 2", (folder / "changes.patch").read_text("utf-8"))
        self.assertFalse(engine.before(out["task_id"]).exists())
        api.revert(self.store, out["task_id"])
        self.assertEqual((self.root / "a.py").read_text(), "x = 1\n")

    def test_what_the_person_changes_meanwhile_is_theirs(self):
        def work(folder, n):
            self.edit(2)(folder, n)
            (self.root / "b.txt").write_text("edited by me")
            (self.root / "new.txt").write_text("also me")
        _, out = self.run_task(self.gemini(work), root=self.root, allow=["a.py"])
        self.assertIn("- b.txt\n- new.txt", out["result"])
        self.assertEqual(api.revert(self.store, out["task_id"])["restored"], ["a.py"])
        self.assertEqual((self.root / "b.txt").read_text(), "edited by me")

    def test_stopping_early_and_a_follow_up(self):
        page = self.gemini(lambda folder, n: None, self.edit(2, "**状态：部分完成**\n还差一点"), self.edit(5))
        _, out = self.run_task(page, root=self.root)
        self.assertEqual((out["state"], out["round"]), ("partial", 2))
        api.followup(self.store, out["task_id"], "把 x 改成 5", files=["a.py"], worker=self.start(page))
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")
        file = page.sent[-1][1].split(".gemini-task/")[1].split("，")[0]
        self.assertIn("把 x 改成 5", (self.root / ".gemini-task" / file).read_text("utf-8"))
        self.assertEqual(len({cid for cid, _ in page.sent}), 1)

    def test_what_was_done_before_stopping_halfway_can_be_reverted(self):
        def half(folder, n):
            (self.root / "b.txt").write_text("changed")
        _, out = self.run_task(self.gemini(half, self.edit(2)), root=self.root)
        self.assertEqual((out["state"], out["round"]), ("done", 2))
        self.assertEqual(api.revert(self.store, out["task_id"])["restored"], ["a.py", "b.txt"])

    def test_the_folder_has_to_be_connected_by_the_person(self):
        self.mounted = []
        page = self.gemini(self.edit(2))
        out = api.dispatch(self.store, dir=str(self.root), brief=BRIEF, surface="app", worker=self.start(page))
        waiting = _until_human(self.store, out["task_id"])
        self.assertIn("还没有关联任何文件夹", waiting["message"])
        self.assertEqual(page.sent, [])
        self.mounted = [self.root.parent]  # the folder above will do
        page.folders, page.chosen = [str(self.root.parent)], [str(self.root.parent)]
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "needs_human")
        self.assertEqual(_until_final(self.store, out["task_id"])["state"], "done")
        self.assertIn(f"先看已关联的 {self.root.parent.name} 文件夹里的 {self.root.name}/.gemini-task/", page.sent[0][1])

    def test_a_conversation_without_the_folder_is_reported(self):
        self.after_send = []
        _, out = self.run_task(self.gemini(lambda folder, n: None), root=self.root)
        self.assertEqual((out["state"], out["error"]), ("failed", "no_folder"))

    def test_the_conversation_gets_its_name_here_too(self):
        page = self.gemini(self.edit(2))
        page.names = {f"{1:016x}": "Gemini 自己起的名字"}
        _, out = self.run_task(page, root=self.root, title="改一个数")
        self.assertEqual((out["state"], page.names, page.naming), ("done", {f"{1:016x}": "改一个数"}, None))
        self.assertTrue(page.sent[0][1].startswith("改一个数：先看 .gemini-task/"))
        page.naming = "half typ"  # a run was killed there: that is nothing the person has to confirm
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page.bridge).session() as ui:
            self.assertIsNotNone(ui.ready().editor)
        self.assertIsNone(page.naming)

    def test_a_long_task_that_shows_its_steps_is_left_to_work(self):
        """Seen on 28 December 2026: such a task writes nothing but its steps for minutes, and all is well."""
        page = self.gemini(self.edit(2))
        page.busy_polls, page.steps = 60, True
        with mock.patch.object(engine, "STALL", 0.4), mock.patch.object(gemini.Driver, "renew", side_effect=AssertionError("it was working")):
            _, out = self.run_task(page, root=self.root)
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))

    def late(self, seconds, work):
        """Does `work` on a message that gets there when the time limit of one minute was over `seconds` ago."""
        def do(folder, n):
            self.store.update(folder.name, deadline=time.time() - seconds)
            work(folder, n)
        return do

    def test_gemini_may_finish_what_it_is_at_when_the_time_is_up(self):
        page = self.gemini(self.late(1, self.edit(2)))
        page.busy_polls, page.steps = 20, True
        _, out = self.run_task(page, root=self.root, timeout_min=1)
        self.assertEqual((out["state"], len(page.sent), page.stopped), ("done", 1, 0))
        self.assertIn("到时限了，但 Gemini 还在做", "".join(x for _, x in self.store.events(out["task_id"], 50)))

    def test_stopping_answers_the_question_of_the_desktop_app(self):
        """Seen on 29 December 2026: the question stayed open, Gemini went on, and the next task would have waited for the person."""
        for report in (False, True):  # does the report get there at the last moment
            seen: list[Path] = []
            page = self.gemini(self.late(90, lambda folder, n: seen.append(folder)))
            page.busy_polls, page.confirms, page.confirm_late = 10**6, True, 2
            page.on_stop = (lambda: self.edit(2)(seen[0], 1)) if report else None
            with self.subTest(report=report), mock.patch.object(engine, "QUIET", 0.3):  # nothing moved for very long
                _, out = self.run_task(page, root=self.root, timeout_min=1)
                self.assertEqual((out["state"], page.stopped, page.confirming), ("done" if report else "timeout", 1, False))

    def test_a_question_left_open_is_closed_without_stopping_gemini(self):
        page = self.gemini(self.edit(2))
        page.confirming = page.foreground = True
        page.idle_ms = 0
        with mock.patch.object(gemini.Ui, "ready", REAL_READY), gemini.Driver("app", self.store, page.bridge).session() as ui:
            with self.assertRaises(gemini.UserBusy):  # the person may have just asked for it
                ui.ready()
            self.assertTrue(page.confirming)
            page.foreground = False
            self.assertIsNotNone(ui.ready().editor)
        self.assertEqual((page.confirming, page.stopped), (False, 0))

    def test_parts_of_one_project_at_the_same_time(self):
        """Two tasks with a file each: both are at work at once, and neither takes the other's file for a mistake or its own."""
        page, gate, seen = FakeGemini(lambda m, c: "好了"), threading.Barrier(2, timeout=20), []

        def answer(message, conversation):
            task_id, n = whose(message)
            rel = self.store.get(task_id)["options"]["allow"][0]

            def work():
                gate.wait()  # only if both have been sent
                seen.append(len([t for t in self.store.recent(9, active_only=True) if t["state"] == "running"]))
                (self.root / rel).write_text("done\n", newline="\n")
                gate.wait()
                (self.root / ".gemini-task" / task_id / f"report-{n}.md").write_text("状态：完成\n做好了", "utf-8")
            threading.Thread(target=work, daemon=True).start()
            return "好了"
        page.answer, page.folders, page.busy_polls = answer, [str(self.root)], 15
        ids = [api.dispatch(self.store, dir=str(self.root), brief={**BRIEF, "goal": rel}, surface="app", allow=[rel], worker=self.start(page))["task_id"] for rel in ("a.py", "b.txt")]
        outs = [api.wait(self.store, i, 40) for i in ids]
        self.assertEqual([o["state"] for o in outs], ["done", "done"])
        self.assertEqual((seen, len(page.sent), len(page.conversations)), ([2, 2], 2, 2))
        self.assertNotIn("范围之外", outs[0]["result"] + outs[1]["result"])
        self.assertEqual(api.revert(self.store, ids[0])["restored"], ["a.py"])
        self.assertEqual((self.root / "b.txt").read_text(), "done\n")

    def test_the_window_is_left_alone_while_others_need_it(self):
        def work(folder, n):
            threading.Timer(1.5, lambda: self.edit(2)(folder, n)).start()
        page = self.gemini(work)
        page.busy_polls = 5
        now, looks, session = time.time(), [], gemini.Driver.session
        self.store.add(dict(task_id="other", key="k", dir="C:/elsewhere", task_dir="C:/elsewhere", surface="app", mode="task", state="running", created=now, heartbeat=now + 99, options={}))

        def spy(driver, *a, **kw):
            looks.append(1)
            return session(driver, *a, **kw)
        with mock.patch.object(gemini.Driver, "session", spy):
            _, out = self.run_task(page, root=self.root, allow=["a.py"])
        self.assertEqual(out["state"], "done")
        self.assertLess(len(looks), 12)

    def neighbour(self, **fields):
        """Another task that Gemini works on in the same project."""
        now = time.time()
        self.store.add(dict(task_id="other", key="k", dir=str(self.root), task_dir=str(self.root), surface="app", mode="task", state="running", created=now, heartbeat=now + 99, options={"via": "folder", "allow": ["b.txt"]}))
        self.store.update("other", phase="wait", started=now, **fields)

    def test_trouble_stays_trouble_while_others_share_the_window(self):
        self.neighbour()
        page, looks, session = self.gemini(lambda folder, n: None), [], gemini.Driver.session
        page.busy_polls = 10**6

        def signed_out(driver, *a, **kw):
            looks.append(1)
            if len(looks) > 2:  # sent, and looked at once
                raise gemini.AccountBlocked("还没登录")
            return session(driver, *a, **kw)
        with mock.patch.object(gemini.Driver, "session", signed_out), mock.patch.object(engine, "LOOK_EVERY", 0.3):
            out = api.dispatch(self.store, dir=str(self.root), brief=BRIEF, surface="app", allow=["a.py"], worker=self.start(page))
            _until_human(self.store, out["task_id"])
            time.sleep(0.8)
            self.assertEqual(self.store.get(out["task_id"])["state"], "needs_human")
            self.assertNotIn("已恢复", "".join(x for _, x in self.store.events(out["task_id"], 50)))
            api.cancel(self.store, out["task_id"])

    def test_done_is_done_though_the_window_is_in_use(self):
        self.neighbour()

        def work(folder, n):
            self.edit(2)(folder, n)
            page.foreground, page.idle_ms = True, 0
            threading.Timer(0.3, lambda: setattr(page, "current", None)).start()  # the person opens something else
        page = self.gemini(work)
        page.busy_polls = 10**6
        _, out = self.run_task(page, root=self.root, allow=["a.py"])
        self.assertEqual((out["state"], page.stopped), ("done", 0))

    def test_a_check_waits_for_what_others_have_half_written(self):
        def work(folder, n):
            self.edit(2)(folder, n)
            (self.root / "b.txt").write_text("half")
            self.neighbour()

            def finish():
                (self.root / "b.txt").write_text("whole")
                self.store.update("other", phase="process")
            threading.Timer(4, finish).start()
        page = self.gemini(work)
        _, out = self.run_task(page, root=self.root, allow=["a.py"], checks=[f'"{sys.executable}" -c "assert open(\'b.txt\').read() != \'half\'"'])
        self.assertEqual((out["state"], len(page.sent)), ("done", 1))
        self.assertIn("任务 other 还在改同一个项目", "".join(x for _, x in self.store.events(out["task_id"], 50)))

    def test_late_and_not_good_enough_still_shows_what_there_is(self):
        _, out = self.run_task(self.gemini(self.late(1, self.edit(3))), root=self.root, timeout_min=1, checks=[PASS])
        self.assertEqual((out["state"], out["round"]), ("timeout", 1))
        self.assertIn("改了 x", out["result"])
        self.assertIn("AssertionError", out["result"])

    def test_only_files_of_the_other_task_are_its_own(self):
        w = lambda: engine.Worker(self.store, "me", gemini.Driver("app", self.store, lambda: None))  # noqa: E731
        now = time.time()
        for name, where, allow in (("me", self.root, ["a.py"]), ("far", self.root.parent / "elsewhere", ["**/*.txt", "**"]), ("near", self.root, ["b.txt"])):
            self.store.add(dict(task_id=name, key=name, dir=str(where), task_dir=str(self.root), surface="app", mode="task", state="running", created=now, heartbeat=now, options={"allow": allow}))
            self.store.update(name, started=now)
        self.assertEqual(w()._not_from_others(self.store.get("me"), ["b.txt", "c.txt"]), ["c.txt"])

    def test_a_refresh_does_not_stop_gemini(self):
        page = self.gemini(self.edit(2))
        page.busy_polls = 40
        with mock.patch.object(engine, "STALL", 0.05), mock.patch.object(gemini.Ui, "stop", side_effect=AssertionError), _short_waits():
            _, out = self.run_task(page, root=self.root)
        self.assertEqual((out["state"], len(page.sent), page.stopped), ("done", 1, 0))
        self.assertIn("重新打开对话", "".join(x for _, x in self.store.events(out["task_id"], 50)))

    def test_a_cancelled_task_can_still_be_reverted(self):
        def work(folder, n):
            (self.root / "a.py").write_text("half", newline="\n")
        page = self.gemini(work)
        page.busy_polls = 10**6
        out = api.dispatch(self.store, dir=str(self.root), brief=BRIEF, surface="app", worker=self.start(page))
        end = time.time() + 10
        while self.store.get(out["task_id"])["phase"] != "wait" and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(api.cancel(self.store, out["task_id"])["state"], "cancelled")
        self.assertEqual(api.revert(self.store, out["task_id"])["restored"], ["a.py"])

    def test_a_web_task_still_carries_everything(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        with mock.patch.object(gemini, "owns_profile", lambda *a: True), mock.patch.object(gemini, "browser_path", lambda: Path("chrome.exe")):
            self.store.kv_set("hwnd:web:Default", "7")
            _, out = self.run_task(page, root=self.root, surface="web:Default", mode="chat")
        self.assertEqual(out["state"], "done")
        self.assertTrue(page.sent[0][1].startswith(f"把 x 改成 2（任务 {out['task_id']}-1）：帮我改一下这个项目"))
        self.assertIn("x = 1", page.sent[0][1])


class CopyTests(FolderTests):
    """A project that is in no connected folder: Gemini gets a working copy in one that is, and nobody has to click anything."""

    def setUp(self):
        super().setUp()
        self.shared = Path(os.path.realpath(tempfile.mkdtemp(prefix="gdock-shared-")))
        self.addCleanup(shutil.rmtree, self.shared, ignore_errors=True)
        self.mounted = self.after_send = [self.shared]
        self.desk = None

    def gemini(self, *work):
        """`work` is called with the working copy, the task's folder in it and the round."""
        steps = list(work)

        def answer(message, conversation):
            task_id, n = whose(message)
            self.desk = self.shared / re.search(r"(geminidock-work/\S+?)/\.gemini-task", message).group(1)
            steps.pop(0)(self.desk, self.desk / ".gemini-task" / task_id, n)
            return "好了"
        page = FakeGemini(answer)
        page.folders = [str(self.shared)]
        return page

    @staticmethod
    def does(files, report="状态：完成\n做好了"):
        def work(desk, box, n):
            for rel, text in files.items():
                (desk / rel).parent.mkdir(parents=True, exist_ok=True)
                (desk / rel).unlink() if text is None else (desk / rel).write_text(text, newline="\n")
            if report:
                (box / f"report-{n}.md").write_text(report, "utf-8")
        return work

    def test_one_sentence_then_the_files_speak(self):
        (self.root / ".env").write_text("KEY=1")
        seen = {}

        def look(desk, box, n):
            seen.update(files=sorted(p.name for p in desk.iterdir()), brief=(box / "brief.md").read_text("utf-8"))
            self.does({"a.py": "x = 3\n", "docs/new.md": "# new\n"})(desk, box, n)
        page = self.gemini(look, self.does({"a.py": "x = 2\n"}))
        _, out = self.run_task(page, root=self.root, checks=[PASS])
        self.assertEqual((out["state"], out["round"], page.chosen), ("done", 2, [str(self.shared)]))
        self.assertEqual(len({cid for cid, _ in page.sent}), 1)
        self.assertRegex(page.sent[0][1], r"：先看已关联的 \S+ 文件夹里的 geminidock-work/\S+/\.gemini-task/\S+/brief\.md")
        self.assertEqual(seen["files"], [".gemini-task", "a.py", "b.txt"])  # no credentials
        self.assertIn(f"`{self.root}` 的一份工作副本", seen["brief"])
        self.assertIn("- .env", seen["brief"])
        self.assertEqual(((self.root / "a.py").read_text(), (self.root / "docs/new.md").read_text()), ("x = 2\n", "# new\n"))
        self.assertEqual(list(self.shared.iterdir()), [])  # nothing stays behind
        self.assertFalse(engine.before(out["task_id"]).exists())
        self.assertEqual(api.revert(self.store, out["task_id"])["restored"], ["a.py", "docs/new.md"])
        self.assertEqual(((self.root / "a.py").read_text(), (self.root / "docs/new.md").exists()), ("x = 1\n", False))

    def test_what_the_person_changes_meanwhile_is_theirs(self):
        def work(desk, box, n):
            (self.root / "b.txt").write_text("edited by me")
            self.does({"a.py": "x = 2\n", "b.txt": "edited by Gemini"})(desk, box, n)
        _, out = self.run_task(self.gemini(work), root=self.root)
        self.assertEqual((out["state"], (self.root / "b.txt").read_text(), (self.root / "a.py").read_text()), ("partial", "edited by me", "x = 2\n"))
        self.assertIn("- b.txt：项目里的这个文件在这期间被改过", out["result"])
        self.assertEqual((Path(self.store.get(out["task_id"])["task_dir"]) / "left-out/b.txt").read_text(), "edited by Gemini")
        self.assertEqual(api.revert(self.store, out["task_id"])["restored"], ["a.py"])

    def test_only_what_may_change_goes_back(self):
        page = self.gemini(self.does({"a.py": "x = 3\n", "b.txt": None, "helper.py": "1", ".env": "KEY=2"}), self.does({"a.py": "x = 2\n"}))
        _, out = self.run_task(page, root=self.root, allow=["a.py"], checks=[PASS])
        self.assertEqual((out["state"], (self.root / "b.txt").read_text()), ("done", "mine"))
        self.assertFalse((self.root / "helper.py").exists() or (self.root / ".env").exists())
        self.assertIn("- helper.py：不在允许修改的范围内", out["result"])  # said in the end, although it was in the first round
        self.assertIn("- .env：密钥类文件", out["result"])

    def test_a_proposal_stays_out_of_the_project(self):
        _, out = self.run_task(self.gemini(self.does({"a.py": "x = 2\n"})), root=self.root, apply=False)
        self.assertEqual((out["state"], (self.root / "a.py").read_text()), ("done", "x = 1\n"))
        self.assertIn("- a.py：说好只出方案", out["result"])

    def test_stopping_early_and_a_follow_up(self):
        """What Gemini did before it stopped halfway is not lost, and a follow-up starts from the project as it is then."""
        page = self.gemini(self.does({"one.txt": "1"}, report=""), self.does({"a.py": "x = 2\n"}, "状态：部分完成\n还差一点"),
                           lambda desk, box, n: self.does({"a.py": (desk / "a.py").read_text() + "z = 1\n"})(desk, box, n))
        _, out = self.run_task(page, root=self.root)
        self.assertEqual((out["state"], out["round"], (self.root / "one.txt").read_text()), ("partial", 2, "1"))
        (self.root / "a.py").write_text("x = 7\n", newline="\n")
        api.followup(self.store, out["task_id"], "再加一行 z", worker=self.start(page))
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")
        self.assertEqual((self.root / "a.py").read_text(), "x = 7\nz = 1\n")
        self.assertEqual(list(self.shared.iterdir()), [])

    def test_gemini_gets_no_more_than_the_folder(self):
        """Seen on 29 December 2026: it did not find the folder and asked to search the whole computer."""
        page = self.gemini(self.does({}, report=""), self.does({"a.py": "x = 2\n"}))
        say, asked = page.answer, []

        def answer(message, conversation):
            said = say(message, conversation)
            asked.append(message)
            return said if len(asked) > 1 else "搜索文件夹\n要允许 Gemini 在你的设备上搜索文件和文件夹名称以查找相关文件夹吗？"
        page.answer = answer
        _, out = self.run_task(page, root=self.root)
        self.assertEqual((out["state"], out["round"]), ("done", 2))
        again = (Path(self.store.get(out["task_id"])["task_dir"]) / "round-2.md").read_text("utf-8")
        self.assertIn(f"项目就在 {self.shared.name} 文件夹里的 geminidock-work/", again)

    def test_a_lost_copy_deletes_nothing(self):
        def work(desk, box, n):
            shutil.rmtree(desk)
        _, out = self.run_task(self.gemini(work, self.does({"a.py": "x = 2\n"})), root=self.root)
        self.assertEqual((out["state"], (self.root / "a.py").read_text(), (self.root / "b.txt").read_text()), ("done", "x = 2\n", "mine"))

    def test_a_cancelled_task_can_still_be_reverted(self):
        """Called off: what Gemini did so far stays out of the project, and the copy goes."""
        page = self.gemini(self.does({"a.py": "half"}, report=""))
        page.busy_polls = 10**6
        out = api.dispatch(self.store, dir=str(self.root), brief=BRIEF, surface="app", worker=self.start(page))
        end = time.time() + 10
        while self.store.get(out["task_id"])["phase"] != "wait" and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(api.cancel(self.store, out["task_id"])["state"], "cancelled")
        self.assertEqual(((self.root / "a.py").read_text(), list(self.shared.iterdir())), ("x = 1\n", []))

    def test_a_copy_that_could_not_be_removed_goes_later(self):
        with mock.patch.object(engine, "clear", lambda task: None):
            _, first = self.run_task(self.gemini(self.does({})), root=self.root)
        old = self.desk
        self.assertTrue(old.exists())
        (self.shared / "geminidock-work/mine").mkdir()  # not ours
        self.run_task(self.gemini(self.does({"a.py": "x = 2\n"})), root=self.root, title="另一件")
        self.assertEqual([p.name for p in (self.shared / "geminidock-work").iterdir() if p.is_dir()], ["mine"])

    # These say nothing about the copy, or are about folders that hold the project.
    test_the_folder_has_to_be_connected_by_the_person = test_a_conversation_without_the_folder_is_reported = None
    test_the_conversation_gets_its_name_here_too = test_a_long_task_that_shows_its_steps_is_left_to_work = None
    test_what_was_done_before_stopping_halfway_can_be_reverted = None
    test_a_refresh_does_not_stop_gemini = test_a_web_task_still_carries_everything = None
    test_trouble_stays_trouble_while_others_share_the_window = test_done_is_done_though_the_window_is_in_use = None
    test_a_check_waits_for_what_others_have_half_written = test_late_and_not_good_enough_still_shows_what_there_is = None
    test_only_files_of_the_other_task_are_its_own = None
    test_parts_of_one_project_at_the_same_time = test_the_window_is_left_alone_while_others_need_it = None
    test_gemini_may_finish_what_it_is_at_when_the_time_is_up = test_a_question_left_open_is_closed_without_stopping_gemini = None

    def test_stopping_answers_the_question_of_the_desktop_app(self):
        """What the copy has when the time is up counts, its report included."""
        seen = []

        def work(desk, box, n):
            self.store.update(box.name, deadline=time.time() - 90)
            seen.extend((desk, box))
        page = self.gemini(work)
        page.busy_polls, page.confirms = 10**6, True
        page.on_stop = lambda: self.does({"a.py": "x = 2\n"})(*seen, 1)
        with mock.patch.object(engine, "QUIET", 0.3):
            _, out = self.run_task(page, root=self.root, timeout_min=1)
        self.assertEqual((out["state"], page.stopped, page.confirming), ("done", 1, False))
        self.assertEqual((self.root / "a.py").read_text(), "x = 2\n")


class FolderListTests(unittest.TestCase):
    def test_the_list_of_the_account_that_is_signed_in(self):
        base = Path(tempfile.mkdtemp(prefix="gdock-local-"))
        project = base / "work" / "p"
        project.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(base)}):
            self.assertEqual((folders.available(), folders.covering(project)), (False, None))
            (base / "Gemini").mkdir()
            (base / "Google/Gemini/Config").mkdir(parents=True)
            accounts_ = {"a": {"userAlias": "user1", "mounted": [str(base)]}, "b": {"userAlias": "user3", "mounted": [str(base / "work"), str(base / "other")], "byChat": {"c_12ab": [str(base / "work")]}}}
            (base / "Gemini/connected_folders.json").write_text(json.dumps({"version": 2, "accounts": accounts_}))
            (base / "Google/Gemini/Config/account_config").write_bytes(b'"\x05user32\t\n\x05user1\x10\x022\t\n\x05user3\x10\x02')
            real = Path(os.path.realpath(base / "work"))
            self.assertEqual((folders.available(), folders.covering(project), folders.attached("12ab"), folders.attached("ff")), (True, real, [real], []))
            self.assertEqual((folders.inside(project, real), folders.inside(real, real), folders.covering(base)), ("p", "", None))
            self.assertEqual(folders.roomiest(), real)  # the other one is not there any more


def _tiny_app(base: Path) -> Path:
    """An app folder with the parts that the patch looks at: an archive of three files, and a program that knows its checksum."""
    app, files, offset = base / "app-9.1.0", {}, 0
    parts = {"main.js": b"main()", "preload.js": b"preload()\n", "z.js": b"z"}
    for name, data in parts.items():
        digest = hashlib.sha256(data).hexdigest()
        files[name] = {"size": len(data), "offset": str(offset), "integrity": {"algorithm": "SHA256", "hash": digest, "blockSize": 4194304, "blocks": [digest]}}
        offset += len(data)
    header = json.dumps({"files": {"src": {"files": files}}}, separators=(",", ":")).encode()
    size = (len(header) + 3) & ~3
    (app / "resources").mkdir(parents=True)
    (app / "resources/app.asar").write_bytes(struct.pack("<4I", 4, size + 8, size + 4, len(header)) + header.ljust(size, b"\0") + b"".join(parts.values()))
    (app / "Gemini.exe").write_bytes(b"MZ" + b'{"file":"resources\\\\app.asar","alg":"SHA256","value":"' + hashlib.sha256(header).hexdigest().encode() + b'"}tail')
    return app


class ThinkingTests(unittest.TestCase):
    """The optional patch in windows/thinking, on a made-up app."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("patch_gemini", Path(__file__).resolve().parent.parent / "thinking/patch_gemini.py")
        self.patch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.patch)
        self.patch.is_gemini_running = lambda: []
        base = Path(tempfile.mkdtemp(prefix="gdock-thinking-"))
        self.patch.BACKUP_ROOT = base / "backup"
        self.app = _tiny_app(base)
        self.files = [self.app / "resources/app.asar", self.app / "Gemini.exe"]

    def test_on_and_off(self):
        original = [f.read_bytes() for f in self.files]
        out = self.patch.apply_patch(self.app, "high", restart=False, dry_run=False)
        self.assertTrue(out["patched"] and out["exe_hash_match"] and out["preload_hash_match"] and out["main_hash_match"] and out["backup_present"])
        self.assertIn(b"GGPP", self.files[0].read_bytes())  # where it comes from stays with it
        once = [f.read_bytes() for f in self.files]
        self.patch.apply_patch(self.app, "high", restart=False, dry_run=False)
        self.assertEqual([f.read_bytes() for f in self.files], once)
        self.assertFalse(self.patch.restore_backup(self.app, restart=False)["patched"])
        self.assertEqual([f.read_bytes() for f in self.files], original)

    def test_patched_files_are_never_kept_as_the_originals(self):
        self.patch.apply_patch(self.app, "high", restart=False, dry_run=False)
        self.patch.BACKUP_ROOT = self.app.parent / "elsewhere"
        with self.assertRaises(RuntimeError):
            self.patch.apply_patch(self.app, "low", restart=False, dry_run=False)
        with self.assertRaises(FileNotFoundError):
            self.patch.restore_backup(self.app, restart=False)
        self.assertFalse(self.patch.BACKUP_ROOT.exists())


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

    def test_the_shell_command_is_added_once(self):
        block = setup.shell_block({"command": "C:\\it's\\python.exe", "args": ["-X", "utf8", "C:\\d\\geminidock.py", "mcp"]})
        self.assertIn("& 'C:\\it''s\\python.exe' '-X' 'utf8' 'C:\\d\\geminidock.py' @args", block)
        for old in (b"", b"$a = 1", "\ufeff# \u4e2d\u6587\r\nfoo\r\n".encode(), "# \u4e2d\u6587\r\n".encode("utf-16"), "# caf\u00e9\n".encode("utf-8")):
            new = setup.shell_profile(old, block, True)
            self.assertTrue(new.startswith(old.rstrip(b"\r\n")) or not old)
            self.assertEqual(setup.shell_profile(new, block, True), new)
            self.assertEqual(setup.shell_profile(new, block.replace("it", "at"), True).count(b"g\0e\0m\0i\0n\0i\0d\0o\0c\0k\0 \0>" if b"\0" in new else b"geminidock >"), 1)

    def test_codex_config_it_cannot_edit_is_left_alone(self):
        for old in ('mcp_servers = { geminidock = { command = "x" } }\n', 'mcp_servers = { other = { command = "x" } }\n', 'broken = \n', 'mcp_servers.geminidock.command = "x"\n'):
            with self.assertRaises(GdockError):
                setup._codex(old, self.E)


class SmallAnswerTests(TaskCase):
    """Everything a caller gets back stays in its context, so it gets no more than it needs."""

    def tasks(self, *states):
        ids = []
        for n, state in enumerate(states):
            root = self.project()
            out = api.dispatch(self.store, dir=str(root), brief=BRIEF, title=f"第 {n} 件", surface="app", worker=lambda t: None)
            self.store.update(out["task_id"], state=state, message="说明" + state, heartbeat=time.time() + 600, finished=0 if state in ACTIVE else time.time())
            (root / ".gemini-task" / out["task_id"] / "result.md").write_text(f"状态: {state}\n\n第 {n} 份结果\n\nDONE\n", "utf-8")
            ids.append(out["task_id"])
        return ids

    def test_waiting_for_several_tasks(self):
        a, b = self.tasks("done", "running")
        out = mcp.call_tool(self.store, "wait", {"task_id": f"{a}, {b}", "timeout_sec": 0})["tasks"]
        self.assertEqual([t["state"] for t in out], ["done", "running"])
        self.assertNotIn("第 0 份结果", str(out))  # it will be asked again
        threading.Timer(0.8, lambda: self.store.update(b, state="done", finished=time.time())).start()
        out = mcp.call_tool(self.store, "wait", {"task_id": f"{a},{b}", "timeout_sec": 20})["tasks"]
        self.assertEqual(["份结果" in t["result"] for t in out], [True, True])

    def test_one_that_needs_the_person_ends_the_wait(self):
        ids = self.tasks("running", "needs_human")
        start = time.monotonic()
        out = mcp.call_tool(self.store, "wait", {"task_id": ",".join(ids), "timeout_sec": 20})["tasks"]
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(out[1]["action_required"], "说明needs_human")

    def test_progress_is_a_few_words(self):
        one, = self.tasks("running")
        out = mcp.call_tool(self.store, "wait", {"task_id": one, "timeout_sec": 0})
        self.assertEqual(set(out), {"task_id", "title", "state", "message", "elapsed_sec"})
        with self.assertRaises(BadRequest):
            mcp.call_tool(self.store, "wait", {"task_id": " , "})

    def test_the_command_line_tells_an_agent_only_the_outcome(self):
        ids = self.tasks("done", "failed")
        with contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(io.StringIO()) as aside:
            code = cli.follow(self.store, ids)
        self.assertEqual((code, len(said.getvalue().split("\n"))), (16, 3))
        self.assertIn("第 0 份结果", aside.getvalue())
        self.assertNotIn("[", aside.getvalue())

    def test_accounts_that_cannot_be_used_are_one_line(self):
        row = lambda s, plan, state: {"surface": s, "plan": plan, "account": "a", "model": "", "state": state, "running": 0}  # noqa: E731
        out = mcp._lean_accounts({"accounts": [row("app", "Pro", "可用"), row("web:A", "Ultra", "设置成只用桌面应用"), row("web:B", "Free", "免费账号，不使用"), row("web:C", "Free", "免费账号，不使用")]})
        self.assertEqual(([a["surface"] for a in out["accounts"]], out["others"]), (["app", "web:A"], {"免费账号，不使用": ["web:B", "web:C"]}))


class LeaveItAloneTests(TaskCase):
    """Gemini is only disturbed when something is known to be wrong."""

    def events(self, out):
        return "".join(x for _, x in self.store.events(out["task_id"], 99))

    def test_no_time_limit_and_no_reload_while_it_works(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=40)
        real = FakeGemini.items

        def items(p):  # it has shown one step and then only thinks
            p.steps = False
            out = real(p)
            if any(o["name"] == "停止回答" for o in out):
                at = next(n for n, o in enumerate(out) if "model-response-label" in o.get("cls", ""))
                out[at:at] = [{"i": 900, "type": "group", "cls": "thinking-collapsible"}, {"i": 901, "type": "text", "name": "查看文件"}]
            return out
        with mock.patch.object(FakeGemini, "items", items), mock.patch.object(engine, "STALL", 0.05), \
                mock.patch.object(gemini.Driver, "renew", side_effect=AssertionError("it was working")):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent), page.stopped), ("done", 1, 0))
        self.assertGreater(self.store.get(out["task_id"])["deadline"], time.time() + 86400)

    def test_one_look_without_the_stop_button_ends_nothing(self):
        """Seen on 31 December 2026: past its time limit, a task was stopped at the first such look."""
        task = {"phase": "wait", "round": 2, "counters": {"idle": 1, "seen": [2, "x"], "seen_at": 0, "overtime": 1}, "deadline": 1}
        self.assertTrue(engine.Worker._overtime(None, task))

    def test_an_outage_is_waited_out(self):
        answers = ["Gemini can't respond right now. Try again later."] * 3
        page = FakeGemini(lambda m, c: answers.pop() if answers else f"{REPORT}\n{done(m)}")
        with mock.patch.object(engine, "OUTAGE_WAITS", (0.001,) * 4):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], out["round"]), ("done", 4))
        page = FakeGemini(lambda m, c: "Gemini can't respond right now. Try again later.")
        with mock.patch.object(engine, "OUTAGE_WAITS", (0.001,) * 2):
            _, out = self.run_task(page, root=self.project("y = 1\n"))
        self.assertEqual((out["state"], out["error"], len(page.sent)), ("failed", "no_answer", 3))

    def test_nothing_is_sent_while_the_network_is_down(self):
        answers, looks = ["做到一半"], []
        page = FakeGemini(lambda m, c: answers.pop() if answers else f"{REPORT}\n{done(m)}")

        def online():
            looks.append(len(page.sent))
            return len(looks) > 3
        with mock.patch.object(engine, "online", online):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], looks[:4], len(page.sent)), ("done", [1, 1, 1, 1], 2))
        self.assertIn("网络断了", self.events(out))

    def test_a_network_check_that_is_wrong_does_not_hold_a_task_for_ever(self):
        answers = ["做到一半"]
        page = FakeGemini(lambda m, c: answers.pop() if answers else f"{REPORT}\n{done(m)}")
        with mock.patch.object(engine, "online", lambda: False), mock.patch.object(engine, "QUIET", 0.5):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], len(page.sent)), ("done", 2))

    def test_who_has_dealt_with_it_is_not_called_back_at_once(self):
        for n, state in enumerate(("needs_human", "needs_human")):
            self.store.add(dict(task_id=f"t{n}", key=f"t{n}", dir="x", task_dir=str(self.project()), surface="app", mode="task", state=state, created=1, heartbeat=time.time() + 99, options={}))
        threading.Timer(0.6, lambda: self.store.update("t0", state="done")).start()
        with mock.patch.object(api, "RECOVER", 2.0):
            self.assertEqual(api.wait(self.store, "t0", 10)["state"], "done")
            began = time.monotonic()
            self.assertEqual(api.wait(self.store, "t1", 10)["state"], "needs_human")
            self.assertGreater(time.monotonic() - began, 1.9)
            began = time.monotonic()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.follow(self.store, ["t1"]), cli.EXIT["needs_human"])
            self.assertGreater(time.monotonic() - began, 1.9)

    def test_why_it_waits_and_what_helps(self):
        """F5 only where that helps; a full account is not another account."""
        for exc, hint in ((gemini.WindowStuck("新对话没有打开"), True), (gemini.WindowUnavailable("文件夹列表里没有 x"), False)):
            page, tries = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}"), [7]
            real = gemini.Ui.start_conversation

            def start(ui, mode):
                if tries[0]:
                    tries[0] -= 1
                    raise exc
                return real(ui, mode)
            with mock.patch.object(gemini.Ui, "start_conversation", start):
                out = api.dispatch(self.store, dir=str(self.project(f"x = 1  # {hint}\n")), brief=BRIEF, worker=self.start(page), surface="app", files=["a.py"])
                seen, end = set(), time.time() + 30
                while self.store.get(out["task_id"])["state"] in ACTIVE and time.time() < end:
                    t = self.store.get(out["task_id"])
                    seen |= {t["message"]} if t["state"] == "needs_human" else set()
                    time.sleep(0.01)
            self.assertEqual((self.store.get(out["task_id"])["state"], {"F5" in m for m in seen if "会一直重试" in m}), ("done", {hint}))
        now = time.time()
        kv = lambda kv: accounts.View(kv, ["app"])  # noqa: E731
        for n in range(3):
            self.store.add(dict(task_id=f"b{n}", key=f"b{n}", dir=f"C:/p{n}", task_dir="x", surface="app", mode="task", state="running" if n < 2 else "queued", created=now + n, heartbeat=now, options={}))
        self.store.take_lease("b2", "me")
        self.assertEqual(self.store.claim_slot("b2", "me", lambda s: 2, kv), "app 已有 2 个任务在跑")

    def test_a_break_reminder_is_closed(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        page.dialog, page.dialog_buttons = "Time for a break?", ["Keep chatting"]
        with mock.patch.object(gemini.Ui, "ready", REAL_READY):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], page.answer_given, page.flashed), ("done", "Keep chatting", 0))
        for buttons, pressed in ((["Reminder settings", "Dismiss"], 2), (["Whatever"], 1), (["Settings", "Whatever"], None)):
            items = [{"type": "group", "cls": "mat-mdc-dialog-container"}, *({"type": "button", "name": b} for b in buttons)]
            items.insert(1, {"type": "text", "name": "Time for a break?"})
            got = read_page([{"i": n - 1, "name": "", "cls": "", **o} for n, o in enumerate(items)]).decline
            self.assertEqual(got, pressed, buttons)

    def test_another_page_of_the_desktop_app_is_left(self):
        """Seen on 1 January 2027: a search box on such a page was taken for the new layout, and the app was not used any more."""
        page, real, away = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}"), FakeGemini.items, [True]

        def items(p):
            out = real(p)
            if not away[0]:
                return out
            new = next(o["i"] for o in out if o["name"] == "发起新对话")
            p.map = {new: p.map[new]}
            return [{"i": 90, "type": "group", "name": "", "cls": "route-island-host"}, {"i": 91, "type": "edit", "name": "Search"}, out[new]]
        call = FakeBridge.call

        def press(b, cmd, timeout=30, **a):
            if cmd == "invoke" and page.map.get(a.get("i")) == "new":
                away[0] = False
            return call(b, cmd, timeout, **a)
        with mock.patch.object(FakeGemini, "items", items), mock.patch.object(FakeBridge, "call", press), mock.patch.object(gemini.Ui, "ready", REAL_READY):
            _, out = self.run_task(page)
        self.assertEqual((out["state"], away, accounts.view(self.store).rows.get("app", {}).get("ready", True)), ("done", [False], True))
        mixed = read_page([{"i": 0, "type": "group", "name": "", "cls": "route-island-host"}, {"i": 1, "type": "edit", "name": "Ask", "cls": "ql-editor ql-blank"}])
        self.assertEqual((mixed.unsupported, mixed.editor), (False, 1))

    def test_a_window_that_cannot_be_read_does_not_end_the_task(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}", busy_polls=3)
        real, broken = FakeBridge.call, [12]

        def call(b, cmd, timeout=30, **a):
            if cmd == "snapshot" and broken[0] and any(t["phase"] == "wait" for t in self.store.recent(5)):
                broken[0] -= 1
                raise gemini.WindowUnavailable("看不到")
            return real(b, cmd, timeout, **a)
        with mock.patch.object(FakeBridge, "call", call):
            root = self.project()
            out = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=self.start(page), surface="app", files=["a.py"])
            end = time.time() + 30
            while self.store.get(out["task_id"])["state"] in ACTIVE and time.time() < end:
                time.sleep(0.05)
        self.assertEqual((self.store.get(out["task_id"])["state"], len(page.sent), broken), ("done", 1, [0]))


FAKE_MCP = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    p = m.get("params") or {}
    if m["method"] == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {}}
    elif m["method"] == "tools/list": r = {"tools": [{"name": "look", "description": "Looks\\nit up", "inputSchema": {"type": "object"}}, {"name": "wipe", "description": "no"}]}
    else: r = {"content": [{"type": "text", "text": "found " + p["arguments"]["q"]}]}
    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message"})); print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


class ToolTests(FolderTests):
    """Skills, commands and MCP servers of the person's, for a Gemini whose own commands run in a sandbox."""

    def setUp(self):
        super().setUp()
        self.skills = Path(tempfile.mkdtemp(prefix="gdock-skills-"))
        skill = self.skills / "helper"
        for name, text in (("SKILL.md", "# 怎么用\nsk-" + "a" * 24), ("references/more.md", "更多"), ("scripts/run.py", "print(1)"), ("runtime/log.json", "{}"), (".env", "K=1"), ("credentials.json", "{}")):
            (skill / name).parent.mkdir(parents=True, exist_ok=True)
            (skill / name).write_text(text, "utf-8")
        (self.skills / "echo.py").write_text("import sys, os\nprint('中文', sys.argv[1:], os.getcwd())\nsys.stderr.write('warn')\nsys.exit(int(sys.argv[1] == 'bad') * 3)\n", "utf-8")
        (self.skills / "mcp.py").write_text(FAKE_MCP, "utf-8")
        (self.skills / "mcp.json").write_text(json.dumps({"mcpServers": {"lookup": {"command": sys.executable, "args": [str(self.skills / "mcp.py")]}, "geminidock": {"command": "x"}}}))
        p = mock.patch.dict(os.environ, {"GEMINIDOCK_SKILLS": str(self.skills), "GEMINIDOCK_MCP_CONFIG": str(self.skills / "mcp.json")})
        p.start()
        self.addCleanup(p.stop)

    def call(self, box, *args):
        out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(box / "tool.ps1"), *args], capture_output=True, timeout=60)
        return out.returncode, out.stdout.decode("utf-8", "replace")

    def test_a_task_uses_a_skill_a_command_and_an_mcp_server(self):
        tools.allow(self.store, "helper", run=[sys.executable, str(self.skills / "echo.py")])
        tools.allow(self.store, "lookup", mcp="lookup", only=["look"])
        seen = {}

        def work(folder, n):
            box = folder / "tools"
            seen["files"] = sorted(p.relative_to(box).as_posix() for p in box.rglob("*") if p.is_file())
            seen["skill"] = (box / "skills/helper/SKILL.md").read_text("utf-8")
            seen["guide"] = (box / "README.md").read_text("utf-8")

            def later():  # the worker answers only after the message was sent
                seen["run"] = self.call(box, "helper", "status", "--all")
                ask = box / "ask.json"
                ask.write_text(json.dumps({"tool": "helper", "args": ["bad", 'a "b" | c', "换行\n"]}), "utf-8")
                seen["file"] = self.call(box, "run", str(ask))
                seen["outside"] = self.call(box, "helper", "put", str(self.skills / "echo.py"))
                seen["unknown"] = self.call(box, "cmd", "/c", "dir")
                seen["list"] = self.call(box, "lookup", "list")
                ask.write_text(json.dumps({"tool": "lookup", "args": ["call", "look", {"q": "它"}]}), "utf-8")
                seen["mcp"] = self.call(box, "run", str(ask))
                seen["wipe"] = self.call(box, "lookup", "call", "wipe")
                self.edit(2)(folder, n)
                page.conversations[page.current][-1][2] = 0
            threading.Thread(target=later, daemon=True).start()
        page = self.gemini(work)
        page.busy_polls = 10**6
        _, out = self.run_task(page, root=self.root, tools=["helper", "lookup"], skills=["helper"])
        self.assertEqual(out["state"], "done", {k: v for k, v in seen.items() if k not in ("guide", "files", "skill")})
        self.assertEqual(seen["files"], ["README.md", "skills/helper/SKILL.md", "skills/helper/references/more.md", "tool.ps1"])
        self.assertIn("<secret>", seen["skill"])
        self.assertIn("### helper", seen["guide"])
        guide = tools.guide(Path("box"), {"far": {"run": [sys.executable, str(self.skills / "echo.py"), "--slot", "w2"], "only": []}}, [])
        self.assertIn("凡是运行 `echo.py` 的地方", guide)
        self.assertEqual(seen["run"][0], 0, seen["run"])
        self.assertIn(f"中文 ['status', '--all'] {self.root}", seen["run"][1])
        self.assertEqual(seen["file"][0], 3)
        self.assertIn("""['bad', 'a "b" | c', '换行\\n']""", seen["file"][1])
        self.assertIn("warn", seen["file"][1])
        for name, text in (("outside", "只能用这个项目文件夹里的本机文件"), ("unknown", "不能用 cmd"), ("wipe", "只放行了：look")):
            self.assertEqual(seen[name][0], 1, name)
            self.assertIn(text, seen[name][1])
        self.assertEqual(seen["list"][1].strip(), "- look：Looks it up")
        self.assertEqual((seen["mcp"][0], seen["mcp"][1].strip()), (0, "found 它"))
        folder = Path(self.store.get(out["task_id"])["task_dir"])
        self.assertIn("技能 helper、工具 helper、工具 lookup", (folder / "brief.md").read_text("utf-8"))
        self.assertFalse((folder / "tools").exists())
        self.assertEqual(len((folder / "tool-calls.jsonl").read_text("utf-8").splitlines()), 7)

    def test_only_what_the_person_allowed(self):
        for kw in ({"tools": ["helper"]}, {"skills": ["nothing"]}, {"skills": ["helper"], "mode": "chat"}, {"skills": ["helper"], "surface": "web"}):
            with self.assertRaises(BadRequest, msg=kw):
                api.dispatch(self.store, dir=str(self.root), brief=BRIEF, worker=lambda t: self.fail("started"), **{"surface": "app", **kw})
        for bad in (dict(name="x y", run=["python"]), dict(name="x", run=["no-such-program"]), dict(name="x", run=[]), dict(name="geminidock", mcp="geminidock"), dict(name="x", mcp="nope")):
            with self.assertRaises(BadRequest, msg=bad):
                tools.allow(self.store, **bad)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            a = mock.Mock(how="allow", only="status, list", run=["--", sys.executable, "x.py"])
            a.name = "helper"
            self.assertEqual(cli.tool(self.store, a), 0)
        self.assertIn("只放行：status、list", shown.getvalue())
        self.assertEqual(api.settings(self.store)["tools"], ["helper"])
        out = api.dispatch(self.store, dir=str(self.root), brief=BRIEF, worker=lambda t: None, tools=["helper"])  # with the browser first in line
        task = self.store.get(out["task_id"])
        self.assertEqual((task["surface"], store.open_choice(task)), ("app", False))
        self.assertTrue(tools.remove(self.store, "helper"))
        self.assertEqual(tools.grants(self.store), {})

    def test_local_files_stay_out_of_reach(self):
        work = self.root / "copy"
        work.mkdir()
        fine = ["/home/me/x", "/tmp/x", "https://x.com/a", "a.py", "echo a:b", str(work / "new.txt"), str(self.root / "a.py"), "--path=" + str(work / "x")]
        for arg in fine:
            tools.guard(arg, work, self.root)
        out, home = self.root.parent / "secret.txt", Path.home()
        out.write_text("s")
        inside = str(work / "a.txt")
        fine += [f"{inside};{self.root / 'a.py'}", "cd /home/me/p && ls ../q", "ls ~/no-such-folder-here && date +%Y%m%d", "-a:b", "C:no-such-file-here"]
        for arg in fine[-5:]:
            tools.guard(arg, work, self.root)
        for arg in (f"{inside};{out}", f"{inside},{out}", f"{inside} {out}", f"--in={inside} --key={out}", "~/.ssh/id_rsa", "a.txt;~/x", "%USERPROFILE%\\x", f"cat {out}", f"ls {home}", "a.txt,..\\..\\x"):
            with self.assertRaises(BadRequest, msg=arg):
                tools.guard(arg, work, self.root)
        for arg in (str(self.root / "new.txt"), "..\\..\\x", "--path=C:/Windows/win.ini", "/Windows/win.ini", "\\\\server\\share\\x", str(work) + "2"):
            with self.assertRaises(BadRequest, msg=arg):
                tools.guard(arg, work, self.root)

    def test_scripts_and_programs_that_stay_running(self):
        """A tool may leave a program running that holds on to its output, as a browser does."""
        (self.skills / "cat.py").write_text("import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
                                            "print(sys.stdin.buffer.read().decode('utf-8'))\n", "utf-8")
        (self.root / "job.mjs").write_text("做事", "utf-8")
        tools.allow(self.store, "web", run=[sys.executable, str(self.skills / "cat.py")])
        box = self.root / "box"
        tools.prepare(self.store, box, ["web"], [])
        relay, began = tools.Relay(self.store, box, self.root, self.root, ["web"], self.root / "log"), time.time()
        try:
            self.assertEqual(relay._run("web", [], "job.mjs"), (0, "做事\n", ""))
            self.assertLess(time.time() - began, 6)
            with self.assertRaises(BadRequest):
                relay._run("web", [], str(self.skills / "cat.py"))
        finally:
            relay.close()

    def test_a_call_that_was_cut_off_is_not_repeated(self):
        box = self.root / "box"
        tools.prepare(self.store, box, [], [])
        (box / "busy" / "abc.json").write_text("{}")
        tools.Relay(self.store, box, self.root, self.root, [], self.root / "log").close()
        self.assertIn("不要直接重跑", json.loads((box / "out" / "abc.json").read_text("utf-8"))["stderr"])


for _name in [n for n in dir(FolderTests) if n.startswith("test_")]:
    if _name not in vars(ToolTests):
        setattr(ToolTests, _name, None)  # they say nothing about tools


class WebOffTests(TaskCase):
    """Out of the box, and whenever the person chose so, only the desktop app is used."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(accounts.PREFS, where="app"), mock.patch.object(gemini, "browser_profiles", lambda: ["Default", "Profile 2"])):
            p.start()
            self.addCleanup(p.stop)

    def test_nobody_gets_a_browser_window(self):
        page = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}")
        for surface in ("web:Profile 2", "web", "auto"):
            _, out = self.run_task(page, root=self.project(f"x = 1  # {surface}\n"), surface=surface)
            self.assertEqual((out["state"], self.store.get(out["task_id"])["surface"]), ("done", "app"), surface)
        root = self.project("y = 1\n")  # a host that still runs the old version names one without asking here
        with mock.patch.object(accounts, "app_only", lambda store: False):
            out = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=lambda t: None, surface="web:Profile 2")
        self.assertEqual(self.store.get(out["task_id"])["surface"], "web:Profile 2")
        self.start(page)(self.store.get(out["task_id"]))
        self.assertEqual(api.wait(self.store, out["task_id"], 40)["state"], "done")
        self.assertEqual(self.store.get(out["task_id"])["surface"], "app")

    def test_what_gemini_works_on_in_a_browser_is_finished(self):
        for phase, followup, ends in (("wait", "", False), ("process", "x", False), ("send", "", False), ("send", "x", True)):
            self.store.add(dict(task_id=phase + followup, key=phase + followup, dir="x", task_dir=str(self.project()), surface="web:Profile 2", mode="task", state="running", created=1, heartbeat=1,
                                options={"followup": followup}))
            self.store.update(phase + followup, phase=phase, round=2, conv_id="a" * 16)
            w = engine.Worker(self.store, phase + followup, gemini.Driver("web:Profile 2", self.store, lambda: None))
            self.assertTrue(self.store.take_lease(phase + followup, w.owner))
            with self.assertRaises(engine.Finished) if ends else contextlib.nullcontext():
                w._keep_off_the_web()
            self.assertEqual(self.store.get(phase + followup)["surface"], "web:Profile 2")

    def test_what_is_there_already_stays_closed(self):
        self.store.add(dict(task_id="old", key="old", dir="x", task_dir=str(self.project()), surface="web:Profile 2", mode="task", state="done", created=1, heartbeat=1, options={}))
        self.store.update("old", conv_id="a" * 16)
        with self.assertRaisesRegex(GdockError, "网页端已经关闭"):
            api.followup(self.store, "old", "再来")
        with self.assertRaisesRegex(BadRequest, "网页端已经关闭"):
            api.check(self.store, "web:Profile 2")
        looked = []
        self.assertEqual(accounts.scan(self.store, look=lambda store, surface, **kw: looked.append(surface) or {"ready": True}), 0)
        self.assertEqual((looked, [a["surface"] for a in accounts.listing(self.store)]), (["app"], ["app"]))
        with self.assertRaises(BadRequest):
            mcp.check_arguments("settings", {"where": "auto"})
        with mock.patch.object(gemini, "app_path", lambda: None), self.assertRaisesRegex(GdockError, "没有装 Gemini 桌面端"):
            self.run_task(FakeGemini(lambda m, c: ""), surface="auto")

    def test_a_dead_new_chat_button(self):
        """Seen on 1 January 2027: it did nothing for most of an hour, and two tasks failed after three minutes each."""
        for detour in (True, False):
            page, real, looks = FakeGemini(lambda m, c: f"{REPORT}\n{done(m)}"), FakeBridge.call, []
            page.conversations["1" * 16], page.current = [["old", "ok", 0]], "1" * 16
            stuck = [True]

            def items(p):
                out = FAKE_ITEMS(p)
                if detour:
                    out.append({"i": len(out), "type": "link", "name": "Customize", "value": "https://gemini.google.com/customize", "rect": [0, 0, 1, 1]})
                    p.map[len(out) - 1] = "elsewhere"
                return out

            def call(b, cmd, timeout=30, **a):
                action = b.page.map.get(a.get("i")) if cmd == "invoke" else None
                if action == "elsewhere":
                    stuck[0], b.page.current = False, None
                if action == "new" and stuck[0]:
                    looks.append(1)
                    stuck[0] = detour or len(looks) < 8
                    return {}
                return real(b, cmd, timeout, **a)
            with self.subTest(detour=detour), _short_waits(), mock.patch.object(FakeGemini, "items", items), mock.patch.object(FakeBridge, "call", call):
                root = self.project(f"x = 1  # {detour}\n")
                out = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=self.start(page), files=["a.py"])
                end, states = time.time() + 30, set()
                while self.store.get(out["task_id"])["state"] in ACTIVE and time.time() < end:
                    states.add(self.store.get(out["task_id"])["state"])
                    time.sleep(0.02)
            self.assertEqual((self.store.get(out["task_id"])["state"], len(page.sent), "needs_human" in states), ("done", 1, not detour))


FAKE_ITEMS = FakeGemini.items


class RemoteTests(TaskCase):
    """The card before Gemini runs code on Google's remote computer, as seen on 31 December 2026."""

    def test_agreed_to_when_the_person_chose_that(self):
        accounts.set_prefs(self.store, remote=True)
        page = FakeGemini(lambda msg, cid: f"{REPORT}\n{done(msg)}", busy_polls=3)
        page.asks = 2
        _, out = self.run_task(page)
        self.assertEqual((out["state"], page.allowed, len(page.sent), page.flashed), ("done", ["在此对话中允许"] * 2, 1, 0))

    def test_otherwise_the_person_is_asked(self):
        page = FakeGemini(lambda msg, cid: f"{REPORT}\n{done(msg)}")
        page.asks = 1
        root = self.project()
        out = api.dispatch(self.store, dir=str(root), brief=BRIEF, worker=self.start(page), surface="app", files=["a.py"], title="算一下")
        out = api.wait(self.store, out["task_id"], 40)
        self.assertEqual((out["state"], page.allowed, len(page.sent)), ("needs_human", [], 1))
        self.assertIn("「算一下」", json.dumps(out, ensure_ascii=False))
        with page.lock:
            page.items()
            page.bridge().call("invoke", i=next(i for i, a in page.map.items() if a == ("allow", "允许一次")))
        end = time.time() + 20
        while self.store.get(out["task_id"])["state"] in ACTIVE and time.time() < end:
            time.sleep(0.05)
        self.assertEqual((self.store.get(out["task_id"])["state"], len(page.sent)), ("done", 1))

    def test_only_this_card_and_only_in_our_conversations(self):
        def look(said, asks, *after, **button):
            items = [("text", said, "screen-reader-user-query-label"), ("text", "Gemini said", "screen-reader-model-response-label"), ("group", "", "gem-banner-container"),
                     ("text", asks, "header-text"), ("button", "Allow once", ""), ("button", "Allow for this chat", ""), *after]
            return read_page([{"i": n, "type": k, "name": name, "cls": cls, **(button if k == "button" else {})} for n, (k, name, cls) in enumerate(items)])
        ours, asks = "You said 任务 0101-000000-abcdef-1：看 brief.md", "Let Gemini run this task on a remote computer with network access?"
        page = look(ours, asks)
        self.assertEqual((page.remote, page.remote_allow), (("0101-000000-abcdef", 1), 5))
        for other in (look("You said hello", asks), look(ours, "Allow Gemini to delete these files?"), look(ours, asks, disabled=True)):
            self.assertEqual((other.remote, other.remote_allow), (None, None))
        after = look(ours, asks, ("text", "You said Allow for this chat", "screen-reader-user-query-label"), ("text", "Gemini said", "screen-reader-model-response-label"), ("text", "好了", ""))
        self.assertEqual((after.remote, after.foreign_turn_last, len(after.turns)), (None, False, 1))  # not a conversation of the person's
        self.assertIn("好了", after.turns[0].text())
        self.assertTrue(look(ours, asks, ("text", "You said 顺便问一下", "screen-reader-user-query-label")).foreign_turn_last)

    def test_an_agent_cannot_choose_it(self):
        with self.assertRaises(BadRequest):
            mcp.check_arguments("settings", {"remote": True})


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
        for name, args in (("dispatch", {**BRIEF}), ("dispatch", {**BRIEF, "dir": str(HERE), "apply": "false"}), ("dispatch", {**BRIEF, "dir": str(HERE), "model": 123}), ("wait", {}), ("status", {"nope": 1}), ("dispatch", {**BRIEF, "dir": str(HERE), "files": [42]})):
            with self.assertRaises(BadRequest):
                mcp.call_tool(store, name, args)

    def test_null_arguments_in_tools_call_succeed(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "status", "arguments": None}},
        ]
        proc = subprocess.Popen([sys.executable, str(HERE.parent / "geminidock.py"), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        for m in msgs:
            proc.stdin.write(json.dumps(m).encode() + b"\n")
        proc.stdin.flush()
        by_id = {r["id"]: r for r in (json.loads(proc.stdout.readline()) for _ in range(2))}
        proc.stdin.close()
        proc.wait(10)
        proc.stdout.close()
        self.assertIn("result", by_id[2])
        self.assertFalse(by_id[2]["result"]["isError"])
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
