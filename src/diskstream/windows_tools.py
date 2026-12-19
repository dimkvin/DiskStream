"""Version checks for optional Windows tools."""

import hashlib
import mmap
import re
import subprocess
from pathlib import Path

from .i18n import tr
from .core import DiskStreamError


def _dd_version(binary: mmap.mmap, path: Path) -> str:
    # Read the RawWrite banner and usage from the same bytes we fingerprint.
    # The DD executable itself only runs after the elevated confirmation.
    version = re.search(rb"rawwrite dd for windows version [0-9][a-z0-9. ]*", binary, re.IGNORECASE)
    options = (b"[if=", b"[of=", b"[bs=", b"[count=", b"[skip=", b"[seek=")
    if binary[:2] != b"MZ" or not version or not all(binary.find(option) >= 0 for option in options):
        raise DiskStreamError(tr("Нужен совместимый RawWrite dd для Windows (Chrysocome/RebootTools):\n{0}", path))
    return version.group().decode("ascii").strip()


def dd_version(path: Path) -> str:
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as binary:
        return _dd_version(binary, path)


def xz_version(path: Path) -> str:
    try:
        result = subprocess.run(
            [str(path), "--version"], executable=str(path), cwd=path.parent,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DiskStreamError(tr("Не удалось проверить {0}: {1}", path, exc)) from exc
    output = result.stdout.decode("utf-8", errors="replace")
    version = re.search(r"(?im)^xz \(xz utils\)[^\r\n]+", output)
    if result.returncode or not version:
        raise DiskStreamError(tr("Не удалось определить версию XZ Utils:\n{0}", path))
    return version.group().strip()


def external_dd(folder: str) -> tuple[Path, str, str]:
    path = (Path(folder) / "dd.exe").resolve(strict=True)
    if path.name.lower() != "dd.exe" or not path.is_file():
        raise DiskStreamError(tr("В выбранной папке нужен файл dd.exe:\n{0}", path))
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as binary:
        version = _dd_version(binary, path)
        digest = hashlib.sha256(binary).hexdigest()
    return path, digest, version
