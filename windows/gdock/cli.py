"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import __version__, api, tools
from .accounts import ROTATE, WHERE
from .errors import GdockError
from .protocol import TEMPLATE, parse_brief
from .store import ACTIVE, NEEDS_HUMAN, STATE_DIR, Store

EXIT = {"done": 0, "partial": 3, "blocked": 4, "needs_human": 17, "failed": 16, "timeout": 124, "cancelled": 130}


def show(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def show_accounts(out: dict) -> None:
    for a in out["accounts"]:
        print("  ".join(x for x in (f"{a['surface']:<16}", f"{a['plan'] or '-':<6}", a["account"], a["model"] and f"模型 {a['model']}", a.get("default") and "默认", a["state"], a["running"] and f"正在跑 {a['running']} 个任务") if x))
    if out.get("left_open"):
        print(f"这些窗口正在使用或没能关掉，还开着：{'、'.join(out['left_open'])}", file=sys.stderr)
    if out.get("note"):
        print(out["note"], file=sys.stderr)


def follow(store: Store, task_ids: list[str]) -> int:
    """Wait for all of them. A person at a terminal sees the progress; an agent that runs this in the background gets only the outcome."""
    live, last, began = sys.stderr.isatty(), {}, time.monotonic()
    while True:
        outs = api.wait_all(store, task_ids, 5)
        for out in outs:
            if live and out["message"] != last.get(out["task_id"]):
                last[out["task_id"]] = out["message"]
                print(f"[{out['elapsed_sec']:>4}s] {out['title'] + ' ' if len(outs) > 1 else ''}{out['state']}: {out['message']}", file=sys.stderr, flush=True)
        stuck = [o for o in outs if o["state"] == NEEDS_HUMAN]
        if stuck and time.monotonic() - began >= api.RECOVER:
            for out in stuck:
                print(f"{out['title']}（{out['task_id']}）需要用户处理：{out['message']}", file=sys.stderr)
            print(f"处理后任务会自动继续，用 wait {' '.join(task_ids)} 接着看。", file=sys.stderr)
            return EXIT[NEEDS_HUMAN]
        if all(o["state"] not in ACTIVE for o in outs):
            for out in outs:
                print(out["result_path"], flush=True)
                if not live:
                    print(f"{out['title']}（{out['task_id']}）\n{out.get('result') or out['message']}\n", file=sys.stderr, flush=True)
            return next((code for code in (EXIT.get(o["state"], 1) for o in outs) if code), 0)


def tool(store: Store, a) -> int:
    """What the person lets Gemini use. Only here, not over MCP, so that no agent does it for them."""
    only = [x.strip() for x in getattr(a, "only", "").split(",") if x.strip()]
    if a.how == "allow":
        tools.allow(store, a.name, run=a.run[1:] if a.run[:1] == ["--"] else a.run, only=only)
    elif a.how == "mcp":
        tools.allow(store, a.name, mcp=a.name, only=only)
    elif a.how == "remove" and not tools.remove(store, a.name):
        print(f"本来就没有放行 {a.name}", file=sys.stderr)
    now = tools.grants(store)
    for name, g in now.items():
        print(f"{name}  {'MCP' if g.get('mcp') else subprocess.list2cmdline(g['run'])}  {'只放行：' + '、'.join(g['only']) if g['only'] else '全部放行'}")
    if not now:
        print("还没有放行任何工具")
    left = [s for s in tools.servers() if s not in now]
    if left and a.how in (None, "list"):
        print(f"本机还有这些 MCP 没有放行：{'、'.join(left)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="geminidock", description="把独立任务派给 Gemini 桌面端或网页端，在后台完成并验收。")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")  # without a command: the settings menu

    d = sub.add_parser("dispatch", help="派一件新任务")
    d.add_argument("--dir", required=True, help="项目目录")
    d.add_argument("--brief", required=True, help="任务书 markdown 文件，需含背景、目标、范围、验收标准；- 表示标准输入")
    d.add_argument("--file", action="append", default=[], help="附上的文件或通配，可重复")
    d.add_argument("--allow", action="append", default=[], help="允许写入的路径或通配，可重复")
    d.add_argument("--check", action="append", default=[], help="验收命令，可重复")
    d.add_argument("--surface", default="auto", help="auto | app | web | web:<浏览器用户目录>")
    d.add_argument("--title", default="", help="任务名，也是 Gemini 里那条对话的名字；不写就取目标的开头")
    d.add_argument("--mode", default="task", choices=["task", "chat"])
    d.add_argument("--model", default=None, help="指定模型或逗号分隔备选顺序，如 Carbon,Neon / Helium")
    d.add_argument("--timeout", type=float, help="时限（分钟），默认不限；到了时限也只在 Gemini 已经停下时才结束")
    d.add_argument("--tool", action="append", default=[], help="Gemini 可以用的本机工具，要先放行，可重复")
    d.add_argument("--skill", action="append", default=[], help="给 Gemini 用的技能，可重复")
    d.add_argument("--no-apply", action="store_true", help="只保存提案，不写入项目")
    d.add_argument("--no-wait", action="store_true", help="派发后立即返回")

    f = sub.add_parser("followup", help="在原对话里追问")
    f.add_argument("task_id")
    f.add_argument("text", help="追问内容；@文件名 表示从文件读取")
    f.add_argument("--file", action="append", default=[])
    f.add_argument("--check", action="append", default=None)
    f.add_argument("--no-wait", action="store_true")

    sub.add_parser("wait", help="等待任务结束，可以写几个").add_argument("task_id", nargs="+")
    for name, text in (("cancel", "取消任务"), ("revert", "撤销任务的改动")):
        sub.add_parser(name, help=text).add_argument("task_id")
    sub.add_parser("status", help="查看进度").add_argument("task_id", nargs="?")
    sub.add_parser("check", help="检查环境，不发送消息").add_argument("--surface", default="auto")
    ac = sub.add_parser("accounts", help="列出可用账号；第一次会逐个打开浏览器用户识别套餐")
    ac.add_argument("--rescan", action="store_true", help="重新识别所有账号")
    ac.add_argument("--enable", action="append", default=[], metavar="SURFACE", help="恢复参与自动分配，可重复")
    ac.add_argument("--disable", action="append", default=[], metavar="SURFACE", help="不参与自动分配，可重复")
    sub.add_parser("menu", help="打开设置菜单，不写命令也一样")
    sub.add_parser("use", help="设默认账号，如 use anna、use \"web:Profile 2\"；use auto 取消").add_argument("account")
    se = sub.add_parser("settings", help="查看或修改设置")
    se.add_argument("--default", metavar="账号", help="默认账号：邮箱或名字的一部分、web:<浏览器用户目录>、app；auto 为不固定")
    se.add_argument("--where", choices=list(WHERE), help="；".join(f"{k} {v}" for k, v in WHERE.items()))
    se.add_argument("--rotate", choices=list(ROTATE), help="；".join(f"{k} {v}" for k, v in ROTATE.items()))
    se.add_argument("--parallel", type=int, metavar="N", help="桌面端一个账号同时跑几个任务，1 到 15，默认 3")
    se.add_argument("--together", choices=["on", "off"], help="几个账号能不能同时跑任务，默认不能")
    se.add_argument("--model", help="默认模型，可用逗号写备选顺序；auto 恢复原样")
    se.add_argument("--free", choices=["on", "off"], help="是否使用免费账号")
    se.add_argument("--remote", choices=["on", "off"], help="Gemini 要在联网的远程电脑上运行代码时，是否自动同意，默认每次等你点")
    to = sub.add_parser("tool", help="放行给 Gemini 用的本机工具：不写就列出，allow <名字> -- <命令>，mcp <MCP 名>，remove <名字>")
    how = to.add_subparsers(dest="how")
    al = how.add_parser("allow", help="放行一个命令行工具，如 allow mytool -- python C:/tools/mytool.py")
    al.add_argument("name")
    al.add_argument("--only", default="", help="只放行这些子命令，逗号分开；不写就是全部")
    al.add_argument("run", nargs=argparse.REMAINDER, help="-- 后面写命令")
    mc = how.add_parser("mcp", help="放行一个已经在本机配置好的 MCP")
    mc.add_argument("name")
    mc.add_argument("--only", default="", help="只放行这些功能，逗号分开；不写就是全部")
    how.add_parser("remove", help="收回").add_argument("name")
    how.add_parser("list", help="列出已经放行的")
    th = sub.add_parser("thinking", help="桌面端任务模式的思考强度：on 解锁低中高三档并默认用高，off 还原")
    th.add_argument("action", choices=["status", "on", "off"])
    th.add_argument("--backup-dir", help="原始文件的备份不在默认位置时指明")
    sub.add_parser("template", help="打印任务书模板")
    sub.add_parser("mcp", help="以 stdio MCP 服务运行")
    s = sub.add_parser("setup", help="把 MCP 服务接入宿主 Agent；powershell 则加入 geminidock 和 /geminidock 命令")
    s.add_argument("agent", choices=["antigravity", "claude-code", "codex", "cursor", "claude-desktop", "powershell", "print"])
    sub.add_parser("worker").add_argument("task_id")
    a = p.parse_args(argv)

    try:
        if a.cmd == "template":
            print(TEMPLATE)
            return 0
        if a.cmd == "setup":
            from .setup import install
            print(install(a.agent))
            return 0
        if a.cmd == "mcp":
            from .mcp import serve
            return serve()
        if a.cmd == "worker":
            return run_worker(a.task_id)
        store = Store()
        if a.cmd == "tool":
            return tool(store, a)
        if a.cmd == "thinking":
            return thinking(store, a.action, a.backup_dir)
        if a.cmd in (None, "menu", "use", "settings"):
            from . import menu
            if a.cmd in ("use", "settings"):
                asked = {"default": a.account} if a.cmd == "use" else {k: getattr(a, k) for k in ("default", "where", "rotate", "model", "parallel")} | {k: None if getattr(a, k) is None else getattr(a, k) == "on" for k in ("free", "together", "remote")}
                api.settings(store, **asked)
            elif menu.interactive():
                menu.open_menu(store)
            elif a.cmd is None:
                p.print_help()
            menu.print_overview(store)
            return 0
        if a.cmd == "dispatch":
            raw = sys.stdin.buffer.read().decode("utf-8-sig") if a.brief == "-" else Path(a.brief).read_text("utf-8-sig")
            out = api.dispatch(store, dir=str(Path(a.dir).expanduser().absolute()), brief=parse_brief(raw), files=a.file, allow=a.allow, checks=a.check, surface=a.surface,
                               title=a.title, mode=a.mode, model=a.model, timeout_min=a.timeout, apply=not a.no_apply, tools=a.tool, skills=a.skill)
        elif a.cmd == "followup":
            text = Path(a.text[1:]).read_text("utf-8-sig") if a.text.startswith("@") else a.text
            out = api.followup(store, a.task_id, text, files=a.file, checks=a.check)
        elif a.cmd == "accounts":
            seen = lambda s, r: print(f"{s}: {r.get('plan') or '套餐未知' if r['ready'] else r['problem']}", file=sys.stderr, flush=True)  # noqa: E731
            show_accounts(api.list_accounts(store, a.rescan, a.enable, a.disable, budget=float("inf"), progress=seen))
            return 0
        elif a.cmd == "wait":
            return follow(store, a.task_id)
        else:
            call = {"status": lambda: api.status(store, a.task_id), "cancel": lambda: api.cancel(store, a.task_id),
                    "revert": lambda: api.revert(store, a.task_id), "check": lambda: api.check(store, a.surface)}[a.cmd]
            out = call()
            show(out)
            return 0 if out.get("ready", True) else 1
        for w in out.get("warnings", []):
            print(f"提醒：{w}", file=sys.stderr)
        if out.get("note"):
            print(out["note"], file=sys.stderr)
        print(f"任务 {out['task_id']}", file=sys.stderr)
        if a.no_wait:
            show(out)
            return 0
        return follow(store, [out["task_id"]])
    except GdockError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已停止等待，任务仍在后台继续。", file=sys.stderr)
        return 130


def thinking(store: Store, action: str, backup_dir: str | None) -> int:
    """Run the patch in windows/thinking, a program of its own under another licence."""
    if action != "status" and any(t["surface"] in ("app", "auto") for t in store.recent(200, active_only=True)):
        raise GdockError("桌面端还有任务没做完，等它结束再改，否则会被打断")
    script = Path(__file__).resolve().parent.parent / "thinking" / "patch_gemini.py"
    args = {"status": ["status"], "on": ["apply", "--restart"], "off": ["restore", "--restart"]}[action]
    return subprocess.run([sys.executable, "-X", "utf8", str(script), *args, *(["--backup-dir", backup_dir] if backup_dir else [])], stdin=subprocess.DEVNULL).returncode


def run_worker(task_id: str) -> int:
    from .engine import Worker
    store = Store()
    try:
        Worker(store, task_id, look_after=lambda: api.sweep(store)).run()
        return 0
    except Exception:
        log = STATE_DIR / "worker-errors.log"
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"--- {task_id}\n{traceback.format_exc()}\n")
        return 1
