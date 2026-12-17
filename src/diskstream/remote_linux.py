"""Read a Linux block device over SSH without installing software on the source."""

from __future__ import annotations

import base64
import getpass
import hashlib
import re
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

import paramiko

from .core import LINUX_DISK_COLUMNS, Disk, DiskStreamError, parse_linux_disks, resolve_command, ssh_target


class UnknownHostKeyError(DiskStreamError):
    """The server key is not in known_hosts yet, so the user must confirm it."""

    def __init__(self, host: str, key):
        self.host = host
        self.key_type = key.get_name()
        self.key_base64 = key.get_base64()
        digest = hashlib.sha256(key.asbytes()).digest()
        self.fingerprint = "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
        super().__init__(f"Ключ хоста {host} не найден в known_hosts.")


class _RejectUnknownHostKey(paramiko.MissingHostKeyPolicy):
    def __init__(self, host: str):
        self.host = host

    def missing_host_key(self, client, hostname, key):
        raise UnknownHostKeyError(self.host, key)


def _source_transport(sock, **options) -> paramiko.Transport:
    transport = paramiko.Transport(sock, **options)
    security = transport.get_security_options()
    # Prefer authenticated encryption; keep the other ciphers for older SSH servers.
    # On RK3399, AES-CTR with a separate MAC failed during streaming/rekeying.
    security.ciphers = tuple(sorted(security.ciphers, key=lambda cipher: "-gcm@" not in cipher))
    return transport


