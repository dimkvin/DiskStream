"""Per-user SMB connection helpers for Windows (no command-line passwords)."""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

from .core import DiskStreamError

RESOURCETYPE_DISK = 0x00000001
CONNECT_TEMPORARY = 0x00000004
ERROR_SESSION_CREDENTIAL_CONFLICT = 1219
ERROR_ALREADY_ASSIGNED = 85
ERROR_NOT_CONNECTED = 2250

# WNet connections are per logon session. Keep a reference count only for
# connections created by this process; never disconnect a connection that
# already existed before DiskStream was started.
_OWNED_CONNECTIONS: dict[str, int] = {}
_CONNECTION_LOCK = threading.RLock()


class NETRESOURCEW(ctypes.Structure):
    _fields_ = [
        ("dwScope", wintypes.DWORD),
        ("dwType", wintypes.DWORD),
        ("dwDisplayType", wintypes.DWORD),
        ("dwUsage", wintypes.DWORD),
        ("lpLocalName", wintypes.LPWSTR),
        ("lpRemoteName", wintypes.LPWSTR),
        ("lpComment", wintypes.LPWSTR),
        ("lpProvider", wintypes.LPWSTR),
    ]


def normalize_smb_share(share: str) -> str:
    value = share.strip()
    if not value.startswith("//"):
        raise DiskStreamError("SMB-ресурс должен иметь вид //server/share.")
    parts = [part for part in value[2:].replace("\\", "/").split("/") if part]
    if len(parts) != 2 or any(part in {".", ".."} for part in parts):
        raise DiskStreamError("SMB-ресурс должен иметь вид //server/share без дополнительных путей.")
    if any(any(ord(char) < 32 or char.isspace() for char in part) for part in parts):
        raise DiskStreamError("Адрес SMB содержит пробелы или недопустимые управляющие символы.")
    return "\\\\" + parts[0] + "\\" + parts[1]


def connect_smb(share: str, username: str, password: str, domain: str = "") -> str:
    remote = normalize_smb_share(share)
    if not username.strip() or not password:
        raise DiskStreamError("Для подключения SMB укажи логин и пароль.")
    if any(char in password for char in ("\x00", "\r", "\n")):
        raise DiskStreamError("Пароль SMB содержит недопустимые управляющие символы.")

    user = username.strip()
    if domain.strip() and "\\" not in user and "@" not in user:
        user = domain.strip() + "\\" + user

    mpr = ctypes.WinDLL("mpr", use_last_error=True)
    add_connection = mpr.WNetAddConnection2W
    add_connection.argtypes = (
        ctypes.POINTER(NETRESOURCEW),
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    )
    add_connection.restype = wintypes.DWORD
    resource = NETRESOURCEW()
    resource.dwType = RESOURCETYPE_DISK
    resource.lpRemoteName = remote
    result = int(add_connection(ctypes.byref(resource), password, user, CONNECT_TEMPORARY))
    if result == ERROR_SESSION_CREDENTIAL_CONFLICT:
        raise DiskStreamError(
            "Windows уже подключила этот сервер с другими учётными данными. "
            "Отключи существующие сетевые подключения к серверу и повтори попытку."
        )
    if result == ERROR_ALREADY_ASSIGNED:
        # The connection predates this call (or is owned by another app).
        # It can be used if Windows accepted the resource, but DiskStream must
        # not tear it down when its own window closes.
        return remote
    if result != 0:
        raise DiskStreamError(f"Не удалось подключить SMB {remote}. Ошибка Windows {result}.")
    with _CONNECTION_LOCK:
        _OWNED_CONNECTIONS[remote.casefold()] = _OWNED_CONNECTIONS.get(remote.casefold(), 0) + 1
    return remote


def disconnect_smb(share: str) -> None:
    remote = normalize_smb_share(share)
    key = remote.casefold()
    with _CONNECTION_LOCK:
        owned_count = _OWNED_CONNECTIONS.get(key, 0)
        if owned_count <= 0:
            # This is a pre-existing connection; leave it untouched.
            return
        if owned_count > 1:
            _OWNED_CONNECTIONS[key] = owned_count - 1
            return

        mpr = ctypes.WinDLL("mpr", use_last_error=True)
        cancel_connection = mpr.WNetCancelConnection2W
        cancel_connection.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL)
        cancel_connection.restype = wintypes.DWORD
        # Do not force-close files opened by another application. If a handle
        # is still using the share, report the error and let the user retry.
        result = int(cancel_connection(remote, 0, False))
        if result not in (0, ERROR_NOT_CONNECTED):
            raise DiskStreamError(f"Не удалось отключить SMB {remote}. Ошибка Windows {result}.")
        _OWNED_CONNECTIONS.pop(key, None)
