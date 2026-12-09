"""Запуск DiskStream как `python -m diskstream`."""

import sys

if "--diskstream-privileged-helper" in sys.argv[1:]:
    from .privileged_helper import main as helper_main

    raise SystemExit(helper_main())

if "--diskstream-windows-helper" in sys.argv[1:]:
    from .windows_helper import main as helper_main

    index = sys.argv.index("--diskstream-windows-helper")
    raise SystemExit(helper_main(sys.argv[index + 1 :]))

from .app import main

if __name__ == "__main__":
    raise SystemExit(main())
