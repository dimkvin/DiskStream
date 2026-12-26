"""UAC-elevated Windows helper client using an authenticated named pipe.

Only the helper process is elevated. The Qt application, XZ/SSH pipelines and
user-selected storage stay in the normal desktop user's process.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
from multiprocessing.connection import Listener
from pathlib import Path
from typing import BinaryIO, Callable

from .core import DiskStreamError

_CHUNK_SIZE = 1024 * 1024
_ERROR_CANCELLED = 1223
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NOASYNC = 0x00000100
_SW_HIDE = 0
_INFINITE = 0xFFFFFFFF
_WAIT_OBJECT_0 = 0


class _ShellExecuteInfoW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_ulong),
        ("hIconOrMonitor", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _send_json(connection, **payload) -> None:
    connection.send_bytes(
        b"J" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )


def _decode_frame(frame: bytes) -> tuple[str, bytes | dict]:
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
            raise DiskStreamError("Получено некорректное управляющее сообщение от UAC-помощника.") from exc
        if not isinstance(value, dict):
            raise DiskStreamError("Управляющее сообщение UAC-помощника должно быть JSON-объектом.")
        return "json", value
    raise DiskStreamError("Получен неизвестный тип кадра от UAC-помощника.")


def _kernel32_process_api():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.TerminateProcess.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    return kernel32


def _terminate_and_wait(handle, timeout_ms: int = 3000) -> None:
    if not handle:
        return
    kernel32 = _kernel32_process_api()
    if kernel32.WaitForSingleObject(handle, 0) != _WAIT_OBJECT_0:
        kernel32.TerminateProcess(handle, 1)
        kernel32.WaitForSingleObject(handle, timeout_ms)


def _close_process_handle(handle) -> None:
    if handle:
        _kernel32_process_api().CloseHandle(handle)


def _process_id(handle) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_process_id = kernel32.GetProcessId
    get_process_id.argtypes = (ctypes.c_void_p,)
    get_process_id.restype = ctypes.c_uint32
    process_id = int(get_process_id(handle))
    if process_id <= 0:
        error = ctypes.get_last_error()
        raise OSError(error, ctypes.FormatError(error).strip())
    return process_id


def _named_pipe_client_pid(pipe_handle: int) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_client_pid = kernel32.GetNamedPipeClientProcessId
    get_client_pid.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    get_client_pid.restype = ctypes.c_int
    process_id = ctypes.c_ulong()
    if not get_client_pid(ctypes.c_void_p(pipe_handle), ctypes.byref(process_id)):
        error = ctypes.get_last_error()
        raise OSError(error, ctypes.FormatError(error).strip())
    return int(process_id.value)


def _write_all(stream: BinaryIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise BrokenPipeError("Канал UAC-помощника закрылся во время передачи данных.")
        view = view[written:]


class WindowsPrivilegedSession:
    """Owns an elevated helper and a single authenticated AF_PIPE connection."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._state = "stopped"
        self._error = ""
        self._listener = None
        self._connection = None
        self._process_handle = None
        self._pipe_name = ""
        self._auth_key = b""
        self._accept_thread: threading.Thread | None = None
        self._monitor_thread: threading.Thread | None = None
        self._closing = False

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._state == "ready" and self._connection is not None

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    def _helper_target(self) -> tuple[str, list[str], str]:
        compiled = globals().get("__compiled__")
        # A wheel's diskstream.exe is a console script, not a Nuitka binary.
        packaged = Path(__file__).resolve().parent / "_launchers" / "diskstream-windows.py"
        if compiled is None and packaged.is_file():
            executable = str(Path(getattr(sys, "_base_executable", None) or sys.executable).absolute())
            arguments = ["-I", "-S", str(packaged), self._pipe_name, self._auth_key.hex(), str(os.getpid())]
            return executable, arguments, str(packaged.parent)
        candidates = []
        if compiled is not None:
            candidates.append(getattr(compiled, "process_exe", None))
        # sys.argv[0] remains the original .exe in Nuitka onefile mode, while
        # sys.executable may point into the temporary extraction directory.
        if sys.argv and sys.argv[0] and Path(sys.argv[0]).suffix.casefold() == ".exe":
            candidates.append(sys.argv[0])
        for candidate in candidates:
            if candidate and Path(candidate).is_file():
                executable = str(Path(candidate).absolute())
                return executable, [
                    "--diskstream-windows-helper", self._pipe_name, self._auth_key.hex(), str(os.getpid())
                ], str(Path(executable).parent)
        if compiled is not None or (sys.argv and str(sys.argv[0]).lower().endswith(".exe")):
            raise DiskStreamError("Не найден исполняемый файл DiskStream для UAC-помощника Nuitka.")

        # A Windows venv launcher spawns the actual interpreter as a child.
        # Launch it directly so the pipe peer is the process returned by UAC.
        executable = str(Path(getattr(sys, "_base_executable", None) or sys.executable).absolute())
        project_root = Path(__file__).resolve().parents[2]
        helper_script = project_root / "tools" / "diskstream-windows.py"
        if not helper_script.is_file():
            raise DiskStreamError(
                "Не найден tools/diskstream-windows.py. Запускай DiskStream из корня репозитория."
            )
        return executable, [str(helper_script), self._pipe_name, self._auth_key.hex(), str(os.getpid())], str(project_root)

    @staticmethod
    def _shell_execute_runas(executable: str, arguments: list[str], working_directory: str):
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell_execute = shell32.ShellExecuteExW
        shell_execute.argtypes = [ctypes.POINTER(_ShellExecuteInfoW)]
        shell_execute.restype = ctypes.c_int

        info = _ShellExecuteInfoW()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC
        info.lpVerb = "runas"
        info.lpFile = executable
        info.lpParameters = subprocess.list2cmdline(arguments)
        info.lpDirectory = working_directory
        info.nShow = _SW_HIDE
        if not shell_execute(ctypes.byref(info)):
            error = ctypes.get_last_error()
            if error == _ERROR_CANCELLED:
                raise PermissionError("Запрос UAC отменён пользователем.")
            raise OSError(error, ctypes.FormatError(error).strip())
        if not info.hProcess:
            raise OSError("ShellExecuteExW не вернул дескриптор процесса-помощника.")
        return info.hProcess

    def _reap_previous_process(self) -> None:
        with self._lock:
            # Never reap a live helper: start() may be called repeatedly by the
            # UI while its UAC prompt or authenticated session is still active.
            if self._state in {"starting", "ready"}:
                return
            handle = self._process_handle
            monitor = self._monitor_thread
            accept_thread = self._accept_thread
            if handle is None and accept_thread is None:
                return
        if handle:
            _terminate_and_wait(handle, timeout_ms=3000)
        if monitor is not None and monitor is not threading.current_thread():
            monitor.join(timeout=3.0)
        if accept_thread is not None and accept_thread is not threading.current_thread():
            accept_thread.join(timeout=3.0)
        if monitor is not None and monitor.is_alive():
            raise DiskStreamError("Не удалось дождаться завершения предыдущего UAC-помощника.")
        if accept_thread is not None and accept_thread.is_alive():
            raise DiskStreamError("Предыдущий запрос UAC ещё не завершился. Закрой диалог Windows и повтори.")
        if handle:
            _close_process_handle(handle)
        with self._lock:
            if self._process_handle == handle:
                self._process_handle = None
            if self._monitor_thread is monitor:
                self._monitor_thread = None
            if self._accept_thread is accept_thread:
                self._accept_thread = None

    def start(self) -> None:
        if os.name != "nt":
            raise DiskStreamError("UAC-помощник доступен только в Windows.")
        with self._lock:
            if self._state in {"starting", "ready"}:
                return
        self._reap_previous_process()
        with self._lock:
            if self._state in {"starting", "ready"}:
                return
            self._state = "starting"
            self._error = ""
            self._closing = False
            self._pipe_name = rf"\\.\pipe\DiskStream-{uuid.uuid4().hex}"
            self._auth_key = secrets.token_bytes(32)
            try:
                self._listener = Listener(self._pipe_name, family="AF_PIPE", authkey=self._auth_key)
            except Exception as exc:
                self._state = "failed"
                self._error = f"Не удалось создать защищённый канал UAC: {exc}"
                raise DiskStreamError(self._error) from exc

        self._accept_thread = threading.Thread(
            target=self._launch_and_accept, name="diskstream-uac-launch", daemon=True
        )
        self._accept_thread.start()

    def _launch_and_accept(self) -> None:
        try:
            executable, arguments, working_directory = self._helper_target()
            process_handle = self._shell_execute_runas(executable, arguments, working_directory)
            with self._lock:
                self._process_handle = process_handle
                closing = self._closing
            if closing:
                _terminate_and_wait(process_handle)
                _close_process_handle(process_handle)
                with self._lock:
                    if self._process_handle == process_handle:
                        self._process_handle = None
                return
            self._monitor_thread = threading.Thread(
                target=self._monitor_process, name="diskstream-uac-monitor", daemon=True
            )
            self._monitor_thread.start()

            listener = self._listener
            if listener is None:
                raise DiskStreamError("Канал UAC был закрыт до подключения помощника.")
            connection = listener.accept()
            expected_helper_pid = _process_id(process_handle)
            actual_helper_pid = _named_pipe_client_pid(connection.fileno())
            if actual_helper_pid != expected_helper_pid:
                connection.close()
                raise DiskStreamError(
                    "К каналу UAC подключился не тот процесс. Соединение отклонено из соображений безопасности."
                )
            if not connection.poll(60.0):
                connection.close()
                raise DiskStreamError("UAC-помощник подключился, но не подтвердил готовность за 60 секунд.")
            frame_type, payload = _decode_frame(connection.recv_bytes())
            if frame_type != "json" or not isinstance(payload, dict):
                raise DiskStreamError("UAC-помощник прислал некорректное приветствие.")
            if payload.get("event") == "error":
                raise DiskStreamError(str(payload.get("message") or "Ошибка запуска UAC-помощника."))
            if payload.get("event") != "ready" or not payload.get("elevated"):
                raise DiskStreamError("UAC-помощник не подтвердил повышенные права.")
            with self._lock:
                if self._closing:
                    connection.close()
                    return
                self._connection = connection
                self._state = "ready"
        except PermissionError as exc:
            self._set_failed(str(exc))
            self._stop_helper_process()
        except Exception as exc:
            self._set_failed(f"Не удалось запустить UAC-помощник: {exc}")
            self._stop_helper_process()
        finally:
            listener = self._listener
            if listener is not None:
                try:
                    listener.close()
                except Exception:
                    pass
                self._listener = None

    def _stop_helper_process(self) -> None:
        with self._lock:
            handle = self._process_handle
            monitor = self._monitor_thread
        if handle:
            _terminate_and_wait(handle, timeout_ms=3000)
        if monitor is not None and monitor is not threading.current_thread():
            monitor.join(timeout=3.0)
        if handle and (monitor is None or not monitor.is_alive()):
            _close_process_handle(handle)
            with self._lock:
                if self._process_handle == handle:
                    self._process_handle = None
                if self._monitor_thread is monitor:
                    self._monitor_thread = None

    def _set_failed(self, message: str) -> None:
        with self._lock:
            if self._closing:
                return
            self._state = "failed"
            self._error = message

    def _monitor_process(self) -> None:
        with self._lock:
            handle = self._process_handle
        if not handle:
            return
        kernel32 = _kernel32_process_api()
        result = kernel32.WaitForSingleObject(handle, _INFINITE)
        if result != _WAIT_OBJECT_0:
            return
        exit_code = ctypes.c_uint32()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        with self._lock:
            if self._closing or self._state in {"stopped", "failed"}:
                return
            self._state = "failed"
            self._error = (
                "UAC-помощник завершился неожиданно "
                f"(код {exit_code.value}). Запроси права повторно."
            )
            connection = self._connection
            listener = self._listener if connection is None else None
            self._connection = None
            if listener is not None:
                self._listener = None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
        if listener is not None:
            try:
                listener.close()
            except Exception:
                pass

    def _get_connection(self):
        with self._lock:
            if self._state != "ready" or self._connection is None:
                raise DiskStreamError(self._error or "Нет активного UAC-помощника. Запроси права повторно.")
            return self._connection

    def _send(self, payload: dict) -> None:
        connection = self._get_connection()
        connection.send_bytes(
            b"J" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )

    def _receive(
        self, timeout: float, cancel_event: threading.Event | None = None, *, abort_on_timeout: bool = False,
    ) -> tuple[str, bytes | dict]:
        connection = self._get_connection()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                self.abort()
                raise DiskStreamError("Операция отменена.")
            if connection.poll(0.1):
                return _decode_frame(connection.recv_bytes())
            with self._lock:
                handle = self._process_handle
            if handle:
                kernel32 = _kernel32_process_api()
                if kernel32.WaitForSingleObject(handle, 0) == _WAIT_OBJECT_0:
                    raise DiskStreamError(self.error or "UAC-помощник завершился во время операции.")
        if abort_on_timeout:
            self.abort()
        raise DiskStreamError("Истекло время ожидания ответа UAC-помощника.")

    def _expect(self, event_name: str, *, timeout: float, cancel_event=None, abort_on_timeout: bool = False) -> dict:
        while True:
            frame_type, payload = self._receive(timeout, cancel_event, abort_on_timeout=abort_on_timeout)
            if frame_type != "json" or not isinstance(payload, dict):
                raise DiskStreamError("Во время управляющей операции получен неожиданный блок данных.")
            event = payload.get("event")
            if event == "diagnostic":
                continue
            if event == "error":
                raise DiskStreamError(str(payload.get("message") or "Ошибка UAC-помощника."))
            if event == event_name:
                return payload
            if event == "done" and not payload.get("ok"):
                raise DiskStreamError(str(payload.get("message") or "Операция dd завершилась с ошибкой."))
            raise DiskStreamError(f"UAC-помощник прислал неожиданный ответ: {event!r}.")

    def run_helper_command(self, request: dict, expected_event: str, *, timeout: float = 45.0) -> dict:
        with self._io_lock:
            self._send(request)
            return self._expect(expected_event, timeout=timeout)

    def _begin_stream(self, request: dict, cancel_event: threading.Event) -> dict:
        self._send(request)
        if "external_dd" in request:
            approval = self._expect(
                "external_dd_approved", timeout=180.0, cancel_event=cancel_event, abort_on_timeout=True,
            )
            if cancel_event.is_set():
                self.abort()
                raise DiskStreamError("Операция отменена.")
            self._send({"action": "start_external_dd", "token": approval["token"]})
        return self._expect("started", timeout=60.0, cancel_event=cancel_event)

    def read_stream(
        self,
        request: dict,
        sink: BinaryIO,
        byte_count: int,
        cancel_event: threading.Event,
        progress: Callable[[int], None],
    ) -> None:
        if byte_count <= 0:
            raise DiskStreamError("Размер диапазона чтения должен быть больше нуля.")
        with self._io_lock:
            started = self._begin_stream(request, cancel_event)
            if int(started.get("byte_count") or -1) != byte_count:
                self.abort()
                raise DiskStreamError("UAC-помощник подтвердил другой размер чтения.")
            copied = 0
            while copied < byte_count:
                frame_type, payload = self._receive(120.0, cancel_event)
                if frame_type == "data":
                    if not payload or copied + len(payload) > byte_count:
                        self.abort()
                        raise DiskStreamError("UAC-помощник передал неверный объём данных.")
                    _write_all(sink, payload)
                    copied += len(payload)
                    progress(copied)
                elif frame_type == "json" and isinstance(payload, dict):
                    event = payload.get("event")
                    if event == "error":
                        raise DiskStreamError(str(payload.get("message") or "Ошибка dd.exe при чтении."))
                    if event == "diagnostic":
                        continue
                    raise DiskStreamError("UAC-помощник завершил чтение до передачи всего диапазона.")
                else:
                    raise DiskStreamError("Поток чтения UAC-помощника оборвался.")
            result = self._expect("done", timeout=60.0, cancel_event=cancel_event)
            if not result.get("ok") or int(result.get("byte_count") or -1) != byte_count:
                raise DiskStreamError(str(result.get("message") or "Чтение физического диска завершилось некорректно."))

    def write_stream(
        self,
        request: dict,
        source: BinaryIO,
        byte_count: int,
        cancel_event: threading.Event,
        progress: Callable[[int], None],
    ) -> None:
        if byte_count <= 0:
            raise DiskStreamError("Размер образа должен быть больше нуля.")
        with self._io_lock:
            started = self._begin_stream(request, cancel_event)
            if int(started.get("byte_count") or -1) != byte_count:
                self.abort()
                raise DiskStreamError("UAC-помощник подтвердил другой размер записи.")
            copied = 0
            try:
                while copied < byte_count:
                    if cancel_event.is_set():
                        self.abort()
                        raise DiskStreamError("Запись отменена. На целевом диске остался частичный образ.")
                    chunk = source.read(min(_CHUNK_SIZE, byte_count - copied))
                    if not chunk:
                        self.abort()
                        raise DiskStreamError("Поток образа закончился раньше заявленного размера.")
                    self._get_connection().send_bytes(b"D" + chunk)
                    copied += len(chunk)
                    progress(copied)
                extra = source.read(1)
                if extra:
                    self.abort()
                    raise DiskStreamError("Распакованный образ длиннее заявленного размера.")
                self._get_connection().send_bytes(b"E")
                result = self._expect("done", timeout=180.0, cancel_event=cancel_event)
                if not result.get("ok") or int(result.get("byte_count") or -1) != byte_count:
                    raise DiskStreamError(str(result.get("message") or "Запись на физический диск завершилась некорректно."))
            except (BrokenPipeError, EOFError, OSError):
                self.abort()
                raise DiskStreamError("Связь с UAC-помощником оборвалась во время записи.")

    def abort(self) -> None:
        with self._lock:
            connection = self._connection
            listener = self._listener
            self._connection = None
            self._listener = None
            self._state = "failed"
            self._error = "UAC-помощник остановлен. Нажми «Повторить запрос прав» для продолжения работы."
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
        if listener is not None:
            try:
                listener.close()
            except Exception:
                pass
        self._stop_helper_process()

    def close(self) -> None:
        with self._lock:
            connection = self._connection
            listener = self._listener
            accept_thread = self._accept_thread
            self._closing = True
            self._listener = None
        if connection is not None:
            try:
                self._send({"action": "quit"})
                self._expect("stopped", timeout=3.0)
            except Exception:
                pass
            try:
                connection.close()
            except OSError:
                pass
        if listener is not None:
            try:
                listener.close()
            except Exception:
                pass
        self._stop_helper_process()
        if accept_thread is not None and accept_thread is not threading.current_thread():
            accept_thread.join(timeout=1.0)
        with self._lock:
            self._connection = None
            self._process_handle = None
            self._monitor_thread = None
            self._accept_thread = None
            self._state = "stopped"
            self._error = ""
