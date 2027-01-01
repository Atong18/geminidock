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

from . import accounts, api, gemini, tools
from .errors import GdockError
from .store import Store

UP, DOWN, LEFT, RIGHT, ENTER, BACK, QUIT = "up", "down", "left", "right", "enter", "back", "quit"
LABEL = 12  # columns for the name of a setting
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
    return "桌面端" if surface == "app" else "网页 " + surface.partition(":")[2]


def brief(problem: str) -> str:
    """What `View.why_not` says, short enough for a list."""
    known = (("还没登录", "未登录"), ("没有加载出来", "页面未加载"), ("Exception", "上次打开出错，可重扫"), ("套餐不够", "套餐不支持所选模型"))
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
    sets = [["Carbon", "Neon"], ["Carbon"], ["Neon"], ["Helium"]]
    now = p["models"] or gemini.MODELS
    sets += [now] if now not in sets else []
    models = [(m, "/".join(m) if len(m) > 1 else f"仅 {m[0]}" if m else "跟随页面",
               f"优先 {m[0]}，不可用时回退 {'、'.join(m[1:])}" if len(m) > 1 else "不可用时不发送" if m else "保持页面当前模型") for m in sets]
    rotate = [("only", "固定单号", "仅用所选账号；忙碌时排队，异常时暂停提示")] if p["default"] else []
    rotate += [("first", "故障时换", "优先用所选账号，不可用时换其他账号" if p["default"] else "高套餐优先，不可用时换其他账号"),
               ("turns", "多号轮换", "在可用账号间轮换（易触发平台多号风控）")]
    free = [(False, "禁用", "仅使用付费账号"), (True, "允许", "无可用付费账号时允许使用免费账号")]
    remote = [(False, "每次询问", "Gemini 要在联网的远程电脑上运行代码时，等你点允许"),
              (True, "自动同意", "自动点「在此对话中允许」，只限 geminidock 发起的对话；项目内容可能被带到能联网的电脑上")]
    out = []
    for name, label, choices, value in (
            ("where", "运行位置", [("web", "仅网页", "在浏览器独立窗口运行，不占用桌面端"), ("app", "仅桌面端", "使用 Gemini 桌面端当前登录的账号"),
                               ("auto", "网页优先", "优先用浏览器窗口，不可用时换桌面端"), ("app-first", "桌面优先", "优先用桌面端，不可用时换浏览器窗口")], p["where"]),
            ("rotate", "账号切换", rotate, p["rotate"]),
            ("together", "并发策略", [(False, "单号运行", "同一时间只用一个账号，要用别的账号的任务排队"),
                                  (True, "多号并行", "多个账号同时跑不同任务（易触发平台多号风控）")], p["together"]),
            ("parallel", "同时任务", [(n, f"{n} 个", "桌面端一次只跑一个任务，其余排队" if n == 1 else f"桌面端同一账号最多同时跑 {n} 个任务（官方上限 {accounts.MOST_PARALLEL} 个）")
                                  for n in sorted({1, 2, 3, 5, 8, p["parallel"]})], p["parallel"]),
            ("models", "默认模型", models, now),
            ("free", "免费账号", free[1:] if accounts.ALLOW_FREE else free, accounts.view(store).free()),
            ("remote", "远程运行", remote, p["remote"])):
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
        state = "需安装扩展" if r.get("needs_extension") else "未识别" if not r.get("scanned") and s not in v.off else brief(why) or "可用"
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
        return f"不可用：{trouble or '无可用账号，请重新扫描'}"
    who = (accounts.people(store)[goes]["mail"] if full else "") or v.rows.get(goes, {}).get("label", "") or goes
    return f"就绪 · 当前使用 {who}（{'桌面端' if goes == 'app' else '网页端'}）" + (f" · {trouble}" if trouble else "")


