"""Client for uia-bridge.exe (one JSON request per line on stdin, one JSON reply per line on stdout)."""

from __future__ import annotations

import itertools
import json
import os
import queue
import subprocess
import threading
from pathlib import Path

from .errors import WindowUnavailable

BRIDGE_EXE = Path(os.environ.get("GEMINIDOCK_BRIDGE") or Path(__file__).resolve().parent.parent / "bin" / "uia-bridge.exe")
CREATE_NO_WINDOW = 0x08000000


class BridgeError(WindowUnavailable):
    code = "bridge_error"
    index: int | None = None  # the element it was about, by its number in the last snapshot


class BridgeDead(BridgeError):
    """The process is gone or stopped answering; only a new one can help."""


class Bridge:
    def __init__(self, exe: Path = BRIDGE_EXE, *args: str):
        if not exe.exists():
            raise BridgeError(f"{exe} is missing; run windows\\build.ps1 first")
        self._proc = subprocess.Popen([str(exe), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                                      creationflags=CREATE_NO_WINDOW)
        self._ids = itertools.count(1)
        self._replies: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        try:
            for line in self._proc.stdout:
                self._replies.put(line)
        finally:
            self._replies.put(None)

    def call(self, cmd: str, timeout: float = 30.0, **args) -> dict:
        rid = next(self._ids)
        # One deadline for the whole exchange. Writing can block as well, when the bridge stops reading.
        watchdog = threading.Timer(timeout, self._proc.kill)
        watchdog.daemon = True
        watchdog.start()
        try:
            self._proc.stdin.write(json.dumps({"id": rid, "cmd": cmd, **args}) + "\n")
            self._proc.stdin.flush()
            while True:
                line = self._replies.get()
                if line is None:
                    raise BridgeDead(f"uia-bridge exited during '{cmd}' (limit {timeout:.0f}s)")
                reply = json.loads(line)
                if reply.get("id") == rid:
                    break
        except (OSError, ValueError) as exc:
            self._proc.kill()
            raise BridgeDead(f"uia-bridge exited during '{cmd}': {exc}") from exc
        finally:
            watchdog.cancel()
        if not reply.get("ok"):
            failed = BridgeError(f"{cmd}: {reply.get('error', 'failed')}")
            failed.index = args.get("i")
            raise failed
        return reply

    def close(self) -> None:
        """Closing stdin makes the bridge put any parked window back before it exits."""
        try:
            self._proc.stdin.close()
            self._proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self._proc.kill()
