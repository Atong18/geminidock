"""The settings menu: `geminidock` without arguments, in a terminal.

Everything it changes goes through `accounts`, so the command line and the MCP tool do exactly the same.
"""

from __future__ import annotations

import contextlib
import ctypes
import msvcrt
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass

from . import accounts, api, gemini
from .errors import GdockError
from .store import Store

UP, DOWN, LEFT, RIGHT, ENTER, BACK, QUIT = "up", "down", "left", "right", "enter", "back", "quit"
LABEL = 14  # columns for the name of a setting
EXTENSION_PAGE = "chrome://extensions"
_STYLE = re.compile(r"\x1b\[[0-9;]*m")


def read_key() -> str:
    c = msvcrt.getwch()
    if c in "\x00\xe0":
        return {"H": UP, "P": DOWN, "K": LEFT, "M": RIGHT}.get(msvcrt.getwch(), "")
    if c == "\x1b" and msvcrt.kbhit():  # some terminals send arrow keys as a sequence
        return {"[A": UP, "[B": DOWN, "[D": LEFT, "[C": RIGHT}.get(msvcrt.getwch() + msvcrt.getwch(), "")
    return {"\r": ENTER, "\n": ENTER, "\x1b": BACK, "\x08": BACK, "q": BACK, "\x03": QUIT, "k": UP, "j": DOWN}.get(c, c)


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in _STYLE.sub("", text))


def fit(text: str, room: int) -> str:
    """Cut to that many columns; Chinese characters take two."""
    if width(text) <= room:
        return text
    out = ""
    for c in text:
        if width(out + c) > room - 1:
            break
        out += c
    return out + "…"


def pad(text: str, room: int) -> str:
    text = fit(text, room)
    return text + " " * (room - width(text))


def place(surface: str) -> str:
    return "桌面应用" if surface == "app" else "网页 " + surface.partition(":")[2]


def brief(problem: str) -> str:
    """What `View.why_not` says, short enough for a list."""
    known = (("还没登录", "还没登录"), ("没有加载出来", "页面打不开"), ("Exception", "上次打开出错，可重新扫描"), ("套餐不够", "套餐不够用所选的模型"))
    return next((short for part, short in known if part in problem), problem)


@dataclass
class Field:
    """A setting with a few fixed choices, all of which are shown."""

    name: str  # as in accounts.PREFS
    label: str
    choices: list[tuple[object, str, str]]  # value, what is shown, what it means
    now: int

    def line(self, room: int, colour: bool = False) -> str:
        """`[the current choice]  the  others`, or how many others there are if they do not fit."""
        texts = [f"[{text}]" if n == self.now else text for n, (_, text, _) in enumerate(self.choices)]
        if width("  ".join(texts)) > room:
            return fit(f"{texts[self.now]}  ←→ 还有 {len(texts) - 1} 个可选", room)
        if colour:
            texts[self.now] = f"\x1b[7m{texts[self.now]}\x1b[27m"
        return "  ".join(texts)


def fields(store: Store) -> list[Field]:
    p = accounts.view(store).prefs
    risky = "。Google 容易把这当成多号刷量"
    sets = [["Carbon", "Neon"], ["Carbon"], ["Neon"], ["Helium"]]
    now = p["models"] or gemini.MODELS
    sets += [now] if now not in sets else []
    models = [(m, "先" + "后".join(m) if len(m) > 1 else f"只用{m[0]}" if m else "不指定", f"{m[0]} 用不了时才用 {'、'.join(m[1:])}" if len(m) > 1 else "用不了就不跑" if m else "用页面上当前的模型") for m in sets]
    rotate = [("only", "只用这个账号", "只用上面选的账号，它忙就排队，用不了就停下来告诉你")] if p["default"] else []
    rotate += [("first", "用不了才换", "先用上面选的账号，用不了才换别的" if p["default"] else "套餐高的优先，用不了才换别的"), ("turns", "轮流", "所有可用的账号轮着来" + risky)]
    free = [(False, "不用", "只用付费账号"), (True, "也用", "没有付费账号可用时也用免费账号")]
    out = []
    for name, label, choices, value in (
            ("where", "在哪里跑", [("web", "只用网页", "在 Chrome 里给账号开独立的 Gemini 窗口，不碰桌面应用"), ("app", "只用桌面应用", "用 Gemini 桌面应用里登录着的那个账号"),
                               ("auto", "网页优先", "先用网页窗口，都用不了再用桌面应用"), ("app-first", "应用优先", "先用桌面应用，用不了再用网页窗口")], p["where"]),
            ("rotate", "换不换账号", rotate, p["rotate"]),
            ("together", "同时跑几个", [(False, "一次一个", "一个账号跑完，下一件才开始"), (True, "几个一起", "几个账号同时跑" + risky)], p["together"]),
            ("models", "用哪个模型", models, now),
            ("free", "免费账号", free[1:] if accounts.ALLOW_FREE else free, accounts.view(store).free())):
        out.append(Field(name, label, choices, next((n for n, c in enumerate(choices) if c[0] == value), 0)))
    return out


