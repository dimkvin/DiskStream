from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from PySide6.QtCore import QThread, Signal

from .i18n import tr
from .core import (
    DiskStreamError,
    check_write_target,
    enumerate_disks,
    format_bytes,
    remote_shell_path,
    resolve_command,
    shell_command_for_remote_temp,
    verify_device_identity,
    xz_uncompressed_size,
)
from .privileged import PrivilegedClient
from .remote_linux import LinuxSSHSource


@dataclass
class OperationSpec:
    direction: str  # "read" or "write"
    disk_path: str
    sector_size: int
    disk_size_bytes: int
    start_lba: int
    end_lba_inclusive: int
    storage_kind: str  # "local", "smb", "ssh"
    directory: str
    filename: str
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_port: int = 22
    compression_level: int = 3
    disk_major_minor: str = ""
    disk_serial: str = ""
    disk_wwn: str = ""
    clone_gpt: bool = False
    xz_command: str = ""
    external_dd: tuple[str, str] | None = None
    linux_source: LinuxSSHSource | None = None
    source_client: object | None = None
    freeze_source: bool = False


class OperationWorker(QThread):
    log = Signal(str)
    progress = Signal(int)

    def __init__(self, spec: OperationSpec, privileged: PrivilegedClient, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.privileged = privileged
        self._xz_command = spec.xz_command or resolve_command("xz") or "xz"
        self._cancel = threading.Event()
        self._proc_lock = threading.Lock()
        self._processes: list[subprocess.Popen] = []
        self._creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._last_progress_bytes = 0
        self._total_bytes = 0
        self._source_client = None
        self.success = False
        self.message = tr("Операция не завершена.")

    def request_cancel(self) -> None:
        self._cancel.set()
        with self._proc_lock:
            for proc in self._processes:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
        # dd выполняется в отдельном pkexec-процессе. Остановка его закрывает
        # текущий поток и не оставляет незаметно работающий root-помощник.
        if self.spec.linux_source is None:
            self.privileged.abort()

    def _register(self, *processes: subprocess.Popen) -> None:
        with self._proc_lock:
            self._processes = list(processes)

    def _clear_processes(self) -> None:
        with self._proc_lock:
            self._processes = []

    def _ssh_base(self) -> list[str]:
        target = f"{self.spec.ssh_user}@{self.spec.ssh_host}" if self.spec.ssh_user else self.spec.ssh_host
        return [
            resolve_command("ssh") or "ssh",
            "-p",
            str(self.spec.ssh_port),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=12",
            "-o",
            "ServerAliveInterval=20",
            "-o",
            "ServerAliveCountMax=3",
            target,
        ]

    def _remote_file(self) -> str:
        directory = self.spec.directory.rstrip("/") or "/"
        return f"{directory}/{self.spec.filename}" if directory != "/" else f"/{self.spec.filename}"

    def _privileged_request(self, action: str, byte_count: int) -> dict:
        request = {
            "action": action,
            "disk_path": self.spec.disk_path,
            "sector_size": self.spec.sector_size,
            "disk_size_bytes": self.spec.disk_size_bytes,
            "start_lba": self.spec.start_lba,
            "byte_count": byte_count,
            "disk_major_minor": self.spec.disk_major_minor,
            "disk_serial": self.spec.disk_serial,
            "disk_wwn": self.spec.disk_wwn,
            "clone_gpt": self.spec.clone_gpt,
        }
        if os.name == "nt" and self.spec.external_dd is not None:
            path, digest = self.spec.external_dd
            request["external_dd"] = {"path": path, "sha256": digest}
        return request

    def _progress_callback(self, copied: int) -> None:
        self._last_progress_bytes = copied
        self.progress.emit(int(min(99, copied * 100 / max(self._total_bytes, 1))))

    @staticmethod
    def _read_stderr(process: subprocess.Popen) -> str:
        if process.stderr is None:
            return ""
        return process.stderr.read().decode("utf-8", errors="replace").strip()

    def _wait_process(self, process: subprocess.Popen, title: str) -> None:
        # XZ may legitimately need much longer than a few seconds to finish a
        # multi-gigabyte image after the last input byte has been delivered.
        # Do not kill a healthy compressor on an arbitrary timeout; only stop
        # it when the user explicitly cancels the operation.
        while True:
            try:
                code = process.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if not self._cancel.is_set():
                    continue
                if process.poll() is None:
                    process.terminate()
                    try:
                        code = process.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        code = process.wait()
                else:
                    code = process.wait()
                break
        message = self._read_stderr(process)
        if self._cancel.is_set():
            raise DiskStreamError(tr("{0}: операция отменена пользователем.", title))
        if code != 0:
            raise DiskStreamError(message or tr("{0}: код возврата {1}.", title, code))

    def _read_to_local(self, final_path: Path, temp_path: Path, byte_count: int) -> None:
        with open(temp_path, "wb") as output:
            p_xz = subprocess.Popen(
                [self._xz_command, f"-{self.spec.compression_level}", "-T0", "-c"],
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=self._creationflags,
            )
            self._register(p_xz)
            try:
                assert p_xz.stdin is not None
                self._read_source(p_xz.stdin, byte_count)
            except Exception:
                if p_xz.poll() is None:
                    p_xz.terminate()
                raise
            finally:
                if p_xz.stdin and not p_xz.stdin.closed:
                    p_xz.stdin.close()
            self._wait_process(p_xz, tr("Сжатие XZ"))
            output.flush()
            os.fsync(output.fileno())
        if self._cancel.is_set():
            raise DiskStreamError(tr("Чтение отменено. Частичный файл удалён."))
        test = subprocess.run(
            [self._xz_command, "-t", str(temp_path)],
            capture_output=True, text=True, check=False, creationflags=self._creationflags,
        )
        if test.returncode != 0:
            raise DiskStreamError(test.stderr.strip() or tr("Проверка созданного XZ-образа не пройдена."))
        if self._cancel.is_set():
            raise DiskStreamError(tr("Чтение отменено. Частичный файл удалён."))
        os.replace(temp_path, final_path)

    def _read_to_ssh(self, remote_final: str, byte_count: int) -> None:
        remote_temp = remote_final + f".{uuid.uuid4().hex}.partial"
        remote_cmd = shell_command_for_remote_temp(remote_temp)
        p_ssh = subprocess.Popen(
            self._ssh_base() + [remote_cmd], stdin=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, creationflags=self._creationflags,
        )
        assert p_ssh.stdin is not None
        p_xz = subprocess.Popen(
            [self._xz_command, f"-{self.spec.compression_level}", "-T0", "-c"],
            stdin=subprocess.PIPE,
            stdout=p_ssh.stdin,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=self._creationflags,
        )
        p_ssh.stdin.close()
        self._register(p_xz, p_ssh)
        try:
            assert p_xz.stdin is not None
            self._read_source(p_xz.stdin, byte_count)
            p_xz.stdin.close()
            self._wait_process(p_xz, tr("Сжатие XZ"))
            self._wait_process(p_ssh, tr("SSH-передача"))
            if self._cancel.is_set():
                raise DiskStreamError(tr("Передача отменена. Временный файл на сервере будет удалён."))
            commit_command = f"mv -f -- {remote_shell_path(remote_temp)} {remote_shell_path(remote_final)}"
            commit = subprocess.run(
                self._ssh_base() + [commit_command], capture_output=True, text=True,
                timeout=30, check=False, creationflags=self._creationflags,
            )
            if commit.returncode != 0:
                raise DiskStreamError(commit.stderr.strip() or tr("Не удалось переименовать временный образ на SSH-сервере."))
        except Exception:
            for proc in (p_xz, p_ssh):
                if proc.poll() is None:
                    proc.terminate()
            subprocess.run(
                self._ssh_base() + [f"rm -f -- {remote_shell_path(remote_temp)}"],
                capture_output=True,
                check=False,
                creationflags=self._creationflags,
            )
            raise

    def _read_source(self, sink: BinaryIO, byte_count: int) -> None:
        source = self.spec.linux_source
        if source is None:
            self.privileged.read_stream(
                self._privileged_request("read", byte_count), sink, byte_count,
                self._cancel, self._progress_callback,
            )
            return
        if source.password:
            copied = 0
            shell = source.disk_read_shell(
                self.spec.disk_path, sudo_password=True, freeze=self.spec.freeze_source,
            )
            with closing(source.password_stream(
                shell, self._cancel, stdin_secret=source.password, client=self._source_client,
            )) as stream:
                for chunk in stream:
                    if copied + len(chunk) > byte_count:
                        raise DiskStreamError(tr("Получено больше байт, чем указано в размере исходного диска."))
                    self._write_source_chunk(sink, chunk)
                    copied += len(chunk)
                    self._progress_callback(copied)
            if copied != byte_count:
                raise DiskStreamError(tr("SSH-поток оборвался: получено {0} из {1} байт.", copied, byte_count))
            return

        with tempfile.TemporaryFile() as errors:
            with self._proc_lock:
                if self._cancel.is_set():
                    raise DiskStreamError(tr("Чтение отменено."))
                process = subprocess.Popen(
                    source.read_command(self.spec.disk_path, freeze=self.spec.freeze_source), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=errors, bufsize=0, creationflags=self._creationflags,
                )
                self._processes.append(process)
            assert process.stdout is not None
            copied = 0
            try:
                while copied < byte_count:
                    chunk = process.stdout.read(min(1024 * 1024, byte_count - copied))
                    if not chunk:
                        break
                    self._write_source_chunk(sink, chunk)
                    copied += len(chunk)
                    self._progress_callback(copied)
                if copied == byte_count and process.stdout.read(1):
                    raise DiskStreamError(tr("Получено больше байт, чем указано в размере исходного диска."))
                if self._cancel.is_set():
                    raise DiskStreamError(tr("Чтение отменено."))
                if process.wait():
                    errors.seek(0)
                    detail = errors.read(16384).decode("utf-8", errors="replace").strip()
                    raise DiskStreamError(detail or tr("SSH-чтение завершилось с кодом {0}.", process.returncode))
                if copied != byte_count:
                    raise DiskStreamError(tr("SSH-поток оборвался: получено {0} из {1} байт.", copied, byte_count))
            finally:
                process.stdout.close()
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

    @staticmethod
    def _write_source_chunk(sink: BinaryIO, chunk: bytes) -> None:
        remaining = memoryview(chunk)
        while remaining:
            written = sink.write(remaining)
            if not written:
                raise DiskStreamError(tr("Компрессор перестал принимать данные."))
            remaining = remaining[written:]

    def _read(self) -> None:
        source = self.spec.linux_source
        owned_client = None
        if source is not None and source.password:
            if self.spec.source_client is not None:
                self._source_client = self.spec.source_client
                self.log.emit(tr("Использую открытое SSH-соединение с источником {0}.", source.target))
            else:
                self.log.emit(tr("Открываю SSH-соединение к источнику {0}…", source.target))
                self._source_client = source.connect()
                owned_client = self._source_client
        try:
            self._read_on_source(source)
        finally:
            if owned_client is not None:
                try:
                    owned_client.close()
                except Exception:
                    pass
            self._source_client = None

    def _read_on_source(self, source: LinuxSSHSource | None) -> None:
        disks = source.disks(client=self._source_client) if source else enumerate_disks(include_loop=True)
        current = next((d for d in disks if d.path == self.spec.disk_path), None)
        if current is None:
            raise DiskStreamError(tr("Исходное устройство {0} больше не обнаружено.", self.spec.disk_path))
        selected = _snapshot_disk(self.spec)
        verify_device_identity(selected, current)
        start = self.spec.start_lba
        sectors = self.spec.end_lba_inclusive - start + 1
        byte_start = start * self.spec.sector_size
        byte_count = sectors * self.spec.sector_size
        if sectors <= 0 or byte_start + byte_count > self.spec.disk_size_bytes:
            raise DiskStreamError(tr("Выбранный диапазон выходит за пределы исходного диска."))
        if source and (byte_start or byte_count != current.size_bytes or self.spec.clone_gpt):
            raise DiskStreamError(tr("С источника Linux по SSH читается весь диск без изменений GPT."))
        self._total_bytes = byte_count
        self._last_progress_bytes = 0
        if self.spec.storage_kind in {"local", "smb"}:
            directory = Path(self.spec.directory).expanduser().resolve()
            if not directory.is_dir():
                raise DiskStreamError(tr("Каталог назначения не существует: {0}", directory))
            final_path = directory / self.spec.filename
            fd, temp_name = tempfile.mkstemp(prefix=self.spec.filename + ".", suffix=".partial", dir=str(directory))
            os.close(fd)
            temp_path = Path(temp_name)
            try:
                self.log.emit(tr("Читаю {0}: LBA {1}–{2} ({3}).", self.spec.disk_path, start, self.spec.end_lba_inclusive, format_bytes(byte_count)))
                self._read_to_local(final_path, temp_path, byte_count)
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        else:
            remote_final = self._remote_file()
            self.log.emit(tr("Передаю образ по SSH: {0}", remote_final))
            self._read_to_ssh(remote_final, byte_count)
        self.progress.emit(100)
        self.log.emit(tr("Образ создан и поток XZ завершился без ошибок."))

    def _get_image_size_local(self, path: str) -> int:
        size = xz_uncompressed_size(path, xz_command=self._xz_command)
        check = subprocess.run(
            [self._xz_command, "-t", path],
            capture_output=True, text=True, check=False, creationflags=self._creationflags,
        )
        if check.returncode != 0:
            raise DiskStreamError(check.stderr.strip() or tr("XZ-проверка образа не пройдена."))
        return size

    def _get_image_size_remote(self, remote_file: str) -> int:
        command = f"xz --robot --list {remote_shell_path(remote_file)}"
        proc = subprocess.run(
            self._ssh_base() + [command], capture_output=True, text=True, check=False,
            creationflags=self._creationflags,
        )
        if proc.returncode != 0:
            raise DiskStreamError(proc.stderr.strip() or tr("Не удалось получить размер удалённого XZ-образа."))
        for line in proc.stdout.splitlines():
            fields = line.split("\t")
            if fields and fields[0] == "file" and len(fields) >= 5:
                try:
                    result = int(fields[4])
                except ValueError:
                    continue
                if result > 0:
                    return result
        raise DiskStreamError(tr("Удалённый xz не сообщил размер распакованного образа."))

    def _test_remote_image(self, remote_file: str) -> None:
        command = f"xz -t {remote_shell_path(remote_file)}"
        proc = subprocess.run(
            self._ssh_base() + [command], capture_output=True, text=True, check=False,
            creationflags=self._creationflags,
        )
        if proc.returncode != 0:
            raise DiskStreamError(proc.stderr.strip() or tr("Удалённый XZ-образ не прошёл проверку целостности."))

    def _write(self) -> None:
        p_ssh = None
        source_path = ""
        if self.spec.storage_kind in {"local", "smb"}:
            source_path = str((Path(self.spec.directory).expanduser() / self.spec.filename).resolve())
            if not Path(source_path).is_file():
                raise DiskStreamError(tr("Файл образа не найден: {0}", source_path))
            self.log.emit(tr("Проверяю целостность XZ-образа…"))
            image_bytes = self._get_image_size_local(source_path)
        else:
            remote_file = self._remote_file()
            self.log.emit(tr("Читаю метаданные удалённого образа…"))
            image_bytes = self._get_image_size_remote(remote_file)
            self.log.emit(tr("Проверяю целостность удалённого XZ-образа…"))
            self._test_remote_image(remote_file)

        current = next((d for d in enumerate_disks(include_loop=True) if d.path == self.spec.disk_path), None)
        if current is None:
            raise DiskStreamError(tr("Целевое устройство {0} больше не обнаружено.", self.spec.disk_path))
        selected = _snapshot_disk(self.spec)
        verify_device_identity(selected, current)
        check_write_target(current, self.spec.start_lba, image_bytes)
        if image_bytes % self.spec.sector_size:
            raise DiskStreamError(tr("Размер образа не кратен логическому размеру сектора."))

        # Только после всех локальных проверок открываем поток распаковки/SSH.
        if self.spec.storage_kind in {"local", "smb"}:
            p_xz = subprocess.Popen(
                [self._xz_command, "-d", "-c", source_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                creationflags=self._creationflags,
            )
            source = p_xz.stdout
        else:
            remote_file = self._remote_file()
            p_ssh = subprocess.Popen(
                self._ssh_base() + [f"cat -- {remote_shell_path(remote_file)}"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                creationflags=self._creationflags,
            )
            assert p_ssh.stdout is not None
            p_xz = subprocess.Popen(
                [self._xz_command, "-d", "-c"],
                stdin=p_ssh.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                creationflags=self._creationflags,
            )
            p_ssh.stdout.close()
            source = p_xz.stdout

        self._total_bytes = image_bytes
        self._last_progress_bytes = 0
        self.log.emit(
            tr("Записываю {0} в {1}, начальный LBA {2}.", format_bytes(image_bytes), self.spec.disk_path, self.spec.start_lba)
        )
        self._register(*(p for p in (p_xz, p_ssh) if p is not None))
        try:
            assert source is not None
            self.privileged.write_stream(
                self._privileged_request("write", image_bytes),
                source,
                image_bytes,
                self._cancel,
                self._progress_callback,
            )
        except Exception:
            for proc in (p_xz, p_ssh):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
            raise
        finally:
            if source is not None and not source.closed:
                source.close()

        self._wait_process(p_xz, tr("Распаковка XZ"))
        if p_ssh is not None:
            self._wait_process(p_ssh, tr("SSH-чтение"))
        if self._cancel.is_set():
            raise DiskStreamError(tr("Запись отменена. Целевой диск содержит частично записанный образ."))
        if os.name != "nt":
            subprocess.run([resolve_command("sync") or "sync"], check=False)
            self.log.emit(tr("Запись завершена. Буферы сброшены командой sync."))
        else:
            self.log.emit(tr("Запись завершена. DD закрыл устройство, буферы сброшены через FlushFileBuffers."))
        self.progress.emit(100)

    def run(self) -> None:
        try:
            if self.spec.linux_source is not None and self.spec.direction != "read":
                raise DiskStreamError(tr("Источник Linux по SSH доступен только для чтения."))
            if self.spec.linux_source is None and not self.privileged.ready:
                auth_name = "UAC" if os.name == "nt" else "Polkit"
                raise DiskStreamError(self.privileged.error or tr("Нет активной {0}-авторизации. Перезапроси права.", auth_name))
            if self.spec.direction == "read":
                self._read()
            elif self.spec.direction == "write":
                self._write()
            else:
                raise DiskStreamError(tr("Неизвестный режим: {0}", self.spec.direction))
            self.success = True
            self.message = tr("Операция успешно завершена.")
        except Exception as exc:
            self.success = False
            self.message = str(exc)
        finally:
            self._clear_processes()


def _snapshot_disk(spec: OperationSpec):
    from .core import Disk

    return Disk(
        path=spec.disk_path,
        name=Path(spec.disk_path).name,
        size_bytes=spec.disk_size_bytes,
        logical_sector_size=spec.sector_size,
        physical_sector_size=spec.sector_size,
        major_minor=spec.disk_major_minor,
        serial=spec.disk_serial,
        wwn=spec.disk_wwn,
    )
