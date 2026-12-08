"""Минимальный root-side helper. Протокол — JSON request + бинарный поток.

Разрешены только read/write блочного диапазона, mount_smb/unmount_smb и quit.
Shell/произвольные команды через протокол не принимаются. Все параметры устройства
и диапазона повторно проверяются уже от root.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import stat
import tempfile
import signal
import subprocess
import sys
import threading
from pathlib import Path

from .core import (
    Disk,
    DiskStreamError,
    check_write_target,
    enumerate_disks,
    require_commands,
    resolve_command,
    validate_disk_snapshot,
    verify_device_identity,
)
from .gpt import GPTNotFound, read_gpt_fd, relocate_gpt_fd, transform_read_stream

_CHUNK_SIZE = 1024 * 1024
_REQUIRED_HELPER_COMMANDS = ("dd", "lsblk")
_ACTIVE_PROCESS: subprocess.Popen | None = None
_EMIT_LOCK = threading.Lock()
_SMB_MOUNTPOINT: Path | None = None


def _emit(event: str, **fields) -> None:
    payload = {"event": event, **fields}
    data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    with _EMIT_LOCK:
        os.write(2, data)


def _terminate_active(signum, frame) -> None:
    process = _ACTIVE_PROCESS
    if process is not None and process.poll() is None:
        try:
            process.terminate()
        except OSError:
            pass
    try:
        _run_unmount_smb()
    except Exception:
        # Best effort during forced shutdown; the normal quit path reports errors.
        pass
    raise SystemExit(128 + int(signum))


def _int_field(request: dict, name: str) -> int:
    value = request.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise DiskStreamError(f"Некорректное поле запроса: {name}.")
    return value


def _validate_request(request: dict):
    action = request.get("action")
    if action not in {"read", "write"}:
        raise DiskStreamError("Допустимые действия помощника: read, write, quit.")

    path = request.get("disk_path")
    if not isinstance(path, str) or not path.startswith("/dev/"):
        raise DiskStreamError("Помощник принимает только блочные устройства /dev/.")

    sector_size = _int_field(request, "sector_size")
    disk_size_bytes = _int_field(request, "disk_size_bytes")
    start_lba = _int_field(request, "start_lba")
    byte_count = _int_field(request, "byte_count")
    if sector_size <= 0 or disk_size_bytes <= 0 or start_lba < 0 or byte_count <= 0:
        raise DiskStreamError("Некорректный диапазон или геометрия диска.")
    if byte_count % sector_size:
        raise DiskStreamError(f"Размер диапазона не кратен сектору ({sector_size} байт).")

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
    current = next((disk for disk in enumerate_disks(include_loop=True) if disk.path == path), None)
    if current is None:
        raise DiskStreamError(f"Устройство {path} не найдено среди физических дисков/loop-устройств.")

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
    if not isinstance(path, str) or not path.startswith("/dev/"):
        raise DiskStreamError("Помощник принимает только блочные устройства /dev/.")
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
    current = next((disk for disk in enumerate_disks(include_loop=True) if disk.path == path), None)
    if current is None:
        raise DiskStreamError(f"Устройство {path} не найдено среди физических дисков/loop-устройств.")
    verify_device_identity(selected, current)
    validate_disk_snapshot(current)
    return current


def _run_gpt_info(request: dict) -> None:
    current = _validate_gpt_info_request(request)
    fd = os.open(current.path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    try:
        layout = read_gpt_fd(fd, current.logical_sector_size, current.sectors)
    except GPTNotFound as exc:
        _emit("gpt_info", valid=False, message=str(exc))
        return
    finally:
        os.close(fd)
    _emit(
        "gpt_info",
        valid=True,
        table_sectors=layout.table_sectors,
        last_used_exclusive=layout.last_used_exclusive,
        minimum_image_sectors=layout.minimum_image_sectors,
    )


def _field_text(request: dict, name: str, *, required: bool = True, strip: bool = True) -> str:
    value = request.get(name, "")
    if not isinstance(value, str):
        raise DiskStreamError(f"Поле {name} должно быть текстом.")
    if required and not value.strip():
        raise DiskStreamError(f"Не заполнено поле {name}.")
    if any(char in value for char in ("\x00", "\r", "\n")):
        raise DiskStreamError(f"Поле {name} содержит недопустимые управляющие символы.")
    return value.strip() if strip else value


def _smb_mountpoint_for_uid(uid: int) -> Path:
    runtime = Path("/run/user") / str(uid)
    try:
        runtime_stat = runtime.stat()
    except OSError as exc:
        raise DiskStreamError(f"Не найден пользовательский runtime-каталог {runtime}: {exc}") from exc
    if not stat.S_ISDIR(runtime_stat.st_mode) or runtime_stat.st_uid != uid:
        raise DiskStreamError("Runtime-каталог пользователя имеет неожиданного владельца.")

    app_dir = runtime / "diskstream"
    if app_dir.exists() or app_dir.is_symlink():
        app_stat = app_dir.lstat()
        if stat.S_ISLNK(app_stat.st_mode) or not stat.S_ISDIR(app_stat.st_mode) or app_stat.st_uid != uid:
            raise DiskStreamError("Каталог временного подключения SMB небезопасен.")
    else:
        app_dir.mkdir(mode=0o700)
        os.chown(app_dir, uid, pwd.getpwuid(uid).pw_gid)

    mountpoint = app_dir / "smb"
    if mountpoint.exists() or mountpoint.is_symlink():
        mp_stat = mountpoint.lstat()
        if stat.S_ISLNK(mp_stat.st_mode) or not stat.S_ISDIR(mp_stat.st_mode) or mp_stat.st_uid != uid:
            raise DiskStreamError("Точка монтирования SMB небезопасна.")
    else:
        mountpoint.mkdir(mode=0o700)
        os.chown(mountpoint, uid, pwd.getpwuid(uid).pw_gid)
    return mountpoint


def _run_mount_smb(request: dict) -> None:
    global _SMB_MOUNTPOINT
    if _SMB_MOUNTPOINT is not None:
        if os.path.ismount(_SMB_MOUNTPOINT):
            _emit("smb_mounted", mountpoint=str(_SMB_MOUNTPOINT), already_mounted=True)
            return
        _SMB_MOUNTPOINT = None

    raw_uid = os.environ.get("PKEXEC_UID", "")
    if not raw_uid.isdigit():
        raise DiskStreamError("Polkit не передал идентификатор пользователя (PKEXEC_UID).")
    uid = int(raw_uid)
    account = pwd.getpwuid(uid)

    share = _field_text(request, "share")
    username = _field_text(request, "username")
    password = _field_text(request, "password", strip=False)
    domain = _field_text(request, "domain", required=False)
    if not re.fullmatch(r"//[^/\s]+/[^/\s]+", share):
        raise DiskStreamError("Укажи SMB-ресурс в формате //сервер/общая_папка.")

    mount_cifs = shutil.which("mount.cifs")
    if not mount_cifs:
        raise DiskStreamError("Не найден mount.cifs. Установи пакет cifs-utils.")

    mountpoint = _smb_mountpoint_for_uid(uid)
    if os.path.ismount(mountpoint):
        raise DiskStreamError(f"В точке {mountpoint} уже смонтирована другая файловая система.")

    fd, credential_path = tempfile.mkstemp(prefix="diskstream-cifs-", dir="/run")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as credentials:
            credentials.write(f"username={username}\npassword={password}\n")
            if domain:
                credentials.write(f"domain={domain}\n")
            credentials.flush()
            os.fsync(credentials.fileno())

        gid = account.pw_gid
        options = (
            f"credentials={credential_path},uid={uid},gid={gid},"
            "file_mode=0600,dir_mode=0700,iocharset=utf8,noserverino"
        )
        result = subprocess.run(
            [mount_cifs, share, str(mountpoint), "-o", options],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if result.returncode != 0:
            details = result.stderr.strip() or result.stdout.strip()
            raise DiskStreamError(details or "Не удалось подключить SMB-ресурс. Проверь адрес, логин и пароль.")
        _SMB_MOUNTPOINT = mountpoint
        _emit("smb_mounted", mountpoint=str(mountpoint), share=share)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(credential_path)
        except OSError:
            pass


def _run_unmount_smb() -> None:
    global _SMB_MOUNTPOINT
    mountpoint = _SMB_MOUNTPOINT
    if mountpoint is not None and os.path.ismount(mountpoint):
        umount = shutil.which("umount")
        if not umount:
            raise DiskStreamError("Не найден umount: не удалось отключить SMB-ресурс.")
        result = subprocess.run([umount, str(mountpoint)], capture_output=True, text=True, timeout=20, check=False)
        if result.returncode != 0:
            raise DiskStreamError(result.stderr.strip() or "Не удалось отключить SMB-ресурс.")
    if mountpoint is not None:
        try:
            mountpoint.rmdir()
        except OSError:
            pass
        try:
            mountpoint.parent.rmdir()
        except OSError:
            pass
    _SMB_MOUNTPOINT = None
    _emit("smb_unmounted")


def _read_stderr(pipe, result: list[str]) -> None:
    chunks: list[bytes] = []
    while True:
        data = pipe.read(4096)
        if not data:
            break
        chunks.append(data)
    result.append(b"".join(chunks).decode("utf-8", errors="replace").strip())


def _run_read(request: dict) -> None:
    global _ACTIVE_PROCESS
    current, offset, byte_count = _validate_request(request)
    command = [
        resolve_command("dd") or "dd",
        f"if={current.path}",
        "bs=4M",
        f"skip={offset}",
        f"count={byte_count}",
        "iflag=skip_bytes,count_bytes,fullblock",
        "status=none",
    ]
    clone_gpt = bool(request.get("clone_gpt"))
    gpt_layout = None
    if clone_gpt:
        if _int_field(request, "start_lba") != 0:
            raise DiskStreamError("GPT можно переносить только при чтении, начинающемся с LBA 0.")
        gpt_fd = os.open(current.path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        try:
            gpt_layout = read_gpt_fd(gpt_fd, current.logical_sector_size, current.sectors)
        finally:
            os.close(gpt_fd)
        image_sectors = byte_count // current.logical_sector_size
        if image_sectors < gpt_layout.minimum_image_sectors:
            raise DiskStreamError(
                f"Для резервной GPT требуется не менее {gpt_layout.minimum_image_sectors} секторов; "
                f"передано {image_sectors}. Обнови диапазон чтения."
            )

    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    _ACTIVE_PROCESS = process
    _emit("started", action="read", byte_count=byte_count)
    stderr_result: list[str] = []
    stderr_thread = threading.Thread(target=_read_stderr, args=(process.stderr, stderr_result), daemon=True)
    stderr_thread.start()
    copied = 0
    try:
        assert process.stdout is not None

        class _StdoutSink:
            def write(self, data: bytes) -> int:
                view = memoryview(data)
                written_total = 0
                while view:
                    written = os.write(1, view)
                    if written <= 0:
                        raise BrokenPipeError("Потребитель закрыл поток чтения.")
                    written_total += written
                    view = view[written:]
                return written_total

        if gpt_layout is not None:
            transform_read_stream(process.stdout, _StdoutSink(), byte_count, gpt_layout)
            copied = byte_count
        else:
            while copied < byte_count:
                chunk = process.stdout.read(min(_CHUNK_SIZE, byte_count - copied))
                if not chunk:
                    break
                _StdoutSink().write(chunk)
                copied += len(chunk)
        returncode = process.wait()
        stderr_thread.join(timeout=3)
        details = stderr_result[0] if stderr_result else ""
        if returncode != 0 or copied != byte_count:
            message = f"dd read завершился с кодом {returncode}; получено {copied} из {byte_count} байт."
            if details:
                message += "\n" + details
            _emit("done", ok=False, message=message)
        else:
            _emit("done", ok=True, byte_count=copied)
    except (BrokenPipeError, OSError):
        if process.poll() is None:
            process.terminate()
        process.wait()
        raise
    finally:
        _ACTIVE_PROCESS = None


def _run_write(request: dict) -> None:
    global _ACTIVE_PROCESS
    current, offset, byte_count = _validate_request(request)
    command = [
        resolve_command("dd") or "dd",
        f"of={current.path}",
        "bs=4M",
        f"seek={offset}",
        "oflag=seek_bytes",
        "conv=notrunc",
        "status=none",
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=0)
    _ACTIVE_PROCESS = process
    _emit("started", action="write", byte_count=byte_count)
    stderr_result: list[str] = []
    stderr_thread = threading.Thread(target=_read_stderr, args=(process.stderr, stderr_result), daemon=True)
    stderr_thread.start()
    copied = 0
    try:
        assert process.stdin is not None
        while copied < byte_count:
            chunk = sys.stdin.buffer.read(min(_CHUNK_SIZE, byte_count - copied))
            if not chunk:
                raise DiskStreamError(f"Входной поток оборвался: получено {copied} из {byte_count} байт.")
            view = memoryview(chunk)
            while view:
                written = process.stdin.write(view)
                if written is None or written <= 0:
                    raise BrokenPipeError("dd закрыл поток записи.")
                view = view[written:]
            copied += len(chunk)
        process.stdin.close()
        returncode = process.wait()
        stderr_thread.join(timeout=3)
        details = stderr_result[0] if stderr_result else ""
        if returncode != 0:
            message = f"dd write завершился с кодом {returncode}."
            if details:
                message += "\n" + details
            _emit("done", ok=False, message=message)
        else:
            if bool(request.get("clone_gpt")):
                if _int_field(request, "start_lba") != 0:
                    raise DiskStreamError("GPT можно переносить только при записи, начинающейся с LBA 0.")
                fd = os.open(current.path, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
                try:
                    try:
                        relocate_gpt_fd(
                            fd,
                            current.logical_sector_size,
                            current.sectors,
                            byte_count // current.logical_sector_size,
                        )
                    except GPTNotFound as exc:
                        _emit("diagnostic", message=f"GPT не обнаружена в образе; переноса GPT не было: {exc}")
                    else:
                        _emit("diagnostic", message="Резервная GPT записана в последний сектор целевого диска.")
                finally:
                    os.close(fd)
            _emit("done", ok=True, byte_count=copied)
    except Exception:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        process.wait()
        raise
    finally:
        _ACTIVE_PROCESS = None


def main() -> int:
    if os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        _emit("error", message="Привилегированный помощник должен быть запущен от root через pkexec.")
        return 1
    signal.signal(signal.SIGTERM, _terminate_active)
    signal.signal(signal.SIGINT, _terminate_active)
    try:
        require_commands(*_REQUIRED_HELPER_COMMANDS)
    except Exception as exc:
        _emit("error", message=str(exc))
        return 1

    _emit("ready", uid=os.geteuid(), pid=os.getpid())
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return 0
        if len(raw) > 65536:
            _emit("error", message="Слишком большой управляющий запрос.")
            return 2
        try:
            request = json.loads(raw.decode("utf-8"))
            if not isinstance(request, dict):
                raise DiskStreamError("Ожидался JSON-объект запроса.")
            action = request.get("action")
            if action == "quit":
                try:
                    _run_unmount_smb()
                except Exception as exc:
                    _emit("diagnostic", message=f"Не удалось отключить SMB при выходе: {exc}")
                _emit("stopped")
                return 0
            if action == "mount_smb":
                _run_mount_smb(request)
            elif action == "unmount_smb":
                _run_unmount_smb()
            elif action == "gpt_info":
                _run_gpt_info(request)
            elif action == "read":
                _run_read(request)
            elif action == "write":
                _run_write(request)
            else:
                raise DiskStreamError("Неизвестное действие привилегированного помощника.")
        except Exception as exc:
            _emit("error", message=str(exc))
            # Для отказа валидации сервер остаётся готов и ждёт следующий запрос.
            if isinstance(exc, (BrokenPipeError, OSError)):
                return 1
    

if __name__ == "__main__":
    raise SystemExit(main())
