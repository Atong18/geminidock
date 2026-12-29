"""The folders the person connected to the Gemini desktop app, as the app itself notes them. Only read, never changed.

Connecting a folder lets Gemini read and edit everything in it, so that is up to the person: in the app under
Settings, Tasks, Connected folders.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path


def _local(*parts: str) -> Path:
    return Path(os.environ.get("LOCALAPPDATA", ""), *parts)


def _account() -> dict:
    """What the app notes about the account that is signed in to it now. Empty if that cannot be told."""
    try:
        every = json.loads(_local("Gemini", "connected_folders.json").read_text("utf-8-sig"))["accounts"].values()
        now = re.search(rb"\x22(.)(user\d+)", _local("Google", "Gemini", "Config", "account_config").read_bytes(), re.S)
        alias = now.group(2)[:now.group(1)[0]].decode() if now else ""  # the length comes first; the next byte may look like a digit
        return next((a for a in every if alias and a.get("userAlias") == alias), {})
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {}


def available() -> bool:
    """Does the desktop app on this computer know connected folders at all?"""
    return _local("Gemini", "connected_folders.json").exists()


def covering(project: str | Path) -> Path | None:
    """The connected folder that is the project or holds it, the closest one if there are several."""
    want = Path(os.path.realpath(project))
    found = [Path(os.path.realpath(f)) for f in _account().get("mounted", [])]
    return max((f for f in found if f == want or f in want.parents), key=lambda f: len(f.parts), default=None)


def roomiest() -> Path | None:
    """The connected folder for working copies of projects that are in none: the outermost, which is least likely a project itself."""
    found = [Path(os.path.realpath(f)) for f in _account().get("mounted", [])]
    return min((f for f in found if f.is_dir()), key=lambda f: len(f.parts), default=None)


def attached(conv_id: str) -> list[Path]:
    """The folders the app gave to a conversation."""
    return [Path(os.path.realpath(f)) for f in _account().get("byChat", {}).get(f"c_{conv_id}", [])]


def inside(project: str | Path, folder: Path) -> str:
    """Where the project is, seen from the connected folder; '' if it is that folder."""
    rel = Path(os.path.realpath(project)).relative_to(folder).as_posix()
    return "" if rel == "." else rel
