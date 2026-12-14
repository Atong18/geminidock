"""Stdio MCP server (JSON-RPC 2.0, one message per line). Standard library only."""

from __future__ import annotations

import json
import sys
import threading

from . import __version__, api
from .errors import BadRequest, GdockError
from .protocol import SECTIONS
from .store import Store

INSTRUCTIONS = """把一件独立的工作派给用户的 Gemini（桌面端或网页端的任务模式）在后台完成。
Gemini 看不到你和用户的对话，也看不到这台电脑，所以 background / goal / scope / acceptance 要写到不看上下文也能开工；用 files 附上它必须看的文件（它也可以自己索要）。
流程：dispatch 立即返回 task_id，然后反复调用 wait 直到 state 不是 queued/running。结束后先检查 result 和 git diff，再决定是否用 followup 让同一个 Gemini 对话返工。
账号默认自动分配：优先用套餐高、空闲的账号。用户没有点名账号时不要填 surface；结果里有 skipped_accounts 就告诉用户哪些账号用不了。
state=needs_human 时，把 action_required 原样告诉用户，用户处理后任务会自动继续，继续 wait 即可。不要为同一件事重复 dispatch。"""

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
_STR = {"type": "string"}
_LIST = {"type": "array", "items": _STR}


def _tool(name: str, description: str, props: dict, required=()) -> dict:
    return {"name": name, "description": description, "inputSchema": {"type": "object", "properties": props, "required": list(required)}}


TOOLS = [
    _tool("dispatch", "派一件新任务给 Gemini，立即返回 task_id。改动由本机程序写入项目并运行验收命令，不合格会自动退回 Gemini 修改。", {
        "dir": {**_STR, "description": "项目文件夹绝对路径"},
        "background": {**_STR, "description": "背景：项目是什么、现状、为什么做。写给完全没有上下文的人"},
        "goal": {**_STR, "description": "目标：要实现或修复什么，期望的最终行为"},
        "scope": {**_STR, "description": "范围：允许改什么，禁止动什么"},
        "acceptance": {**_STR, "description": "验收标准：怎样算完成"},
        "constraints": {**_STR, "description": "其他约束：代码风格、兼容性等"},
        "files": {**_LIST, "description": "随任务附上的文件，相对路径或通配，如 src/parser.py、tests/**/*.py"},
        "allow": {**_LIST, "description": "只允许写入这些路径或通配；不填则项目内都可以"},
        "checks": {**_LIST, "description": "写入改动后在项目目录运行的验收命令，如 python -m pytest -q tests/test_parser.py"},
        "surface": {**_STR, "description": "auto（默认，自动选套餐最高的空闲账号）、app（桌面端）、web（网页端）、web:<浏览器用户目录>（指定账号，如 web:Profile 2）"},
        "mode": {"type": "string", "enum": ["task", "chat"], "description": "task 为任务模式（默认，思考更久）；chat 为普通对话，适合小活"},
        "apply": {"type": "boolean", "description": "false 表示只保存提案，不写入项目"},
        "timeout_min": {"type": "number", "description": "时限（分钟），默认 40，不含等待用户处理的时间"},
    }, ("dir", "background", "goal", "scope", "acceptance")),
    _tool("wait", "等待任务结束，最多 timeout_sec 秒；还没结束就返回当前进度，再次调用即可。", {
        "task_id": _STR, "timeout_sec": {"type": "number", "description": "默认 45，最大 600"}}, ("task_id",)),
    _tool("followup", "在任务原来的 Gemini 对话里追问或要求返工。任务结束后才能用。", {
        "task_id": _STR, "text": {**_STR, "description": "具体要改什么、为什么、怎样算好"},
        "files": {**_LIST, "description": "附上当前内容的文件"}, "checks": {**_LIST, "description": "替换原来的验收命令"}}, ("task_id", "text")),
    _tool("status", "查看一个任务的进度，或最近 10 个任务。", {"task_id": _STR}),
    _tool("cancel", "取消任务并停止 Gemini 生成。已经写入的改动会保留，可用 revert 撤销。", {"task_id": _STR}, ("task_id",)),
    _tool("revert", "把任务改过的文件恢复到任务开始前的内容。", {"task_id": _STR}, ("task_id",)),
    _tool("accounts", "列出可以接任务的 Gemini 账号：套餐、当前模型、是否可用、正在跑几个任务，可用的在前，再按套餐从高到低。首次调用或 rescan=true 时会逐个打开浏览器用户识别，每次最多 45 秒，返回里有 remaining 就再用 rescan=true 调用一次，left_open 是没关掉的窗口。", {
        "rescan": {"type": "boolean", "description": "重新识别所有账号；新登录了账号或换了套餐后使用"},
        "enable": {**_LIST, "description": "恢复参与自动分配，如 web:Profile 3"},
        "disable": {**_LIST, "description": "不再参与自动分配"}}),
    _tool("check", "检查 Gemini 窗口、登录状态和任务模式是否可用，不发送消息。", {"surface": _STR}),
]