def account_rows(store: Store) -> list[dict]:
    """One entry for every Google account, whichever windows it is in: the chosen one on top, then those that work."""
    v, who, groups = accounts.view(store), accounts.people(store), {}
    for s in v.names:
        groups.setdefault(who[s]["id"], []).append(s)
    app_first, out = v.prefs["where"] == "app-first", []
    for windows in groups.values():
        windows.sort(key=lambda s: (bool(v.why_not(s, "chat")), (s == "app") != app_first))
        s = windows[0]
        r, why = v.rows.get(s, {}), v.why_not(s, "chat")
        state = "要先装扩展" if r.get("needs_extension") else "还没识别" if not r.get("scanned") and s not in v.off else brief(why) or "可用"
        shown = [w for w in windows if v.rows.get(w, {}).get("scanned")] or windows[:1]
        out.append({"surface": s, "windows": windows, "place": "、".join(map(place, shown)), "mail": who[s]["mail"], "name": who[s]["name"], "plan": r.get("plan", ""), "state": state,
                    "why": why, "needs_extension": bool(r.get("needs_extension")), "default": any(map(v.is_default, windows)), "on": any(w not in v.off for w in windows)})
    return sorted(out, key=lambda a: (not a["default"], bool(a["why"]), -accounts.rank(a["plan"])))


def account_line(a: dict) -> str:
    return f"{'●' if a['default'] else '○'} {pad(a['mail'] or a['name'] or a['surface'], 30)} {pad(a['plan'] or '-', 6)} {pad(a['place'], 24)} {a['state']}"


def status(store: Store, full: bool = False) -> str:
    """Can it be used right now, and where does the next task go? `full` shows the whole address, which is only for
    the person's own terminal."""
    v, goes, trouble = accounts.view(store), accounts.next_up(store), accounts.default_trouble(store)
    if not goes:
        return f"现在用不了：{trouble or '没有能用的账号，试试重新扫描'}"
    who = (accounts.people(store)[goes]["mail"] if full else "") or v.rows.get(goes, {}).get("label", "") or goes
    return f"可以用。下一件活：{who}，{'桌面应用' if goes == 'app' else '网页窗口'}" + (f"。{trouble}" if trouble else "")


def chosen(store: Store, full: bool = False) -> str:
    """The account that was picked, in words."""
    v = accounts.view(store)
    s = v.prefs["default"]
    return (accounts.people(store).get(s, {}).get("mail") if full else "") or v.rows.get(s, {}).get("label", "") or place(s) if s else "不固定，套餐高的优先"


