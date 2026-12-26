"""Управление долгоживущим узким привилегированным DD-помощником через Polkit.

Окно Qt остаётся обычным пользовательским процессом. `pkexec` поднимает только
CLI-помощник, который умеет читать/писать заранее проверенные диапазоны блочных
устройств и не принимает произвольные shell-команды.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import BinaryIO, Callable

from .core import DiskStreamError

CHUNK_SIZE = 1024 * 1024


def _write_all(stream: BinaryIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None:
            # Some buffered streams return None to mean all bytes were accepted.
            return
        if written <= 0:
            raise BrokenPipeError("Поток закрылся во время передачи данных.")
        view = view[written:]


class PrivilegedClient:
    """Клиент локального процесса, запущенного через pkexec.

    После старта Polkit-аутентификация запрашивается один раз. Весь GUI, SSH и
    работа с пользовательскими каталогами остаются под обычным UID.
    """

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self._events: queue.Queue[dict] = queue.Queue()
        self._operation_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._ready = False
        self._state = "stopped"
        self._error = ""
        self._stderr_thread: threading.Thread | None = None
        self._windows_session = None
        self._windows_smb_share = ""
        if os.name == "nt":
            from .windows_privileged import WindowsPrivilegedSession

            self._windows_session = WindowsPrivilegedSession()

    @property
    def ready(self) -> bool:
        if self._windows_session is not None:
            return self._windows_session.ready
        with self._state_lock:
            return self._ready and self.process is not None and self.process.poll() is None

    @property
    def state(self) -> str:
        if self._windows_session is not None:
            return self._windows_session.state
        with self._state_lock:
            if self._ready and self.process is not None and self.process.poll() is None:
                return "ready"
            return self._state

    @property
    def error(self) -> str:
        if self._windows_session is not None:
            return self._windows_session.error
        with self._state_lock:
            return self._error

    def _helper_command(self) -> list[str]:
        compiled_info = globals().get("__compiled__")
        if compiled_info is not None:
            # In Nuitka standalone, sys.executable may point to a bundled
            # interpreter path such as <dist>/python. It is not the launcher
            # binary and may not exist in the distribution. process_exe is
            # Nuitka's supported path for re-executing the compiled program.
            candidates = (
                getattr(compiled_info, "process_exe", None),
                sys.argv[0] if sys.argv else None,
            )
            for candidate in candidates:
                if not candidate:
                    continue
                executable = Path(candidate).absolute()
                if executable.is_file() and os.access(executable, os.X_OK):
                    return [str(executable), "--diskstream-privileged-helper"]
            raise DiskStreamError(
                "Не удалось определить исполняемый файл DiskStream для запуска DD-помощника. "
                "Проверь целостность standalone-сборки Nuitka."
            )

        # В режиме разработки sys.executable — настоящий Python из .venv.
        # Скрипт сам добавит ./src в sys.path, поэтому очищенное окружение
        # pkexec не мешает.
        executable = Path(sys.executable).absolute()
        packaged = Path(__file__).resolve().parent / "_launchers" / "diskstream-privileged.py"
        if packaged.is_file():
            return [str(executable), "-I", "-S", str(packaged)]
        project_root = Path(__file__).resolve().parents[2]
        helper_script = project_root / "tools" / "diskstream-privileged.py"
        if not helper_script.is_file():
            raise DiskStreamError(
                "Не найден tools/diskstream-privileged.py. Запускай DiskStream из корня репозитория "
                "или собери standalone-версию через pyencase."
            )
        return [str(executable), str(helper_script)]

    def start(self) -> None:
        if self.ready or self.state == "starting":
            return
        if self._windows_session is not None:
            self._windows_session.start()
            return
        pkexec = shutil.which("pkexec")
        if not pkexec:
            raise DiskStreamError(
                "Не найден pkexec (Polkit). Установи пакет pkexec и проверь, что в графической "
                "сессии запущен Polkit authentication agent."
            )

        command = [pkexec, *self._helper_command()]
        try:
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                close_fds=True,
            )
        except OSError as exc:
            raise DiskStreamError(f"Не удалось запустить pkexec: {exc}") from exc

        with self._state_lock:
            self._ready = False
            self._state = "starting"
            self._error = ""
        self._events = queue.Queue()
        self._stderr_thread = threading.Thread(target=self._read_events, name="diskstream-polkit-events", daemon=True)
        self._stderr_thread.start()

    def _read_events(self) -> None:
        process = self.process
        if process is None or process.stderr is None:
            return
        diagnostics: list[str] = []
        try:
            for raw in iter(process.stderr.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    diagnostics.append(line)
                    continue
                if event.get("event") == "ready":
                    with self._state_lock:
                        self._ready = True
                        self._state = "ready"
                    continue
                if event.get("event") == "stopped":
                    with self._state_lock:
                        self._ready = False
                        self._state = "stopped"
                    continue
                if event.get("event") == "error":
                    with self._state_lock:
                        if not self._ready:
                            self._state = "failed"
                            self._error = str(event.get("message") or "Ошибка запуска DD-помощника.")
                self._events.put(event)
        except OSError as exc:
            diagnostics.append(str(exc))
        finally:
            code = process.poll()
            if code is None:
                try:
                    code = process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    code = None
            with self._state_lock:
                if self._state != "stopped" and not self._ready:
                    self._state = "failed"
                    if not self._error:
                        details = "\n".join(diagnostics)
                        self._error = details or (
                            "Polkit не выдал права или привилегированный помощник завершился "
                            f"(код {code}). Проверь, что запрос аутентификации не был отменён."
                        )
                elif self._state != "stopped" and code is not None:
                    self._state = "failed"
                    self._ready = False
                    self._error = "Привилегированный помощник завершился неожиданно. Запроси права повторно."

    def _wait_event(self, expected: str, cancel_event: threading.Event | None = None, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                self.abort()
                raise DiskStreamError("Операция отменена.")
            process = self.process
            if process is None or process.poll() is not None:
                raise DiskStreamError(self.error or "Привилегированный помощник больше не работает.")
            try:
                event = self._events.get(timeout=0.1)
            except queue.Empty:
                continue
            kind = event.get("event")
            if kind == "diagnostic":
                continue
            if kind == "error":
                raise DiskStreamError(str(event.get("message") or "Ошибка привилегированного помощника."))
            if kind == expected:
                return event
            if kind == "done":
                if not event.get("ok"):
                    raise DiskStreamError(str(event.get("message") or "Операция dd завершилась с ошибкой."))
                if expected != "done":
                    raise DiskStreamError("Помощник завершил операцию до начала передачи данных.")
                return event
        raise DiskStreamError("Истекло время ожидания ответа привилегированного помощника.")

    def _begin(self, request: dict, cancel_event: threading.Event) -> None:
        if not self.ready:
            raise DiskStreamError(self.error or "Привилегированный помощник не авторизован. Запроси права повторно.")
        process = self.process
        if process is None or process.stdin is None:
            raise DiskStreamError("Канал связи с привилегированным помощником недоступен.")
        payload = (json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        _write_all(process.stdin, payload)
        process.stdin.flush()
        self._wait_event("started", cancel_event, timeout=60.0)

    def read_stream(
        self,
        request: dict,
        sink: BinaryIO,
        byte_count: int,
        cancel_event: threading.Event,
        progress: Callable[[int], None],
    ) -> None:
        if self._windows_session is not None:
            self._windows_session.read_stream(request, sink, byte_count, cancel_event, progress)
            return
        if byte_count <= 0:
            raise DiskStreamError("Размер диапазона чтения должен быть больше нуля.")
        with self._operation_lock:
            self._begin(request, cancel_event)
            process = self.process
            if process is None or process.stdout is None:
                raise DiskStreamError("Канал чтения привилегированного помощника недоступен.")
            remaining = byte_count
            copied = 0
            while remaining:
                if cancel_event.is_set():
                    self.abort()
                    raise DiskStreamError("Чтение отменено.")
                try:
                    chunk = os.read(process.stdout.fileno(), min(CHUNK_SIZE, remaining))
                except OSError:
                    self.abort()
                    raise DiskStreamError("Канал чтения от привилегированного помощника оборвался.")
                if not chunk:
                    # Забрать диагностическое событие, если dd сообщил ошибку.
                    try:
                        self._wait_event("done", cancel_event, timeout=2.0)
                    except DiskStreamError as exc:
                        raise exc
                    raise DiskStreamError("dd завершился раньше, чем передал весь выбранный диапазон.")
                try:
                    _write_all(sink, chunk)
                except (BrokenPipeError, OSError):
                    self.abort()
                    raise DiskStreamError("Сжатие или передача образа прекратились раньше чтения диска.")
                copied += len(chunk)
                remaining -= len(chunk)
                progress(copied)
            result = self._wait_event("done", cancel_event, timeout=60.0)
            if not result.get("ok"):
                raise DiskStreamError(str(result.get("message") or "Ошибка чтения блочного устройства."))

    def write_stream(
        self,
        request: dict,
        source: BinaryIO,
        byte_count: int,
        cancel_event: threading.Event,
        progress: Callable[[int], None],
    ) -> None:
        if self._windows_session is not None:
            self._windows_session.write_stream(request, source, byte_count, cancel_event, progress)
            return
        if byte_count <= 0:
            raise DiskStreamError("Размер образа должен быть больше нуля.")
        with self._operation_lock:
            self._begin(request, cancel_event)
            process = self.process
            if process is None or process.stdin is None:
                raise DiskStreamError("Канал записи привилегированного помощника недоступен.")
            remaining = byte_count
            copied = 0
            try:
                while remaining:
                    if cancel_event.is_set():
                        self.abort()
                        raise DiskStreamError("Запись отменена. На целевом диске остался частичный образ.")
                    chunk = source.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        self.abort()
                        raise DiskStreamError("Поток образа закончился раньше заявленного размера.")
                    _write_all(process.stdin, chunk)
                    copied += len(chunk)
                    remaining -= len(chunk)
                    progress(copied)
                # Сначала забираем ответ помощника, чтобы в очереди не осталось
                # событие done, если размер XZ неожиданно не совпал с заголовком.
                self._wait_event("done", cancel_event, timeout=120.0)
                extra = source.read(1)
                if extra:
                    raise DiskStreamError("Распакованный образ длиннее размера, указанного в XZ-заголовке.")
            except (BrokenPipeError, OSError):
                self.abort()
                raise DiskStreamError("Связь с привилегированным помощником оборвалась во время записи.")


    def run_helper_command(self, request: dict, expected_event: str, *, timeout: float = 45.0) -> dict:
        """Send a small non-streaming command to the restricted disk helper."""
        if self._windows_session is not None:
            return self._windows_session.run_helper_command(request, expected_event, timeout=timeout)
        with self._operation_lock:
            if not self.ready:
                raise DiskStreamError(self.error or "Привилегированный помощник не авторизован.")
            process = self.process
            if process is None or process.stdin is None:
                raise DiskStreamError("Канал связи с привилегированным помощником недоступен.")
            payload = (json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            _write_all(process.stdin, payload)
            process.stdin.flush()
            return self._wait_event(expected_event, threading.Event(), timeout=timeout)

    def read_gpt_info(self, disk) -> dict:
        """Ask the root helper to inspect GPT metadata without writing to the disk."""
        return self.run_helper_command(
            {
                "action": "gpt_info",
                "disk_path": disk.path,
                "sector_size": disk.logical_sector_size,
                "disk_size_bytes": disk.size_bytes,
                "disk_major_minor": disk.major_minor,
                "disk_serial": disk.serial,
                "disk_wwn": disk.wwn,
            },
            "gpt_info",
            timeout=30.0,
        )

    def mount_smb(self, share: str, username: str, password: str, domain: str = "") -> str:
        if self._windows_session is not None:
            from .windows_smb import connect_smb

            self._windows_smb_share = connect_smb(share, username, password, domain)
            return self._windows_smb_share
        event = self.run_helper_command(
            {
                "action": "mount_smb",
                "share": share,
                "username": username,
                "password": password,
                "domain": domain,
            },
            "smb_mounted",
            timeout=60.0,
        )
        return str(event.get("mountpoint") or "")

    def unmount_smb(self) -> None:
        if self._windows_session is not None:
            if self._windows_smb_share:
                from .windows_smb import disconnect_smb

                disconnect_smb(self._windows_smb_share)
                self._windows_smb_share = ""
            return
        if not self.ready:
            return
        self.run_helper_command({"action": "unmount_smb"}, "smb_unmounted", timeout=20.0)

    def abort(self) -> None:
        if self._windows_session is not None:
            self._windows_session.abort()
            return
        process = self.process
        if process is None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        except OSError:
            pass
        with self._state_lock:
            self._ready = False
            self._state = "failed"
            self._error = "Привилегированный помощник остановлен. Нажми «Повторить запрос прав» для продолжения работы."

    def close(self) -> None:
        if self._windows_session is not None:
            try:
                self.unmount_smb()
            except DiskStreamError:
                # Closing the GUI must not force-disconnect a share still in use.
                # The WNet session will be released by Windows at logoff.
                pass
            finally:
                self._windows_session.close()
            return
        process = self.process
        if process is None:
            return
        if self.ready and process.stdin is not None:
            try:
                _write_all(process.stdin, b'{"action":"quit"}\n')
                process.stdin.flush()
                process.stdin.close()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                self.abort()
        elif process.poll() is None:
            self.abort()
        with self._state_lock:
            self._ready = False
            self._state = "stopped"
