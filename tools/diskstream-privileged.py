#!/usr/bin/env python3
"""Development entry point for the pkexec helper; no GUI imports here."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from diskstream.privileged_helper import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
