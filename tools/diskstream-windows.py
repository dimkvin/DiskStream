"""Source and wheel launcher for the elevated Windows raw-disk helper."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent if HERE.name == "_launchers" else HERE.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from diskstream.windows_helper import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
