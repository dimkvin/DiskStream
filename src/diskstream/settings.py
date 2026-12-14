"""Поддержка необязательного DiskStream.ini рядом с программой."""

import configparser
import os
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile


def settings_path() -> Path:
    compiled = globals().get("__compiled__")
    if compiled is not None:
        executable = getattr(compiled, "process_exe", None) or sys.argv[0]
        return Path(executable).resolve().with_name("DiskStream.ini")
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file():
        return checkout / "DiskStream.ini"
    return Path(sys.argv[0]).resolve().with_name("DiskStream.ini")


@dataclass(frozen=True)
class Settings:
    xz_folder: str = ""
    persistent: bool = False
    windows_tools_folder: str = ""
    linux_xz_path: str | None = None

    def __post_init__(self):
        if self.xz_folder in {".", ".."} or self.xz_folder.endswith((" ", ".")) or any(
            char in '<>:"/\\|?*' or ord(char) < 32 for char in self.xz_folder
        ):
            raise ValueError("Укажи имя одного подкаталога без пути или оставь поле пустым.")
        if self.windows_tools_folder and (
            not PureWindowsPath(self.windows_tools_folder).is_absolute()
            or any(ord(char) < 32 for char in self.windows_tools_folder)
        ):
            raise ValueError("Выбери папку программ по полному пути.")
        if self.linux_xz_path and (
            not PurePosixPath(self.linux_xz_path).is_absolute()
            or any(ord(char) < 32 for char in self.linux_xz_path)
        ):
            raise ValueError("Укажи полный путь к исполняемому файлу XZ.")

    @classmethod
    def load(cls, path: Path) -> "Settings":
        config = configparser.ConfigParser(interpolation=None)
        try:
            with path.open(encoding="utf-8") as stream:
                config.read_file(stream)
        except FileNotFoundError:
            return cls()
        except (configparser.Error, UnicodeError) as exc:
            raise ValueError(f"Не удалось прочитать {path}: {exc}") from exc
        if not config.has_section("DiskStream"):
            return cls()
        return cls(
            config.get("DiskStream", "xz_folder", fallback=""),
            persistent=True,
            windows_tools_folder=config.get("DiskStream", "windows_tools_folder", fallback=""),
            linux_xz_path=config.get("DiskStream", "linux_xz_path", fallback=None),
        )

    def save(self, path: Path, previous: "Settings") -> None:
        if not self.persistent:
            if previous.persistent:
                path.unlink(missing_ok=True)
            return

        if path.exists() and not previous.persistent:
            raise ValueError(f"Файл {path} уже существует. DiskStream не будет его перезаписывать.")
        config = configparser.ConfigParser(interpolation=None)
        config["DiskStream"] = {"xz_folder": self.xz_folder}
        if self.windows_tools_folder:
            config["DiskStream"]["windows_tools_folder"] = self.windows_tools_folder
        if self.linux_xz_path is not None:
            config["DiskStream"]["linux_xz_path"] = self.linux_xz_path
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix=".DiskStream-", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                config.write(stream)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def xz_path(self, directory: Path) -> Path | None:
        if os.name != "nt" and self.linux_xz_path is not None:
            if not self.linux_xz_path:
                return None
            path = Path(self.linux_xz_path)
        elif os.name == "nt" and self.windows_tools_folder:
            path = Path(self.windows_tools_folder) / "xz.exe"
        elif self.xz_folder:
            name = "xz.exe" if os.name == "nt" else "xz"
            path = directory / self.xz_folder / name
        else:
            return None
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"Исполняемый XZ не найден: {path}")
        return path.resolve()