class Menu:
    def __init__(self, store: Store, key=read_key, write=None, size=shutil.get_terminal_size):
        self.store, self.key, self.size = store, key, size
        self.write = write or (lambda text: (sys.stdout.write(text), sys.stdout.flush()))

    # ---- screen ------------------------------------------------------------------------

    def draw(self, title: str, rows: list[str], at: int | None, notes: list[str], head: str = "") -> None:
        columns, lines = self.size()
        top = [fit(head, columns - 2), ""] if head else []
        room = max(3, lines - len(notes) - len(top) - 6)
        first = max(0, min((at or 0) - room // 2, len(rows) - room))
        body = [f"\x1b[1m{title}\x1b[0m", "", *top]
        for n, row in enumerate(rows[first:first + room], first):
            row = row if "\x1b" in row else fit(row, columns - 4)  # rows with colours are made to fit already
            body.append(f"\x1b[36m› {row}\x1b[0m" if n == at else f"  {row}")
        body += [""] + [f"\x1b[2m{fit(n, columns - 2)}\x1b[0m" for n in notes]
        self.write("\x1b[H\x1b[J" + "\r\n".join(body))

    def choose(self, title: str, rows: list[str], at: int = 0, notes: list[str] | None = None) -> int | None:
        """The row that was picked, or None to go back."""
        while True:
            self.draw(title, rows, at, [*(notes or []), "↑↓ 选择   Enter 确定   Esc 返回"])
            key = self.key()
            if key == QUIT:
                raise KeyboardInterrupt
            if key in (UP, DOWN):
                at = (at + (1 if key == DOWN else -1)) % len(rows)
            elif key == ENTER:
                return at
            elif key == BACK:
                return None
            elif key.isdecimal() and 1 <= int(key) <= len(rows):
                return int(key) - 1

    # ---- pages -------------------------------------------------------------------------

    def run(self) -> None:
        self.write("\x1b[?1049h\x1b[?25l")
        try:
            with contextlib.suppress(KeyboardInterrupt):
                self.main()
        finally:
            self.write("\x1b[?25h\x1b[?1049l")

    def main(self) -> None:
        at = 0
        while True:
            options, rows = fields(self.store), account_rows(self.store)
            off = sum(not a["on"] for a in rows)
            pages = {0: self.pick_default, len(options) + 1: self.switches, len(options) + 2: self.rescan}
            last = len(options) + 3
            room = self.size()[0] - 4 - LABEL
            lines = [f"{pad('用哪个账号', LABEL)}{fit(chosen(self.store, full=True), room)}", *(pad(f.label, LABEL) + f.line(room, colour=True) for f in options),
                     f"{pad('开关账号', LABEL)}{len(rows) - off} 个参与" + (f"，{off} 个停用" if off else ""), pad("重新扫描", LABEL), "退出"]
            field = options[at - 1] if 0 < at <= len(options) else None
            about = field.choices[field.now][1] + "：" + field.choices[field.now][2] if field else {
                0: "按 Enter 换一个账号", len(options) + 1: "按 Enter 选择哪些账号可以接活", len(options) + 2: "按 Enter 开始。换了登录账号或套餐以后用"}.get(at, "")
            self.draw("GeminiDock 设置", lines, at, [about, "", "↑↓ 选一行   ←→ 换选项，马上生效   Enter 打开   Esc 退出"], status(self.store, full=True))
            key = self.key()
            if key == QUIT:
                raise KeyboardInterrupt
            if key == BACK or key == ENTER and at == last:
                return
            if key in (UP, DOWN):
                at = (at + (1 if key == DOWN else -1)) % (last + 1)
            elif key.isdecimal() and 1 <= int(key) <= last + 1:
                at = int(key) - 1
            elif key in (LEFT, RIGHT, ENTER):
                try:
                    if field:
                        accounts.set_prefs(self.store, **{field.name: field.choices[(field.now + (-1 if key == LEFT else 1)) % len(field.choices)][0]})
                    elif at in pages and key == ENTER:
                        pages[at]()
                except GdockError as exc:
                    self.choose(str(exc), ["知道了"])

    def pick_default(self) -> None:
        rows = account_rows(self.store)
        picked = self.choose("用哪个账号（● 是现在用的）", [("○" if any(a["default"] for a in rows) else "●") + " 不固定，套餐高的优先", *map(account_line, rows)], next((n for n, a in enumerate(rows, 1) if a["default"]), 0))
        if picked is None:
            return
        accounts.set_prefs(self.store, default=rows[picked - 1]["surface"] if picked else "")
        if picked and rows[picked - 1]["on"]:
            self.repair(rows[picked - 1]["surface"])

    def repair(self, surface: str) -> None:
        """The account was chosen but cannot be used yet: help with that right away."""
        at = 0
        while True:
            row = next(a for a in account_rows(self.store) if surface in a["windows"])
            if not row["why"]:
                return
            who = row["mail"] or place(surface)
            if row["needs_extension"]:
                steps = ["在 chrome://extensions 右上角打开「开发者模式」，点「加载已解压的扩展程序」，再选扩展文件夹：", str(gemini.EXTENSION)]
                picked = self.choose(f"{who} 用的是 Gemini 新界面，要先装一次小扩展",
                                     ["打开这个账号的 Chrome（扩展页地址已复制，粘到地址栏）", "复制扩展文件夹的路径", "装好了，检查一下", "以后再说"], at, steps)
                if picked in (0, 1):
                    at = picked + 1
                    copy(EXTENSION_PAGE if picked == 0 else str(gemini.EXTENSION))
                    if picked == 0:
                        open_browser(row["surface"])
                    continue
                again = picked == 2
            else:
                again = self.choose(f"{who} 现在用不了", ["重新检查一次", "以后再说"], notes=[row["why"]]) == 0
            if not again:
                return
            self.draw(f"正在检查 {who} …", [], None, ["会打开它的 Gemini 窗口看一眼，不发送消息"])
            seen = accounts.inspect(self.store, row["surface"], enroll=True, limit=60)
            if seen.get("busy"):
                self.choose(seen["problem"], ["知道了"])

    def switches(self) -> None:
        at, order = 0, [a["windows"] for a in account_rows(self.store)]  # rows stay where they are while they are switched
        while True:
            now = {a["surface"]: a for a in account_rows(self.store)}
            rows = [next(now[s] for s in windows if s in now) for windows in order]
            picked = self.choose("哪些账号参与（Enter 切换）", [f"{'[√]' if a['on'] else '[ ]'} {account_line(a)}" for a in rows], at)
            if picked is None:
                return
            at = picked
            for s in rows[at]["windows"]:
                accounts.switch(self.store, s, not rows[at]["on"])

    def rescan(self) -> None:
        lines: list[str] = []

        def seen(surface: str, result: dict) -> None:
            lines.append(f"{pad(place(surface), 18)}{result.get('plan') or '套餐未知' if result['ready'] else result['problem']}")
            self.draw("正在扫描账号 …", lines, None, ["会逐个打开窗口看一眼，不发送消息，每个约 10 秒   Ctrl+C 停止"])
        self.draw("正在扫描账号 …", [], None, ["会逐个打开窗口看一眼，不发送消息，每个约 10 秒   Ctrl+C 停止"])
        try:
            out = api.list_accounts(self.store, rescan=True, budget=float("inf"), progress=seen)
        except KeyboardInterrupt:
            out = {"note": "已停止，下次会接着扫"}
        self.choose("扫描结果", ["返回"], notes=[*lines, *([out["note"]] if out.get("note") else [])])


def copy(text: str) -> None:
    subprocess.run(["clip"], input=text.encode("utf-16"), check=False)


def open_browser(surface: str) -> None:
    """A new tab in that browser profile. Chrome does not open its extensions page from the command line."""
    browser, profile = gemini.browser_path(), surface.partition(":")[2]
    if browser:
        gemini.spawn_detached([str(browser), *([f"--profile-directory={profile}"] if profile else []), "about:blank"])


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def open_menu(store: Store) -> None:
    kernel = ctypes.windll.kernel32
    out, mode = kernel.GetStdHandle(-11), ctypes.c_uint()
    if kernel.GetConsoleMode(out, ctypes.byref(mode)):
        kernel.SetConsoleMode(out, mode.value | 4)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING, for the Windows PowerShell window
    Menu(store).run()


def print_overview(store: Store) -> None:
    full = interactive()
    print(status(store, full))
    print()
    print(f"{pad('用哪个账号', LABEL)}{chosen(store, full)}")
    for f in fields(store):
        others = "、".join(text for n, (_, text, _) in enumerate(f.choices) if n != f.now)
        print(f"{pad(f.label, LABEL)}{pad(f.choices[f.now][1], 18)}" + (f"还可以选：{others}" if others else ""))
    print("\n要改就输入 geminidock 打开菜单，用方向键选。")
