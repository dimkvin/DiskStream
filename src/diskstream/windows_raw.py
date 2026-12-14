"""Small Win32 helpers for safely opening a selected physical drive."""

from __future__ import annotations

import ctypes
import os
from typing import Final

from .core import DiskStreamError
from .windows_devices import physical_drive_number

GENERIC_READ: Final = 0x80000000
GENERIC_WRITE: Final = 0x40000000
FILE_SHARE_READ: Final = 0x00000001
FILE_SHARE_WRITE: Final = 0x00000002
OPEN_EXISTING: Final = 3
FILE_ATTRIBUTE_NORMAL: Final = 0x00000080
INVALID_HANDLE_VALUE: Final = ctypes.c_void_p(-1).value


def _open_windows_fd(path: str, *, write: bool, share: int) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    )
    create_file.restype = ctypes.c_void_p

    access = GENERIC_READ | (GENERIC_WRITE if write else 0)
    handle = create_file(
        path,
        access,
        share,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle in (None, INVALID_HANDLE_VALUE):
        error = ctypes.get_last_error()
        raise DiskStreamError(
            f"Не удалось открыть {path}. Ошибка Windows {error}: "
            f"{ctypes.FormatError(error).strip()} Проверь права администратора и доступность диска."
        )

    import msvcrt

    flags = os.O_BINARY | (os.O_RDWR if write else os.O_RDONLY)
    try:
        return msvcrt.open_osfhandle(int(handle), flags)
    except Exception:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        raise


def open_physical_drive_fd(path: str, *, write: bool = False) -> int:
    """Open a validated PhysicalDrive path and return a CRT fd owning the handle."""
    if os.name != "nt":
        raise DiskStreamError("Прямое открытие PhysicalDrive доступно только в Windows.")
    physical_drive_number(path)
    return _open_windows_fd(path, write=write, share=FILE_SHARE_READ | FILE_SHARE_WRITE)


def open_locked_executable_fd(path: str) -> int:
    """Hold the executable open without sharing write or delete access."""
    return _open_windows_fd(path, write=False, share=FILE_SHARE_READ)


def flush_physical_drive_fd(fd: int) -> None:
    """Flush writes made through a raw PhysicalDrive CRT descriptor."""
    if os.name != "nt":
        raise DiskStreamError("Сброс буферов PhysicalDrive доступен только в Windows.")

    import msvcrt

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    flush = kernel32.FlushFileBuffers
    flush.argtypes = (ctypes.c_void_p,)
    flush.restype = ctypes.c_int
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
    if not flush(handle):
        error = ctypes.get_last_error()
        raise DiskStreamError(
            f"Не удалось сбросить буферы физического диска. Ошибка Windows {error}: "
            f"{ctypes.FormatError(error).strip()}"
        )
