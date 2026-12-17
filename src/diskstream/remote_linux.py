"""Read a Linux block device over SSH without installing software on the source."""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass

from .core import LINUX_DISK_COLUMNS, Disk, DiskStreamError, parse_linux_disks, resolve_command, ssh_target


@dataclass(frozen=True)
class LinuxSSHSource:
    host: str
    user: str = ""
    port: int = 22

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

    def disks(self) -> list[Disk]:
        variants = (
            LINUX_DISK_COLUMNS,
            LINUX_DISK_COLUMNS.replace("MOUNTPOINTS", "MOUNTPOINT").replace(",WWN", "").replace(",SERIAL", ""),
        )
        for columns in variants:
            proc = subprocess.run(
                self.command(shlex.join(["lsblk", "-b", "-J", "-o", columns])),
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                timeout=15, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                return [
                    disk for disk in parse_linux_disks(proc.stdout)
                    if re.fullmatch(r"/dev/[\w.-]+", disk.path)
                    and not disk.path.endswith(("boot0", "boot1", "rpmb"))
                    and disk.size_bytes % disk.logical_sector_size == 0
                ]
            if proc.returncode == 255:
                break
        detail = proc.stderr.strip()
        raise DiskStreamError(f"Не удалось получить диски с источника {self.target}.\n{detail}".strip())

    def read_command(self, disk_path: str) -> list[str]:
        if not re.fullmatch(r"/dev/[\w.-]+", disk_path):
            raise DiskStreamError("Ожидался путь к блочному диску на источнике.")
        script = (
            'test -b "$1" || exit 1; '
            'if test -r "$1"; then exec dd if="$1" bs=1048576; fi; '
            'exec sudo -n dd if="$1" bs=1048576'
        )
        return self.command(shlex.join(["sh", "-c", script, "diskstream-read", disk_path]))
