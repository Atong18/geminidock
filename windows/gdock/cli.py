"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from . import __version__, api
from .errors import GdockError
from .protocol import TEMPLATE, parse_brief
from .store import ACTIVE, NEEDS_HUMAN, STATE_DIR, Store

EXIT = {"done": 0, "partial": 3, "blocked": 4, "needs_human": 17, "failed": 16, "timeout": 124, "cancelled": 130}


def show(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def show_accounts(out: dict) -> None:
    for a in out["accounts"]:
        print("  ".join(x for x in (f"{a['surface']:<16}", f"{a['plan'] or '-':<6}", a["account"], a["model"] and f"模型 {a['model']}", a["state"], a["running"] and f"正在跑 {a['running']} 个任务") if x))
    if out.get("left_open"):
        print(f"这些窗口正在使用或没能关掉，还开着：{'、'.join(out['left_open'])}", file=sys.stderr)
    if out.get("note"):
        print(out["note"], file=sys.stderr)


def follow(store: Store, task_id: str) -> int:
    last = None
    while True:
        out = api.wait(store, task_id, 5)
        if out["message"] != last:
            last = out["message"]
            print(f"[{out['elapsed_sec']:>4}s] {out['state']}: {last}", file=sys.stderr, flush=True)
        if out["state"] not in ACTIVE:
            print(out["result_path"])
            return EXIT.get(out["state"], 1)
        if out["state"] == NEEDS_HUMAN:
            print(f"处理后任务会自动继续，用 wait {task_id} 接着看。", file=sys.stderr)
            return EXIT[NEEDS_HUMAN]


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="geminidock", description="把独立任务派给 Gemini 桌面端或网页端，在后台完成并验收。")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dispatch", help="派一件新任务")
    d.add_argument("--dir", required=True, help="项目目录")
    d.add_argument("--brief", required=True, help="任务书 markdown 文件，需含背景、目标、范围、验收标准；- 表示标准输入")
    d.add_argument("--file", action="append", default=[], help="附上的文件或通配，可重复")
    d.add_argument("--allow", action="append", default=[], help="允许写入的路径或通配，可重复")
    d.add_argument("--check", action="append", default=[], help="验收命令，可重复")
    d.add_argument("--surface", default="auto", help="auto | app | web | web:<浏览器用户目录>")
    d.add_argument("--mode", default="task", choices=["task", "chat"])
    d.add_argument("--timeout", type=float, default=40, help="时限（分钟）")
    d.add_argument("--no-apply", action="store_true", help="只保存提案，不写入项目")
    d.add_argument("--no-wait", action="store_true", help="派发后立即返回")

    f = sub.add_parser("followup", help="在原对话里追问")
    f.add_argument("task_id")
    f.add_argument("text", help="追问内容；@文件名 表示从文件读取")
    f.add_argument("--file", action="append", default=[])
    f.add_argument("--check", action="append", default=None)
    f.add_argument("--no-wait", action="store_true")

    for name, text in (("wait", "等待任务结束"), ("cancel", "取消任务"), ("revert", "撤销任务的改动")):
        sub.add_parser(name, help=text).add_argument("task_id")
    sub.add_parser("status", help="查看进度").add_argument("task_id", nargs="?")
    sub.add_parser("check", help="检查环境，不发送消息").add_argument("--surface", default="auto")
    ac = sub.add_parser("accounts", help="列出可用账号；第一次会逐个打开浏览器用户识别套餐")
    ac.add_argument("--rescan", action="store_true", help="重新识别所有账号")
    ac.add_argument("--enable", action="append", default=[], metavar="SURFACE", help="恢复参与自动分配，可重复")
    ac.add_argument("--disable", action="append", default=[], metavar="SURFACE", help="不参与自动分配，可重复")
    sub.add_parser("template", help="打印任务书模板")
    sub.add_parser("mcp", help="以 stdio MCP 服务运行")
    s = sub.add_parser("setup", help="把 MCP 服务接入宿主 Agent")
    s.add_argument("agent", choices=["antigravity", "claude-code", "codex", "cursor", "claude-desktop", "print"])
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
        if a.cmd == "dispatch":
            raw = sys.stdin.buffer.read().decode("utf-8-sig") if a.brief == "-" else Path(a.brief).read_text("utf-8-sig")
            out = api.dispatch(store, dir=str(Path(a.dir).expanduser().absolute()), brief=parse_brief(raw), files=a.file, allow=a.allow, checks=a.check, surface=a.surface,
                               mode=a.mode, timeout_min=a.timeout, apply=not a.no_apply)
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
        return follow(store, out["task_id"])
    except GdockError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已停止等待，任务仍在后台继续。", file=sys.stderr)
        return 130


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
