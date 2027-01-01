"""Stdio MCP server (JSON-RPC 2.0, one message per line). Standard library only."""

from __future__ import annotations

import json
import sys
import threading

from . import __version__, api
from .accounts import ROTATE, WHERE, rank
from .errors import BadRequest, GdockError
from .protocol import SECTIONS
from .store import ACTIVE, NEEDS_HUMAN, Store

def _word(path) -> str:
    text = str(path).replace("\\", "/")  # the same in PowerShell and in bash
    return f'"{text}"' if " " in text else text


WAIT_COMMAND = f"{_word(sys.executable)} -X utf8 {_word(api.LAUNCHER)} wait"

INSTRUCTIONS = """把一件独立的工作派给用户的 Gemini（桌面端或网页端的任务模式）在后台完成。
Gemini 看不到你和用户的对话，所以 background / goal / scope / acceptance 要写到不看上下文也能开工；用 files 写明它必须看的文件。
派到桌面端时，Gemini 直接在用户关联过的文件夹里读写，消息里只有一句话；项目不在里面也照常派，会自动用工作副本，做完带回项目，不要叫用户去添加文件夹。派到网页端时文件内容会随消息发过去。
流程：dispatch 立即返回 task_id，等它结束，看 result 决定收下，还是用 followup 让同一个 Gemini 对话返工。
派活是为了让你自己这条对话保持干净，它的上下文很快会满，所以：
- 派之前只看够写任务书的内容。查资料、读大文件、写成稿、改代码都写进任务书交给 Gemini，不要自己先做一遍。
- 等的时候不做同一件活，也不要反复查进度。能在后台运行命令、结束时会叫醒你的宿主（如 Antigravity、Claude Code），就在后台运行 `@WAIT@ <task_id> [<task_id> …]`，然后结束这一轮；不能的才用 wait 工具，几个任务用逗号写在一次里。
- 结束后看 result 里的摘要和验收命令的结果，只抽查有疑点的地方，不要把成品或整份报告读回来。验收尽量写成 checks，由本机程序去跑。要改就用 followup 说清楚，不要自己重写。
- 自己运行输出很长的命令时，写进文件，只看结尾。
账号默认自动分配：先照用户自己的设置（默认账号、网页还是桌面应用、怎么轮换），再按套餐高低挑空闲的，会避开用户正在用的窗口。用户没有点名账号时不要填 surface；结果里有 skipped_accounts 就告诉用户哪些账号用不了。
账号的问题自己处理，不要停下来让用户挑：提示要重新扫描就调用 accounts(rescan=true) 再派；用户点名的账号用不了，而 accounts 里还有可用的，就不填 surface 直接派，事后说明换成了哪个、为什么。只有用户说过只能用那个账号，或者一个可用的都没有时才问。
用户说以后默认用哪个账号、只用网页端、轮流用之类的，用 settings 改；只是这一次点名账号就填 surface，不要改设置。
Gemini 自己用不了用户的技能和 MCP。这件活要用时，在 dispatch 里写 skills（技能名）和 tools（用户放行过的本机工具，见 settings 返回的 tools），它就能在任务里直接用，不用你代跑。没放行的工具，告诉用户可以运行 geminidock tool 放行，不要替他放行。
一件活派成一个任务还是拆成几个，由你按情况决定，不用问用户。每个任务是一条单独的对话，判断时看这几点：
- 几份互不相关、各自又不小，或者放在一起上下文会乱，就拆开，每份的任务书只写它要用的。小活、要改同一个文件的、后一步要用前一步结果的，就放在一个任务里，或者做完再用 followup 接着做。
- Gemini 在一个任务里会按需要自己开子 agent，但它们只能查资料、起草，写文件的还是那一条对话。所以查得多、写得少的，一个任务就够；要写的东西多，拆成几个任务更合适。开不开、开几个子 agent 由它定，任务书里不用规定。
拆开时：桌面端默认同时跑 3 个，多的自动排队。同一个项目里的几份要同时跑，每份都要填 allow 且互不重叠（都只审查不改文件的填 apply=false），checks 只查自己那份，否则会一个一个来。几份共用的东西（风格、接口、事实表）先写成文件，用 files 给每一份。先全部 dispatch，再一起等。几份需要通读统一时，再派一个任务去做，不要自己全读一遍。
error=no_answer 表示 Gemini 一直不回应或只说出错，把 result 里的说明告诉用户，不要马上重派，也不要点名别的账号再试。
任务没有时限。state=running 就是正常，做多久都不要催、不要取消重派、不要去动 Gemini 窗口；断网、服务出错、消息没发出去、中途停下，程序会自己处理。
state=needs_human 时先看 action_required。你有能在后台操作窗口的工具（如 cua-driver）就先自己解决：只用后台方式，不抢前台和鼠标，看清 Gemini 窗口停在哪里，关掉提示、点重试或打开那条对话。登录、密码、验证码、付费，以及任何授权或同意，都不要替用户点，把 action_required 原样告诉用户。处理后任务会自动继续，继续 wait 即可。不要为同一件事重复 dispatch。""".replace("@WAIT@", WAIT_COMMAND)

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
_STR = {"type": "string"}
_LIST = {"type": "array", "items": _STR}


