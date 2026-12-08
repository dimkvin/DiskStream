"""Запуск DiskStream как `python -m diskstream`."""

import sys

if "--diskstream-privileged-helper" in sys.argv[1:]:
    from .privileged_helper import main as helper_main

    raise SystemExit(helper_main())

from .app import main

if __name__ == "__main__":
    raise SystemExit(main())
