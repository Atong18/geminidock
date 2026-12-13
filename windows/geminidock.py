"""Launcher: python geminidock.py <command>. Works from any directory without installation."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gdock.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