def _tool(name: str, description: str, props: dict, required=()) -> dict:
    return {"name": name, "description": description, "inputSchema": {"type": "object", "properties": props, "required": list(required)}}


TOOLS = [
    _tool("dispatch", "派一件新任务给 Gemini，立即返回 task_id。改动由本机程序写入项目并运行验收命令，不合格会自动退回 Gemini 修改。", {
        "dir": {**_STR, "description": "项目文件夹绝对路径"},
        "title": {**_STR, "description": "任务名，十来个字说清是哪件活，如「修复登录超时」。会写在消息最前面，也是 Gemini 里那条对话的名字；不填就取目标的开头"},
        "background": {**_STR, "description": "背景：项目是什么、现状、为什么做。写给完全没有上下文的人"},
        "goal": {**_STR, "description": "目标：要实现或修复什么，期望的最终行为"},
        "scope": {**_STR, "description": "范围：允许改什么，禁止动什么"},
        "acceptance": {**_STR, "description": "验收标准：怎样算完成"},
        "constraints": {**_STR, "description": "其他约束：代码风格、兼容性等"},
        "files": {**_LIST, "description": "随任务附上的文件，相对路径或通配，如 src/parser.py、tests/**/*.py"},
        "allow": {**_LIST, "description": "只允许写入这些路径或通配；不填则项目内都可以，但同一个项目的别的任务要等它做完。互不重叠的任务可以同时跑"},
        "checks": {**_LIST, "description": "写入改动后在项目目录运行的验收命令，如 python -m pytest -q tests/test_parser.py"},
        "surface": {**_STR, "description": "auto（默认，自动选套餐最高的空闲账号）、app（桌面端）、web（网页端）、web:<浏览器用户目录>（指定账号，如 web:Profile 2）"},
        "mode": {"type": "string", "enum": ["task", "chat"], "description": "task 为任务模式（默认，思考更久）；chat 为普通对话，适合小活"},
        "model": {**_STR, "description": "指定模型，如 Carbon、Neon、Helium、Hydrogen；可用逗号写备选顺序，如 Carbon,Neon。不填则用用户设置的（默认 Carbon,Neon）"},
        "apply": {"type": "boolean", "description": "false 表示只保存提案，不写入项目"},
        "skills": {**_LIST, "description": "给 Gemini 用的技能名，如 humanizer。会把技能的说明复制进任务文件夹，Gemini 照着做。只有桌面端任务模式能用"},
        "tools": {**_LIST, "description": "Gemini 可以调用的本机工具，只能填用户放行过的（见 settings 的 tools）。工具有同名技能时，skills 里也写上"},
        "timeout_min": {"type": "number", "description": "时限（分钟），默认不限，不要填，除非用户要求。填了也不会打断正在做的 Gemini，只在它已经停下时才结束"},
    }, ("dir", "background", "goal", "scope", "acceptance")),
    _tool("wait", "等待任务结束，最多 timeout_sec 秒；还没结束就返回当前进度，再次调用即可。result 是摘要，全文在 result_path，有疑点才去看。", {
        "task_id": {**_STR, "description": "可用逗号写几个，全部结束或有一个要用户处理时返回"}, "timeout_sec": {"type": "number", "description": "默认 45，最大 600"}}, ("task_id",)),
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
    _tool("settings", "查看或修改用户的设置，不填参数就只查看。对之后所有没有点名账号的任务生效，所以只在用户要求时修改。返回里 next 是下一个任务会用的账号，note 是默认账号用不了的原因。", {
        "default": {**_STR, "description": "默认账号：邮箱或名字的一部分（如 anna）、app、web:Profile 2；auto 为不固定"},
        "where": {"type": "string", "enum": list(WHERE), "description": "；".join(f"{k} {v}" for k, v in WHERE.items())},
        "rotate": {"type": "string", "enum": list(ROTATE), "description": "；".join(f"{k} {v}" for k, v in ROTATE.items())},
        "parallel": {"type": "integer", "minimum": 1, "maximum": 15, "description": "桌面端一个账号同时跑几个任务，默认 3，Google 的上限是 15"},
        "together": {"type": "boolean", "description": "几个账号能不能同时跑任务，默认 false：一次只用一个账号"},
        "model": {**_STR, "description": "默认模型，可用逗号写备选顺序，如 Carbon,Neon；auto 恢复原样"},
        "free": {"type": "boolean", "description": "是否使用免费账号"}}),
    _tool("check", "检查 Gemini 窗口、登录状态和任务模式是否可用，不发送消息。", {"surface": _STR}),
]


