#!/usr/bin/env python3
"""Source and wheel entry point for the pkexec helper; no GUI imports here."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent if HERE.name == "_launchers" else HERE.parent / "src"
sys.path.insert(0, str(SRC))

from diskstream.privileged_helper import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
