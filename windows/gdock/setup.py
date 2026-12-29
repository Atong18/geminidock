"""Register the MCP server with a host agent, or the command with PowerShell. Existing config files are backed up first."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .errors import GdockError
from .workspace import write_file

NAME = "geminidock"
LAUNCHER = Path(__file__).resolve().parent.parent / "geminidock.py"


def entry() -> dict:
    return {"command": sys.executable, "args": ["-X", "utf8", str(LAUNCHER), "mcp"]}


def _save(path: Path, text: str) -> None:
    """Back the file up, then replace it in one step. Links are followed, line endings kept."""
    path = Path(os.path.realpath(path))
    if path.exists():
        shutil.copy2(path, path.with_name(f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak"))
        if b"\r\n" in path.read_bytes():
            text = text.replace("\n", "\r\n")
    write_file(path, text.encode("utf-8"))


def _codex(old: str, e: dict) -> str:
    """The Codex config with our table replaced or added, everything else untouched."""
    key = r"""[A-Za-z0-9_-]+|"[^"\n]*"|'[^'\n]*'"""
    header = re.compile(rf"^[ \t]*\[\[?[ \t]*((?:{key})(?:[ \t]*\.[ \t]*(?:{key}))*)[ \t]*\]\]?[ \t]*(?:#.*)?$")
    kept, ours = [], False
    for line in old.split("\n"):
        m = header.match(line)
        if m:
            ours = [p.strip("\"'") for p in re.findall(key, m.group(1))] == ["mcp_servers", NAME]
        if not ours:
            kept.append(line)
    rest = "\n".join(kept).rstrip("\n")
    ours = {"command": e["command"], "args": e["args"], "tool_timeout_sec": 660}
    block = f"[mcp_servers.{NAME}]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in ours.items())
    try:
        import tomllib
    except ImportError:  # Python 3.10
        try:
            from pip._vendor import tomli as tomllib
        except ImportError:
            raise GdockError("这个 Python 读不了 TOML，没有改动。请手动加入 config.toml：\n" + block) from None

    def split(text: str) -> tuple[dict, dict]:
        """Everything but our table, and what the user added to our table."""
        data = tomllib.loads(text)
        server = data.get("mcp_servers", {}).pop(NAME, {})
        if not data.get("mcp_servers", True):
            del data["mcp_servers"]
        return data, {k: v for k, v in server.items() if k not in ours}

    try:
        before = split(old)
        block += "".join(f"{json.dumps(k)} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in before[1].items() if not isinstance(v, dict))
        new = (rest + "\n\n" if rest else "") + block
        same = split(new) == before
    except (tomllib.TOMLDecodeError, TypeError, AttributeError) as exc:
        raise GdockError(f"config.toml 没法安全修改，没有改动：{exc}") from exc
    if not same:
        raise GdockError("没法只改 geminidock 这一段而不影响别的设置，没有改动。请手动加入：\n" + block)
    return new


def _claude_code(e: dict) -> str:
    exe = shutil.which("claude")
    if not exe:
        raise GdockError("没找到 claude 命令")

    def run(*args: str) -> str:
        """'' on success, else what went wrong."""
        try:
            done = subprocess.run([exe, "mcp", *args], capture_output=True, stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
        except OSError as exc:
            return str(exc)
        return "" if done.returncode == 0 else done.stderr.strip() or done.stdout.strip() or f"exit code {done.returncode}"

    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"
    try:
        old = json.loads(config.read_text("utf-8-sig"))["mcpServers"][NAME]
    except (OSError, ValueError, KeyError, TypeError):
        old = None
    if old == {"type": "stdio", **e, "env": {}}:
        return "Claude Code 已经接入，没有改动"
    if old is not None:
        run("remove", "-s", "user", NAME)
    failed = run("add-json", "-s", "user", NAME, json.dumps({"type": "stdio", **e, "env": {}}))
    if failed:
        note = ""
        if old is not None:
            note = "，原来的设置也没能恢复，请手动加回：" + json.dumps(old, ensure_ascii=False) if run("add-json", "-s", "user", NAME, json.dumps(old)) else "，已恢复原来的设置"
        raise GdockError(f"claude mcp add-json 失败{note}：{failed}")
    return "已接入 Claude Code（用户级），新开会话后生效"


def shell_block(e: dict) -> str:
    quote = lambda s: "'" + s.replace("'", "''") + "'"  # noqa: E731
    run = " ".join(map(quote, [e["command"], *e["args"][:-1]]))  # all but "mcp"
    return f"# >>> {NAME} >>>\nfunction {NAME} {{ & {run} @args }}\nSet-Alias -Name /{NAME} -Value {NAME}\n# <<< {NAME} <<<\n"


def shell_profile(old: bytes, block: str, newer: bool) -> bytes:
    """The start file with our block replaced or added, in the encoding it has. `newer` is PowerShell 7, which reads
    UTF-8 where Windows PowerShell takes a file without a mark for the local code page."""
    code = next((c for mark, c in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")) if old.startswith(mark)), "" if old else "utf-8-sig")
    code = code or ("utf-8" if newer else "mbcs")
    text = old.decode(code)
    eol = "\r\n" if "\r\n" in text or not text else "\n"
    text = re.sub(rf"(?ms)^# >>> {NAME} >>>.*?^# <<< {NAME} <<<[ \t]*\r?\n?", "", text)
    text += eol if text and not text.endswith("\n") else ""
    return (text + block.replace("\n", eol)).encode(code)


def _powershell(e: dict) -> str:
    done = []
    for exe in ("powershell", "pwsh"):
        if not shutil.which(exe):
            continue
        out = subprocess.run([exe, "-NoProfile", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $PROFILE.CurrentUserAllHosts; Get-ExecutionPolicy"],
                             capture_output=True, stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace").stdout.strip().splitlines()
        if len(out) < 2:
            continue
        path = Path(os.path.realpath(out[0].strip("\ufeff")))
        old = path.read_bytes() if path.exists() else b""
        try:
            new = shell_profile(old, shell_block(e), exe == "pwsh")
        except UnicodeError as exc:
            raise GdockError(f"{path} 的编码认不出来，没有改动。请手动加入：\n{shell_block(e)}") from exc
        if new != old:
            path.parent.mkdir(parents=True, exist_ok=True)
            if old:
                shutil.copy2(path, path.with_name(f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak"))
            write_file(path, new)
        done.append(str(path) + ("（这个 PowerShell 不允许运行脚本，要先执行 Set-ExecutionPolicy -Scope CurrentUser RemoteSigned）" if out[1] in ("Restricted", "AllSigned") else ""))
    if not done:
        raise GdockError("没找到 PowerShell")
    return f"已写入 {'、'.join(done)}。新开的 PowerShell 里输入 geminidock 或 /geminidock 就会打开设置菜单"


def install(agent: str) -> str:
    home, e = Path.home(), entry()
    if agent == "powershell":
        return _powershell(e)
    if agent == "print":
        return json.dumps({"mcpServers": {NAME: e}}, ensure_ascii=False, indent=2)
    if agent == "claude-code":
        return _claude_code(e)
    if agent == "codex":
        path = Path(os.environ.get("CODEX_HOME") or home / ".codex") / "config.toml"
        _save(path, _codex(path.read_text("utf-8-sig") if path.exists() else "", e))
        return f"已写入 {path}，重启 Codex 后生效"
    path = {"antigravity": home / ".gemini" / "config" / "mcp_config.json", "cursor": home / ".cursor" / "mcp.json",
            "claude-desktop": Path(os.environ.get("APPDATA", home)) / "Claude" / "claude_desktop_config.json"}[agent]
    raw = path.read_text("utf-8-sig").strip() if path.exists() else ""
    try:
        data = json.loads(raw) if raw else {}
        servers = data.setdefault("mcpServers", {})
        old_env = (servers.get(NAME) or {}).get("env") if isinstance(servers.get(NAME), dict) else None
        servers[NAME] = {**e, "env": old_env} if old_env else e  # settings the person added stay
    except (ValueError, AttributeError, TypeError) as exc:
        raise GdockError(f"{path} 不是能识别的配置，没有改动：{exc}") from exc
    _save(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return f"已写入 {path}，重启宿主后生效"