_PYTHON_TYPES = {"string": str, "array": (list, str), "boolean": bool, "number": (int, float), "integer": int}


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


def _lean(out: dict, result: bool = True) -> dict:
    """A task as the caller needs it. It asks many times, and every answer stays in its context."""
    if "state" not in out:
        return out
    active = out["state"] in ACTIVE
    keep = ["task_id", "title", "state", "error", "action_required", "duplicate", "note", "warnings", "skipped_accounts", "recent_events"]
    keep += [] if out["state"] == NEEDS_HUMAN else ["message"]
    keep += ["elapsed_sec"] if active else ["surface", "result_path"] + (["result"] if result else [])
    return {k: v for k, v in out.items() if k in keep and v not in ("", None)}


def _wait(store: Store, task_ids: str, timeout_sec: float) -> dict:
    ids = list(dict.fromkeys(i.strip() for i in task_ids.split(",") if i.strip()))
    if not ids:
        raise BadRequest("缺少参数：task_id")
    outs = api.wait_all(store, ids, timeout_sec)
    for out in outs:
        out.pop("recent_events", None)
    over = all(o["state"] not in ACTIVE for o in outs)
    # While some still run this is asked again, so the others tell their result only at the end.
    return _lean(outs[0]) if len(outs) == 1 else {"tasks": [_lean(o, result=over) for o in outs]}


def _lean_accounts(out: dict) -> dict:
    """The accounts one can choose in full; the others only by why they cannot be used."""
    rows, others = [], {}
    for a in out["accounts"]:
        if a["state"].startswith("可用") or a.get("default") or rank(a["plan"]) > 0:
            rows.append({k: v for k, v in a.items() if v})
        else:
            others.setdefault(a["state"].replace(f"{a['surface']} ", ""), []).append(a["surface"])
    return {**out, "accounts": rows, **({"others": others} if others else {})}


def call_tool(store: Store, name: str, a: dict) -> dict:
    a = check_arguments(name, a)
    if name == "dispatch":
        brief = {k: str(a.get(k) or "") for k in ("background", "goal", "scope", "acceptance", "constraints")}
        rest = {k: a[k] for k in ("title", "files", "allow", "checks", "surface", "mode", "model", "apply", "timeout_min", "tools", "skills") if a.get(k) is not None}
        return _lean(api.dispatch(store, dir=str(a.get("dir") or ""), brief=brief, **rest))
    if name == "wait":
        return _wait(store, a["task_id"], min(600.0, float(a.get("timeout_sec", 45))))
    if name == "followup":
        return _lean(api.followup(store, a["task_id"], a["text"], files=a.get("files"), checks=a.get("checks")))
    if name == "status":
        out = api.status(store, a.get("task_id") or None)
        return _lean(out) if "state" in out else {"tasks": [_lean(t) for t in out["tasks"]]}
    if name == "cancel":
        return _lean(api.cancel(store, a["task_id"]))
    if name == "revert":
        return api.revert(store, a["task_id"])
    if name == "accounts":
        return _lean_accounts(api.list_accounts(store, bool(a.get("rescan")), a.get("enable"), a.get("disable")))
    if name == "settings":
        return api.settings(store, **a)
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
        if not isinstance(params, dict) or (params.get("arguments") is not None and not isinstance(params.get("arguments"), dict)):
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
            result, failed = call_tool(self.store, params["name"], params.get("arguments") or {}), False
        except GdockError as exc:
            result, failed = {"error": exc.code, "message": str(exc)}, True
        except Exception as exc:
            result, failed = {"error": "internal", "message": f"{type(exc).__name__}: {exc}"}, True
        self.reply(msg_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}], "isError": failed})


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
