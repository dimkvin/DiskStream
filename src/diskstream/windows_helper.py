"""Elevated Windows raw-disk helper, launched on demand through UAC.

The GUI and file/SSH pipelines stay in the normal user process. This helper
accepts only validated read/write ranges over an authenticated local named pipe.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from contextlib import contextmanager
from multiprocessing.connection import Client
from pathlib import Path

from .core import (
    Disk,
    DiskStreamError,
    check_write_target,
    enumerate_disks,
    resolve_command,
    validate_disk_snapshot,
    verify_device_identity,
)
from .gpt import GPTNotFound, read_gpt_fd, relocate_gpt_fd, transform_read_stream
from .windows_devices import build_windows_dd_command, choose_dd_block_size, physical_drive_number, windows_dd_executable
from .windows_raw import open_locked_executable_fd, open_physical_drive_fd

_FSCTL_LOCK_VOLUME = 0x00090018
_FSCTL_UNLOCK_VOLUME = 0x0009001C
_FSCTL_DISMOUNT_VOLUME = 0x00090020
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_CHUNK_SIZE = 1024 * 1024
_ACTIVE_PROCESS: subprocess.Popen | None = None


def _volume_paths_for_disk(disk: Disk) -> dict[str, str]:
    """Return unique Win32 volume-open paths for partitions on a disk."""
    volume_paths: dict[str, str] = {}
    for partition in disk.partitions:
        if not partition.filesystem.strip():
            continue
        # CreateFileW opens a Volume GUID path without its trailing backslash.
        # Other volume-management APIs use the trailing form, but CreateFile is
        # explicitly different (Microsoft: Naming a Volume).
        candidate = partition.volume_path.strip().rstrip("\\") if partition.volume_path else ""
        if candidate.casefold().startswith(r"\\?\volume{"):
            volume_paths[candidate.casefold()] = candidate
            continue
        drive_roots = []
        for mount in partition.mountpoints:
            value = mount.strip()
            if len(value) >= 2 and value[1] == ":" and value[0].isalpha() and value[2:].strip("\\/") == "":
                drive_roots.append(value[:2])
        for drive_root in drive_roots:
            volume = "\\\\.\\" + drive_root
            volume_paths[volume.casefold()] = volume
        if not candidate and not drive_roots:
            if partition.mountpoints:
                raise DiskStreamError(
                    f"Не удалось определить системный путь смонтированного тома {partition.name}. "
                    "Обнови список дисков и повтори попытку."
                )
            # A formatted but currently unmounted volume has no open filesystem
            # handles to lock. The raw PhysicalDrive write can safely include it.
            continue
    return volume_paths


@contextmanager
def _locked_disk_volumes(disk: Disk):
    """Lock and dismount every filesystem volume on a write target.

    Windows refuses FSCTL_LOCK_VOLUME when a volume still has open handles.
    We intentionally fail in that situation instead of forcibly dismounting a
    live filesystem. The lock handles are held until DD and GPT relocation end.
    """
    if os.name != "nt":
        yield
        return

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    )
    create_file.restype = ctypes.c_void_p
    device_io_control = kernel32.DeviceIoControl
    device_io_control.argtypes = (
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
    )
    device_io_control.restype = ctypes.c_int
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.c_void_p,)
    close_handle.restype = ctypes.c_int

    volume_paths = _volume_paths_for_disk(disk)

    locked: list[ctypes.c_void_p] = []
    try:
        for volume_path in volume_paths.values():
            handle = create_file(
                volume_path,
                _GENERIC_READ | _GENERIC_WRITE,
                _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                None,
                _OPEN_EXISTING,
                _FILE_ATTRIBUTE_NORMAL,
                None,
            )
            if handle in (None, _INVALID_HANDLE_VALUE):
                error = ctypes.get_last_error()
                raise DiskStreamError(
                    f"Не удалось открыть том {volume_path} для безопасной блокировки. "
                    f"Ошибка Windows {error}: {ctypes.FormatError(error).strip()}"
                )
            returned = ctypes.c_uint32()
            if not device_io_control(
                handle, _FSCTL_LOCK_VOLUME, None, 0, None, 0, ctypes.byref(returned), None
            ):
                error = ctypes.get_last_error()
                close_handle(handle)
                raise DiskStreamError(
                    f"Не удалось заблокировать том {volume_path}. Возможно, его используют "
                    "Проводник, открытая программа или служба. Закрой файлы и окна Проводника "
                    f"на этом диске и повтори попытку. Код Windows: {error}."
                )
            locked.append(handle)
            if not device_io_control(
                handle, _FSCTL_DISMOUNT_VOLUME, None, 0, None, 0, ctypes.byref(returned), None
            ):
                error = ctypes.get_last_error()
                raise DiskStreamError(
                    f"Не удалось размонтировать заблокированный том {volume_path}. "
                    f"Код Windows: {error}. Запись остановлена."
                )
        yield
    finally:
        for handle in reversed(locked):
            returned = ctypes.c_uint32()
            try:
                device_io_control(
                    handle, _FSCTL_UNLOCK_VOLUME, None, 0, None, 0, ctypes.byref(returned), None
                )
            finally:
                close_handle(handle)



def _send_json(connection, **payload) -> None:
    connection.send_bytes(b"J" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _send_error(connection, message: str) -> None:
    _send_json(connection, event="error", message=message)


def _receive_frame(connection) -> tuple[str, bytes | dict]:
    frame = connection.recv_bytes()
    if not frame:
        raise DiskStreamError("Канал UAC-помощника получил пустой кадр.")
    if frame[:1] == b"D":
        return "data", frame[1:]
    if frame[:1] == b"E":
        return "eof", b""
    if frame[:1] == b"J":
        try:
            value = json.loads(frame[1:].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DiskStreamError("Получено некорректное управляющее сообщение.") from exc
        if not isinstance(value, dict):
            raise DiskStreamError("Управляющее сообщение должно быть JSON-объектом.")
        return "json", value
    raise DiskStreamError("Получен неизвестный тип кадра от DiskStream.")


def _int_field(request: dict, name: str) -> int:
    value = request.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise DiskStreamError(f"Некорректное поле запроса: {name}.")
    return value


def _validate_request(request: dict, *, action: str) -> tuple[Disk, int, int]:
    path = request.get("disk_path")
    if not isinstance(path, str):
        raise DiskStreamError("Не указан физический диск Windows.")
    physical_drive_number(path)

    sector_size = _int_field(request, "sector_size")
    disk_size_bytes = _int_field(request, "disk_size_bytes")
    start_lba = _int_field(request, "start_lba")
    byte_count = _int_field(request, "byte_count")
    if sector_size <= 0 or disk_size_bytes <= 0 or start_lba < 0 or byte_count <= 0:
        raise DiskStreamError("Некорректная геометрия или диапазон физического диска.")
    if byte_count % sector_size:
        raise DiskStreamError(f"Размер диапазона не кратен логическому сектору ({sector_size} байт).")

    selected = Disk(
        path=path,
        name=Path(path).name,
        size_bytes=disk_size_bytes,
        logical_sector_size=sector_size,
        physical_sector_size=sector_size,
        major_minor=str(request.get("disk_major_minor") or ""),
        serial=str(request.get("disk_serial") or ""),
        wwn=str(request.get("disk_wwn") or ""),
    )
    current = next((disk for disk in enumerate_disks(include_loop=True) if disk.path.casefold() == path.casefold()), None)
    if current is None:
        raise DiskStreamError(f"Физический диск {path} больше не обнаружен.")
    verify_device_identity(selected, current)
    validate_disk_snapshot(current)

    offset = start_lba * sector_size
    if offset + byte_count > current.size_bytes:
        raise DiskStreamError("Выбранный диапазон выходит за пределы текущего диска.")
    if action == "write":
        check_write_target(current, start_lba, byte_count)
    return current, offset, byte_count


def _validate_gpt_info_request(request: dict) -> Disk:
    path = request.get("disk_path")
    if not isinstance(path, str):
        raise DiskStreamError("Не указан физический диск Windows.")
    physical_drive_number(path)
    sector_size = _int_field(request, "sector_size")
    disk_size_bytes = _int_field(request, "disk_size_bytes")
    if sector_size <= 0 or disk_size_bytes <= 0:
        raise DiskStreamError("Некорректная геометрия диска для чтения GPT.")
    selected = Disk(
        path=path,
        name=Path(path).name,
        size_bytes=disk_size_bytes,
        logical_sector_size=sector_size,
        physical_sector_size=sector_size,
        major_minor=str(request.get("disk_major_minor") or ""),
        serial=str(request.get("disk_serial") or ""),
        wwn=str(request.get("disk_wwn") or ""),
    )
    current = next((disk for disk in enumerate_disks(include_loop=True) if disk.path.casefold() == path.casefold()), None)
    if current is None:
        raise DiskStreamError(f"Физический диск {path} больше не обнаружен.")
    verify_device_identity(selected, current)
    validate_disk_snapshot(current)
    return current


def _run_gpt_info(connection, request: dict) -> None:
    current = _validate_gpt_info_request(request)
    fd = open_physical_drive_fd(current.path, write=False)
    try:
        layout = read_gpt_fd(fd, current.logical_sector_size, current.sectors)
    except GPTNotFound as exc:
        _send_json(connection, event="gpt_info", valid=False, message=str(exc))
        return
    finally:
        os.close(fd)
    _send_json(
        connection,
        event="gpt_info",
        valid=True,
        table_sectors=layout.table_sectors,
        last_used_exclusive=layout.last_used_exclusive,
        minimum_image_sectors=layout.minimum_image_sectors,
    )


def _read_stderr(pipe, result: list[str]) -> None:
    data = pipe.read()
    result.append(data.decode("utf-8", errors="replace").strip())


class _ConnectionSink:
    def __init__(self, connection):
        self.connection = connection

    def write(self, data: bytes) -> int:
        view = memoryview(data)
        total = len(view)
        while view:
            self.connection.send_bytes(b"D" + bytes(view[:_CHUNK_SIZE]))
            view = view[min(_CHUNK_SIZE, len(view)):]
        return total


def _confirm_external_dd(path: Path, digest: str, disk: Disk, reading: bool) -> bool:
    message_box = ctypes.WinDLL("user32").MessageBoxW
    message_box.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
    message_box.restype = ctypes.c_int
    action = "Чтение с диска" if reading else "Запись на диск"
    text = (
        f"{action}: {disk.path}\n\n"
        f"Запустить этот внешний DD с правами администратора?\n{path}\n\n"
        f"SHA-256: {digest}\n\n"
        "Подтверждай только если доверяешь программе и файлам в её папке."
    )
    # Yes/No, warning icon, default No, foreground, topmost.
    return message_box(None, text, "DiskStream — внешний DD", 0x00050134) == 6


@contextmanager
def _dd_for_operation(connection, request: dict, disk: Disk, *, reading: bool):
    if "external_dd" not in request:
        yield windows_dd_executable()
        return
    identity = request["external_dd"]
    if not isinstance(identity, dict):
        raise DiskStreamError("Не указан проверенный внешний DD.")
    raw_path, digest = identity.get("path"), identity.get("sha256")
    if (
        not isinstance(raw_path, str) or any(ord(char) < 32 for char in raw_path)
        or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
    ):
        raise DiskStreamError("Некорректный путь или SHA-256 внешнего DD.")
    path = Path(raw_path)
    if not path.is_absolute() or path.name.lower() != "dd.exe":
        raise DiskStreamError("Нужен полный путь к файлу dd.exe.")
    path = path.resolve(strict=True)
    if path.name.lower() != "dd.exe" or not path.is_file():
        raise DiskStreamError("Внешний DD не найден.")
    with os.fdopen(open_locked_executable_fd(str(path)), "rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise DiskStreamError("Внешний DD изменился после проверки. Проверь выбранную папку заново.")
        if not _confirm_external_dd(path, digest, disk, reading):
            raise DiskStreamError("Запуск внешнего DD отменён.")
        # A late approval must not start DD after the client timed out or cancelled.
        token = secrets.token_hex(16)
        _send_json(connection, event="external_dd_approved", token=token)
        if not connection.poll(5.0) or _receive_frame(connection) != (
            "json", {"action": "start_external_dd", "token": token},
        ):
            raise DiskStreamError("Операция с внешним DD больше не ожидается.")
        yield str(path)


def _start_dd(command: list[str], *, reading: bool) -> subprocess.Popen:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        command,
        executable=command[0],
        stdin=subprocess.PIPE if not reading else subprocess.DEVNULL,
        stdout=subprocess.PIPE if reading else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        bufsize=0,
        creationflags=creationflags,
    )


def _stop_dd(process: subprocess.Popen) -> None:
    if process.poll() is None:
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _run_read(connection, request: dict) -> None:
    global _ACTIVE_PROCESS
    current, offset, byte_count = _validate_request(request, action="read")
    clone_gpt = bool(request.get("clone_gpt"))
    gpt_layout = None
    if clone_gpt:
        if _int_field(request, "start_lba") != 0:
            raise DiskStreamError("GPT можно переносить только при чтении, начинающемся с LBA 0.")
        fd = open_physical_drive_fd(current.path, write=False)
        try:
            gpt_layout = read_gpt_fd(fd, current.logical_sector_size, current.sectors)
        finally:
            os.close(fd)
        image_sectors = byte_count // current.logical_sector_size
        if image_sectors < gpt_layout.minimum_image_sectors:
            raise DiskStreamError(
                f"Для резервной GPT требуется не менее {gpt_layout.minimum_image_sectors} секторов; "
                f"передано {image_sectors}. Обнови диапазон чтения."
            )

    with _dd_for_operation(connection, request, current, reading=True) as executable:
        command = build_windows_dd_command(
            executable, "read", current.path, current.logical_sector_size, offset, byte_count,
        )
        process = _start_dd(command, reading=True)
    _ACTIVE_PROCESS = process
    stderr_result: list[str] = []
    stderr_thread = threading.Thread(target=_read_stderr, args=(process.stderr, stderr_result), daemon=True)
    stderr_thread.start()
    copied = 0
    try:
        _send_json(connection, event="started", action="read", byte_count=byte_count)
        assert process.stdout is not None
        sink = _ConnectionSink(connection)
        if gpt_layout is not None:
            transform_read_stream(process.stdout, sink, byte_count, gpt_layout)
            copied = byte_count
        else:
            while copied < byte_count:
                chunk = process.stdout.read(min(_CHUNK_SIZE, byte_count - copied))
                if not chunk:
                    break
                sink.write(chunk)
                copied += len(chunk)
        returncode = process.wait()
        stderr_thread.join(timeout=3)
        details = stderr_result[0] if stderr_result else ""
        if returncode != 0 or copied != byte_count:
            message = f"dd.exe read завершился с кодом {returncode}; получено {copied} из {byte_count} байт."
            if details:
                message += "\n" + details
            _send_error(connection, message)
        else:
            _send_json(connection, event="done", ok=True, byte_count=copied)
    except Exception:
        _stop_dd(process)
        if stderr_thread.is_alive():
            stderr_thread.join(timeout=3)
        raise
    finally:
        _ACTIVE_PROCESS = None


def _run_write(connection, request: dict) -> None:
    current, offset, byte_count = _validate_request(request, action="write")
    with _dd_for_operation(connection, request, current, reading=False) as executable:
        with _locked_disk_volumes(current):
            _run_write_locked(connection, request, current, offset, byte_count, executable)


def _run_write_locked(connection, request: dict, current: Disk, offset: int, byte_count: int, executable: str) -> None:
    global _ACTIVE_PROCESS
    command = build_windows_dd_command(
        executable,
        "write",
        current.path,
        current.logical_sector_size,
        offset,
        byte_count,
    )
    process = _start_dd(command, reading=False)
    _ACTIVE_PROCESS = process
    stderr_result: list[str] = []
    stderr_thread = threading.Thread(target=_read_stderr, args=(process.stderr, stderr_result), daemon=True)
    stderr_thread.start()
    copied = 0
    block_size = choose_dd_block_size(current.logical_sector_size, offset, byte_count)
    pending = bytearray()
    try:
        _send_json(connection, event="started", action="write", byte_count=byte_count)
        assert process.stdin is not None
        while copied < byte_count:
            frame_type, payload = _receive_frame(connection)
            if frame_type == "json" and isinstance(payload, dict) and payload.get("action") == "cancel":
                raise DiskStreamError("Запись на физический диск отменена.")
            if frame_type == "eof":
                raise DiskStreamError(f"Входной поток оборвался: получено {copied} из {byte_count} байт.")
            if frame_type != "data":
                raise DiskStreamError("Ожидался блок данных для записи на физический диск.")
            if not payload or copied + len(payload) > byte_count:
                raise DiskStreamError("Поток записи превысил объявленный размер образа.")
            _write_dd_blocks(process.stdin, pending, payload, block_size)
            copied += len(payload)
        frame_type, _ = _receive_frame(connection)
        if frame_type != "eof":
            raise DiskStreamError("После записи ожидается конец потока.")
        process.stdin.close()
        returncode = process.wait()
        stderr_thread.join(timeout=3)
        details = stderr_result[0] if stderr_result else ""
        if returncode != 0:
            message = f"dd.exe write завершился с кодом {returncode}."
            if details:
                message += "\n" + details
            raise DiskStreamError(message)

        if bool(request.get("clone_gpt")) and _int_field(request, "start_lba") != 0:
            raise DiskStreamError("GPT можно переносить только при записи, начинающейся с LBA 0.")
        fd = open_physical_drive_fd(current.path, write=True)
        try:
            if bool(request.get("clone_gpt")):
                try:
                    relocate_gpt_fd(
                        fd,
                        current.logical_sector_size,
                        current.sectors,
                        byte_count // current.logical_sector_size,
                    )
                except GPTNotFound as exc:
                    _send_json(connection, event="diagnostic", message=f"GPT не обнаружена в образе; переноса GPT не было: {exc}")
                else:
                    _send_json(connection, event="diagnostic", message="Резервная GPT записана в последний сектор целевого диска.")
            from .windows_raw import flush_physical_drive_fd

            flush_physical_drive_fd(fd)
        finally:
            os.close(fd)
        _send_json(connection, event="done", ok=True, byte_count=copied)
    except BrokenPipeError as error:
        _stop_dd(process)
        stderr_thread.join(timeout=3)
        details = f"\n{stderr_result[0]}" if stderr_result and stderr_result[0] else ""
        raise DiskStreamError(f"dd.exe закрыл поток записи.{details}") from error
    except Exception:
        _stop_dd(process)
        if stderr_thread.is_alive():
            stderr_thread.join(timeout=3)
        raise
    finally:
        _ACTIVE_PROCESS = None


def _write_dd_blocks(stream, pending: bytearray, payload: bytes, block_size: int) -> None:
    """Deliver complete records; Windows dd counts short pipe reads as records."""
    pending.extend(payload)
    complete_bytes = len(pending) // block_size * block_size
    if not complete_bytes:
        return
    with memoryview(pending) as data:
        for offset in range(0, complete_bytes, block_size):
            written = stream.write(data[offset:offset + block_size])
            if written != block_size:
                raise BrokenPipeError("dd.exe не получил полный блок записи.")
    del pending[:complete_bytes]




def _named_pipe_server_pid(pipe_handle: int) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_server_pid = kernel32.GetNamedPipeServerProcessId
    get_server_pid.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    get_server_pid.restype = ctypes.c_int
    process_id = ctypes.c_ulong()
    if not get_server_pid(ctypes.c_void_p(pipe_handle), ctypes.byref(process_id)):
        error = ctypes.get_last_error()
        raise OSError(error, ctypes.FormatError(error).strip())
    return int(process_id.value)


def verify_pipe_server(connection, expected_pid: int) -> None:
    actual_pid = _named_pipe_server_pid(connection.fileno())
    if actual_pid != expected_pid:
        raise DiskStreamError(
            "Канал UAC принадлежит другому процессу. Подключение отклонено из соображений безопасности."
        )

def _is_user_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        return 2
    pipe_name, auth_hex, expected_parent_pid_text = args
    try:
        auth_key = bytes.fromhex(auth_hex)
        expected_parent_pid = int(expected_parent_pid_text)
        if len(auth_key) < 32 or expected_parent_pid <= 0:
            raise ValueError("invalid helper authentication parameters")
        connection = Client(pipe_name, family="AF_PIPE", authkey=auth_key)
        verify_pipe_server(connection, expected_parent_pid)
    except Exception:
        return 3

    if not _is_user_admin():
        _send_error(connection, "Windows не предоставила права администратора. Подтверди запрос UAC.")
        connection.close()
        return 5

    _send_json(connection, event="ready", elevated=True)
    while True:
        try:
            frame_type, request = _receive_frame(connection)
            if frame_type != "json" or not isinstance(request, dict):
                raise DiskStreamError("Ожидалось управляющее JSON-сообщение.")
            action = request.get("action")
            if action == "quit":
                _send_json(connection, event="stopped")
                return 0
            if action == "gpt_info":
                _run_gpt_info(connection, request)
            elif action == "read":
                _run_read(connection, request)
            elif action == "write":
                _run_write(connection, request)
            else:
                raise DiskStreamError("Неизвестное действие Windows-помощника.")
        except EOFError:
            return 0
        except Exception as exc:
            _send_error(connection, str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