_PYTHON_TYPES = {"string": str, "array": (list, str), "boolean": bool, "number": (int, float)}


def check_arguments(name: str, a: dict) -> dict:
    """Hold callers to the declared schema. Empty optional values count as not given."""
    schema = next(t["inputSchema"] for t in TOOLS if t["name"] == name)
    a = {k: v for k, v in a.items() if v is not None}
    for key, value in a.items():
        kind = schema["properties"].get(key, {}).get("type")
        if kind is None:
            raise BadRequest(f"{name} 没有参数 {key}")
        if not isinstance(value, _PYTHON_TYPES[kind]) or (kind == "number" and isinstance(value, bool)):
            raise BadRequest(f"参数 {key} 的类型应为 {kind}")
        if isinstance(value, list) and not all(isinstance(v, str) for v in value):
            raise BadRequest(f"参数 {key} 的每一项都应为 string")
    # A missing part of the brief gets the more helpful message from check_brief.
    missing = [k for k in schema["required"] if k not in SECTIONS and not str(a.get(k, "")).strip()]
    if missing:
        raise BadRequest(f"缺少参数：{'、'.join(missing)}")
    return a


def call_tool(store: Store, name: str, a: dict) -> dict:
    a = check_arguments(name, a)
    if name == "dispatch":
        brief = {k: str(a.get(k) or "") for k in ("background", "goal", "scope", "acceptance", "constraints")}
        rest = {k: a[k] for k in ("files", "allow", "checks", "surface", "mode", "apply", "timeout_min") if a.get(k) is not None}
        return api.dispatch(store, dir=str(a.get("dir") or ""), brief=brief, **rest)
    if name == "wait":
        return api.wait(store, a["task_id"], min(600.0, float(a.get("timeout_sec", 45))))
    if name == "followup":
        return api.followup(store, a["task_id"], a["text"], files=a.get("files"), checks=a.get("checks"))
    if name == "status":
        return api.status(store, a.get("task_id") or None)
    if name == "cancel":
        return api.cancel(store, a["task_id"])
    if name == "revert":
        return api.revert(store, a["task_id"])
    if name == "accounts":
        return api.list_accounts(store, bool(a.get("rescan")), a.get("enable"), a.get("disable"))
    if name == "check":
        return api.check(store, str(a.get("surface") or "auto"))
    raise GdockError(f"没有这个工具：{name}")


class Server:
    def __init__(self, store: Store, out=None):
        self.store = store
        self.out = out or sys.stdout.buffer
        self._lock = threading.Lock()

    def reply(self, msg_id, result=None, error=None) -> None:
        body = {"jsonrpc": "2.0", "id": msg_id, **({"error": error} if error else {"result": result})}
        with self._lock:
            self.out.write(json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n")
            self.out.flush()

    def handle(self, msg) -> None:
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
            if not (isinstance(msg, dict) and ("result" in msg or "error" in msg)):
                self.reply(msg.get("id") if isinstance(msg, dict) else None, error={"code": -32600, "message": "Invalid Request"})
            return
        method, msg_id, params = msg["method"], msg.get("id"), msg.get("params", {})
        if msg_id is None:
            return
        if not isinstance(params, dict) or not isinstance(params.get("arguments", {}), dict):
            self.reply(msg_id, error={"code": -32602, "message": "params must be an object"})
        elif method == "initialize":
            asked = params.get("protocolVersion")
            self.reply(msg_id, {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                                "serverInfo": {"name": "geminidock", "version": __version__}, "instructions": INSTRUCTIONS})
        elif method == "ping":
            self.reply(msg_id, {})
        elif method == "tools/list":
            self.reply(msg_id, {"tools": TOOLS})
        elif method == "tools/call" and params.get("name") not in [t["name"] for t in TOOLS]:
            self.reply(msg_id, error={"code": -32602, "message": f"Unknown tool: {params.get('name')}"})
        elif method == "tools/call":
            # Own thread, so a long `wait` never blocks the other tools.
            threading.Thread(target=self._call, args=(msg_id, params), daemon=True).start()
        else:
            self.reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})

    def _call(self, msg_id, params: dict) -> None:
        try:
            result, failed = call_tool(self.store, params["name"], params.get("arguments", {})), False
        except GdockError as exc:
            result, failed = {"error": exc.code, "message": str(exc)}, True
        except Exception as exc:
            result, failed = {"error": "internal", "message": f"{type(exc).__name__}: {exc}"}, True
        self.reply(msg_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}], "isError": failed})


def serve() -> int:
    server = Server(Store())
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            server.reply(None, error={"code": -32700, "message": "Parse error"})
            continue
        for one in msg if isinstance(msg, list) else [msg]:
            server.handle(one)
    return 0