@dataclass(frozen=True)
class LinuxSSHSource:
    host: str
    user: str = ""
    port: int = 22
    password: str = field(default="", repr=False)

    @property
    def target(self) -> str:
        # A leading dash must never become an OpenSSH option.
        if self.user.strip().startswith("-"):
            raise DiskStreamError("Некорректное имя SSH-пользователя.")
        return ssh_target(self.host, self.user)

    def command(self, remote_command: str) -> list[str]:
        ssh = resolve_command("ssh")
        if not ssh:
            raise DiskStreamError("Не найден системный SSH-клиент OpenSSH.")
        if not 1 <= self.port <= 65535:
            raise DiskStreamError("Некорректный порт SSH.")
        return [
            ssh, "-T", "-p", str(self.port),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
            "--", self.target, remote_command,
        ]

    def disks(self, client=None) -> list[Disk]:
        variants = (
            LINUX_DISK_COLUMNS,
            LINUX_DISK_COLUMNS.replace("MOUNTPOINTS", "MOUNTPOINT").replace(",WWN", "").replace(",SERIAL", ""),
        )
        if self.password:
            owned = client is None
            client = client or self.connect()
            try:
                detail = ""
                for columns in variants:
                    command = shlex.join(["lsblk", "-b", "-J", "-o", columns])
                    try:
                        payload = bytearray()
                        for chunk in self._password_command(client, command, Event(), 15):
                            payload.extend(chunk)
                            if len(payload) > 16 * 1024 * 1024:
                                raise DiskStreamError("Список дисков по SSH слишком большой.")
                        return self._parse_disks(payload.decode("utf-8", errors="replace"))
                    except RemoteCommandError as error:
                        detail = str(error)
                raise DiskStreamError(
                    f"Не удалось получить диски с источника {self.target}.\n{detail}".strip()
                )
            finally:
                if owned:
                    client.close()
        for columns in variants:
            command = shlex.join(["lsblk", "-b", "-J", "-o", columns])
            proc = subprocess.run(
                self.command(command),
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                timeout=15, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                return self._parse_disks(proc.stdout)
            detail = proc.stderr.strip()
            if proc.returncode == 255:
                break
        raise DiskStreamError(f"Не удалось получить диски с источника {self.target}.\n{detail}".strip())

    @staticmethod
    def _parse_disks(payload: str) -> list[Disk]:
        return [
            disk for disk in parse_linux_disks(payload)
            if re.fullmatch(r"/dev/[\w.-]+", disk.path)
            and not disk.path.endswith(("boot0", "boot1", "rpmb"))
            and disk.size_bytes % disk.logical_sector_size == 0
        ]

    @staticmethod
    def freeze_read_script() -> str:
        """Root script: freeze writable filesystems, stream the disk, then thaw."""
        return (
            'disk=$1; '
            'test -b "$disk" || { echo "Не найдено блочное устройство $disk." >&2; exit 1; }; '
            'fz=$(command -v fsfreeze) || { echo "fsfreeze не найден (пакет util-linux)." >&2; exit 1; }; '
            'frozen=""; '
            'unfreeze_all() { for t in $frozen; do "$fz" --unfreeze "$t" 2>/dev/null; done; frozen=""; }; '
            'trap unfreeze_all EXIT HUP INT TERM; '
            'mounts=$(findmnt -rn -o MAJ:MIN,TARGET,FSTYPE,OPTIONS); '
            'seen=""; old_ifs=$IFS; IFS="\n"; '
            'for line in $mounts; do '
            'IFS=" "; set -- $line; '
            'device=$1; target=$2; fstype=$3; opts=${4:-}; '
            'case ",$opts," in *",ro,"*) continue;; esac; '
            'case "$fstype" in ext2|ext3|ext4|btrfs|xfs|f2fs) ;; *) continue;; esac; '
            'case " $seen " in *" $device "*) continue;; esac; '
            'if "$fz" --freeze "$target" 2>/dev/null; then '
            'frozen="$target $frozen"; seen="$seen $device"; '
            'else echo "Пропущена заморозка $target ($fstype); чтение продолжится." >&2; fi; '
            'done; '
            'IFS=$old_ifs; '
            'dd if="$disk" bs=1048576; rc=$?; '
            'unfreeze_all; trap - EXIT HUP INT TERM; exit $rc'
        )

    @staticmethod
    def disk_read_script(disk_path: str, *, sudo_password: bool = False) -> str:
        return LinuxSSHSource._disk_read_parts(disk_path, sudo_password=sudo_password)[0]

    @staticmethod
    def _disk_read_parts(disk_path: str, *, sudo_password: bool = False, freeze: bool = False) -> tuple[str, str]:
        if not re.fullmatch(r"/dev/[\w.-]+", disk_path):
            raise DiskStreamError("Ожидался путь к блочному диску на источнике.")
        if freeze:
            inner = LinuxSSHSource.freeze_read_script()
            script = 'test -b "$1" || exit 1; '
            script += 'command -v sudo >/dev/null 2>&1 || { echo "Для заморозки ФС нужен sudo." >&2; exit 1; }; '
            if sudo_password:
                # The SSH password is read from stdin so it never appears in remote argv.
                script += (
                    'IFS= read -r pw || exit 1; '
                    'printf \'%s\\n\' "$pw" | sudo -S -p \'\' sh -c "$2" diskstream-inner "$1"'
                )
            else:
                script += (
                    'if sudo -n true 2>/dev/null; then '
                    'exec sudo -n sh -c "$2" diskstream-inner "$1"; fi; '
                    'echo "Для заморозки ФС нужен sudo без пароля или пароль SSH." >&2; exit 1'
                )
            return script, inner
        script = 'test -b "$1" || exit 1; '
        script += 'if test -r "$1"; then exec dd if="$1" bs=1048576; fi; '
        script += 'command -v sudo >/dev/null 2>&1 || { echo "Нет прав на чтение $1 и не найден sudo." >&2; exit 1; }; '
        script += 'if sudo -n true 2>/dev/null; then exec sudo -n dd if="$1" bs=1048576; fi; '
        if sudo_password:
            # The SSH password is read from stdin so it never appears in remote argv.
            script += 'IFS= read -r pw || exit 1; printf \'%s\\n\' "$pw" | sudo -S -p \'\' dd if="$1" bs=1048576'
        else:
            script += 'echo "Нет прав на чтение $1; нужен sudo без пароля." >&2; exit 1'
        return script, ""

    @classmethod
    def disk_read_shell(cls, disk_path: str, *, sudo_password: bool = False, freeze: bool = False) -> str:
        script, inner = cls._disk_read_parts(disk_path, sudo_password=sudo_password, freeze=freeze)
        arguments = ["sh", "-c", script, "diskstream-read", disk_path]
        if inner:
            arguments.append(inner)
        return shlex.join(arguments)

    def read_command(self, disk_path: str, *, freeze: bool = False) -> list[str]:
        return self.command(self.disk_read_shell(disk_path, freeze=freeze))

    def connect(self) -> paramiko.SSHClient:
        if not 1 <= self.port <= 65535:
            raise DiskStreamError("Некорректный порт SSH.")
        target = self.target
        host = self.host.strip()
        if "@" in host:
            raise DiskStreamError("Для входа по паролю укажите имя пользователя в отдельном поле.")
        host = host.removeprefix("[").removesuffix("]")
        known_host = host if self.port == 22 else f"[{host}]:{self.port}"
        client = paramiko.SSHClient()
        try:
            for name in ("known_hosts2", "known_hosts"):
                local_hosts = Path.home() / ".ssh" / name
                if local_hosts.is_file():
                    client.load_host_keys(str(local_hosts))
            client.set_missing_host_key_policy(_RejectUnknownHostKey(known_host))
            client.connect(
                host, port=self.port, username=self.user.strip() or getpass.getuser(),
                password=self.password, look_for_keys=False, allow_agent=False,
                timeout=8, banner_timeout=8, auth_timeout=8, channel_timeout=8,
                transport_factory=_source_transport,
            )
            transport = client.get_transport()
            if transport is not None:
                # Keep a long disk read alive through NAT/idle timeouts.
                transport.set_keepalive(10)
            return client
        except paramiko.BadHostKeyException as error:
            client.close()
            raise DiskStreamError(f"Ключ SSH-хоста {known_host} изменился. Пароль не отправлен.") from error
        except (OSError, paramiko.SSHException) as error:
            client.close()
            raise DiskStreamError(f"SSH {target}: {error}") from error
        except Exception:
            client.close()
            raise

    def remember_host_key(self, error: UnknownHostKeyError) -> None:
        """Append a confirmed key to the user's OpenSSH known_hosts file."""
        directory = Path.home() / ".ssh"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "known_hosts"
        line = f"{error.host} {error.key_type} {error.key_base64}\n"
        try:
            existing = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            existing = ""
        if line.strip() not in existing.splitlines():
            path.touch(mode=0o600, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)

    def password_stream(
        self, command: str, cancel: Event, *, idle_timeout: int = 60, stdin_secret: str = "",
        client: paramiko.SSHClient | None = None,
    ):
        if client is not None:
            yield from self._password_command(client, command, cancel, idle_timeout, stdin_secret)
            return
        owned = self.connect()
        try:
            yield from self._password_command(owned, command, cancel, idle_timeout, stdin_secret)
        finally:
            owned.close()

    def _password_command(self, client, command: str, cancel: Event, idle_timeout: int, stdin_secret: str = ""):
        transport = client.get_transport()
        try:
            with transport.open_session(timeout=8) as channel:
                channel.settimeout(8)
                channel.exec_command(command)
                if stdin_secret:
                    channel.sendall(stdin_secret + "\n")
                channel.shutdown_write()
                yield from _channel_output(channel, cancel, idle_timeout)
        except RemoteChannelClosed as error:
            cause = transport.get_exception()
            if cause is not None:
                reason = type(cause).__name__
                if str(cause).strip():
                    reason += f": {cause}"
                raise RemoteChannelClosed(f"{error}\nПричина SSH: {reason}") from cause
            raise
        except (OSError, paramiko.SSHException) as error:
            raise DiskStreamError(f"SSH {self.target}: {error}") from error


class RemoteCommandError(DiskStreamError):
    pass


class RemoteChannelClosed(DiskStreamError):
    pass


def _channel_output(channel, cancel: Event, idle_timeout: int):
    errors = bytearray()
    received = 0
    last_output = time.monotonic()
    while True:
        if cancel.is_set():
            raise DiskStreamError("Чтение отменено.")
        if channel.recv_stderr_ready():
            message = channel.recv_stderr(16384)
            errors.extend(message[:max(0, 16384 - len(errors))])
        if channel.recv_ready():
            chunk = channel.recv(1024 * 1024)
            if chunk:
                received += len(chunk)
                yield chunk
                last_output = time.monotonic()
                continue
        if channel.exit_status_ready() and (channel.eof_received or channel.closed):
            if not channel.recv_stderr_ready() and not channel.recv_ready():
                break
            continue
        if time.monotonic() - last_output > idle_timeout:
            raise DiskStreamError("Истекло время ожидания данных по SSH.")
        cancel.wait(0.03)
    status = channel.recv_exit_status()
    detail = errors.decode("utf-8", errors="replace").strip()
    if status == -1:
        message = (
            "SSH-соединение с источником разорвано: удалённая команда не сообщила код завершения.\n"
            f"Получено по SSH до разрыва: {received} байт."
        )
        if detail:
            message += f"\n{detail}"
        raise RemoteChannelClosed(message)
    if status:
        if "Sorry, try again" in detail or "incorrect password" in detail.lower():
            raise RemoteCommandError(
                "Пароль sudo не подошёл: чтение диска требует прав root. "
                "Укажите пароль sudo или настройте sudo без пароля."
            )
        if detail:
            raise RemoteCommandError(f"{detail}\nКод возврата удалённой команды: {status}")
        raise RemoteCommandError(f"Команда по SSH завершилась с кодом {status}.")