def chosen(store: Store, full: bool = False) -> str:
    """The account that was picked, in words."""
    v = accounts.view(store)
    s = v.prefs["default"]
    return (accounts.people(store).get(s, {}).get("mail") if full else "") or v.rows.get(s, {}).get("label", "") or place(s) if s else "自动（高套餐优先）"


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
        body = [f"\x1b[1m{fit(title, columns - 2)}\x1b[0m", "", *top]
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
            lines = [f"{pad('默认账号', LABEL)}{fit(chosen(self.store, full=True), room)}", *(pad(f.label, LABEL) + f.line(room, colour=True) for f in options),
                     f"{pad('账号开关', LABEL)}已启用 {len(rows) - off} 个" + (f"，已停用 {off} 个" if off else ""), pad("重新扫描", LABEL), "退出"]
            field = options[at - 1] if 0 < at <= len(options) else None
            about = field.choices[field.now][1] + "：" + field.choices[field.now][2] if field else {
                0: "Enter 选择默认账号", len(options) + 1: "Enter 启用或停用指定账号", len(options) + 2: "Enter 重新识别浏览器与桌面端账号"}.get(at, "")
            self.draw("GeminiDock", lines, at, [about, "", "↑↓ 移动   ←→ 切换（立即生效）   Enter 进入   Esc 退出"], status(self.store, full=True))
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
                    self.choose(str(exc), ["确定"])

    def pick_default(self) -> None:
        rows = account_rows(self.store)
        picked = self.choose("选择默认账号", [("○" if any(a["default"] for a in rows) else "●") + " 自动（高套餐优先）", *map(account_line, rows)], next((n for n, a in enumerate(rows, 1) if a["default"]), 0))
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
                steps = ["chrome://extensions 开启「开发者模式」→「加载已解压的扩展程序」：", str(gemini.EXTENSION)]
                picked = self.choose(f"{who} 为新版网页界面，需安装扩展",
                                     ["打开该账号 Chrome（已复制扩展页地址）", "复制扩展目录路径", "已安装，重新检测", "返回"], at, steps)
                if picked in (0, 1):
                    at = picked + 1
                    copy(EXTENSION_PAGE if picked == 0 else str(gemini.EXTENSION))
                    if picked == 0:
                        open_browser(row["surface"])
                    continue
                again = picked == 2
            else:
                again = self.choose(f"{who} 当前不可用", ["重新检测", "返回"], notes=[row["why"]]) == 0
            if not again:
                return
            self.draw(f"正在检测 {who} …", [], None, ["读取窗口状态，不发送消息"])
            seen = accounts.inspect(self.store, row["surface"], enroll=True, limit=60)
            if seen.get("busy"):
                self.choose(seen["problem"], ["确定"])

    def switches(self) -> None:
        at, order = 0, [a["windows"] for a in account_rows(self.store)]  # rows stay where they are while they are switched
        while True:
            now = {a["surface"]: a for a in account_rows(self.store)}
            rows = [next(now[s] for s in windows if s in now) for windows in order]
            picked = self.choose("启用 / 停用账号（Enter 切换）", [f"{'[√]' if a['on'] else '[ ]'} {account_line(a)}" for a in rows], at)
            if picked is None:
                return
            at = picked
            for s in rows[at]["windows"]:
                accounts.switch(self.store, s, not rows[at]["on"])

    def rescan(self) -> None:
        lines: list[str] = []
        hint = ["逐个读取窗口状态，不发送消息（每个约 10 秒）   Ctrl+C 停止"]

        def seen(surface: str, result: dict) -> None:
            lines.append(f"{pad(place(surface), 18)}{result.get('plan') or '套餐未知' if result['ready'] else result['problem']}")
            self.draw("正在扫描账号 …", lines, None, hint)
        self.draw("正在扫描账号 …", [], None, hint)
        try:
            out = api.list_accounts(self.store, rescan=True, budget=float("inf"), progress=seen)
        except KeyboardInterrupt:
            out = {"note": "已停止，下次继续扫描"}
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
    print(f"{pad('默认账号', LABEL)}{chosen(store, full)}")
    for f in fields(store):
        others = "、".join(text for n, (_, text, _) in enumerate(f.choices) if n != f.now)
        print(f"{pad(f.label, LABEL)}{pad(f.choices[f.now][1], 18)}" + (f"可选：{others}" if others else ""))
    print(f"{pad('本机工具', LABEL)}{'、'.join(tools.grants(store)) or '未放行'}")
    print("\n运行 geminidock 打开交互配置。")
