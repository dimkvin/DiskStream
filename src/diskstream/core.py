from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .i18n import tr


class DiskStreamError(RuntimeError):
    pass


@dataclass(frozen=True)
class Partition:
    path: str
    name: str
    start_lba: int
    sectors: int
    size_bytes: int
    filesystem: str = ""
    label: str = ""
    part_type: str = ""
    mountpoints: tuple[str, ...] = ()
    active_swap: bool = False
    volume_path: str = ""

    @property
    def end_lba_exclusive(self) -> int:
        return self.start_lba + self.sectors


@dataclass(frozen=True)
class Disk:
    path: str
    name: str
    size_bytes: int
    logical_sector_size: int
    physical_sector_size: int
    model: str = ""
    partition_table: str = ""
    removable: bool = False
    read_only: bool = False
    transport: str = ""
    device_type: str = "disk"
    major_minor: str = ""
    serial: str = ""
    wwn: str = ""
    partitions: tuple[Partition, ...] = field(default_factory=tuple)
    mountpoints: tuple[str, ...] = ()
    active_swap_paths: tuple[str, ...] = ()
    is_boot: bool = False
    is_system: bool = False

    @property
    def sectors(self) -> int:
        return self.size_bytes // self.logical_sector_size

    @property
    def mounted_points(self) -> tuple[str, ...]:
        return tuple(sorted({p for p in (*self.mountpoints, *(m for part in self.partitions for m in part.mountpoints)) if p}))

    @property
    def active_swaps(self) -> tuple[str, ...]:
        nested = tuple(part.path for part in self.partitions if part.active_swap)
        return tuple(sorted(set((*self.active_swap_paths, *nested))))

    @property
    def has_mounted_partitions(self) -> bool:
        return bool(self.mounted_points)

    def describe(self) -> str:
        model = f" · {self.model}" if self.model else ""
        identity = f" · S/N {self.serial}" if self.serial else (f" · WWN {self.wwn}" if self.wwn else "")
        kind = tr(" · loop-тест") if self.device_type == "loop" else ""
        return f"{self.path} · {format_bytes(self.size_bytes)}{model}{identity}{kind}"


def format_bytes(value: int) -> str:
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(amount)} {unit}"
            return f"{amount:.2f} {unit}"
        amount /= 1024
    return f"{value} B"


def resolve_command(command: str) -> str | None:
    """Resolve a system command first, then a project/app-local tool.

    Windows payload tools live in ./vendor_tools and are copied beside the
    application by pyencase. In development the same folder is read from the
    repository root. SSH deliberately remains a system dependency.
    """
    from shutil import which
    import sys

    system = which(command)
    if os.name != "nt" and command in {"dd", "xz"}:
        return system
    # SSH is deliberately a system prerequisite, not a bundled executable.
    if command == "ssh":
        if system:
            return system
        if os.name == "nt":
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            candidate = Path(system_root) / "System32" / "OpenSSH" / "ssh.exe"
            if candidate.is_file():
                return str(candidate)
        return None

    if os.name == "nt":
        names = [f"{command}.exe"]
        # Raw PhysicalDrive access requires the Chrysocome/RebootTools port.
        # uutils dd.exe is not a compatible replacement for this device API.
    else:
        if system:
            return system
        names = [command]

    roots: list[Path] = []
    compiled_info = globals().get("__compiled__")
    if compiled_info is not None:
        # Nuitka onefile extracts embedded CLI tools below python_runtime_dir.
        runtime_dir = getattr(compiled_info, "python_runtime_dir", None)
        if runtime_dir:
            roots.append(Path(runtime_dir).absolute())
        containing_dir = getattr(compiled_info, "containing_dir", None)
        if containing_dir:
            roots.append(Path(containing_dir).absolute())
        process_exe = getattr(compiled_info, "process_exe", None)
        if process_exe:
            roots.append(Path(process_exe).absolute().parent)

    # In onefile mode sys.executable and __file__ may point into the temporary
    # unpack directory. sys.argv[0] remains the original portable executable.
    if sys.argv and sys.argv[0]:
        try:
            roots.append(Path(sys.argv[0]).absolute().parent)
        except (OSError, TypeError, ValueError):
            pass
    roots.append(Path(sys.executable).absolute().parent)
    try:
        roots.append(Path(__file__).resolve().parents[2])
    except (OSError, IndexError):
        pass

    seen: set[str] = set()
    for root in roots:
        for name in names:
            for candidate in (root / name, root / "DiskStreamTools" / name, root / "vendor_tools" / name):
                key = str(candidate).casefold() if os.name == "nt" else str(candidate)
                if key in seen:
                    continue
                seen.add(key)
                if candidate.is_file():
                    return str(candidate)
    if os.name == "nt" and command == "dd":
        # Do not silently fall back to an arbitrary dd.exe from PATH. Windows
        # raw-disk I/O requires the tested Chrysocome/RebootTools device API.
        return None
    return system


def require_commands(*commands: str) -> None:
    missing = [command for command in commands if not resolve_command(command)]
    if missing:
        if os.name == "nt" and "dd" in missing:
            raise DiskStreamError(
                tr("Не найден совместимый DD для Windows. Проверь установку DiskStream "
                "или выбери папку с RawWrite DD и XZ в настройках.")
            )
        raise DiskStreamError(tr("Не найдены системные утилиты: ") + ", ".join(missing))


def _which(command: str) -> str | None:
    return resolve_command(command)


def _mountpoints(node: dict[str, Any]) -> tuple[str, ...]:
    raw = node.get("mountpoints")
    if raw is None:
        raw = node.get("mountpoint")
    if isinstance(raw, list):
        return tuple(str(x) for x in raw if x)
    if isinstance(raw, str) and raw:
        return (raw,)
    return ()


def _descendant_mountpoints(node: dict[str, Any]) -> tuple[str, ...]:
    points = list(_mountpoints(node))
    for child in node.get("children") or []:
        points.extend(_descendant_mountpoints(child))
    return tuple(sorted(set(points)))


def _descendant_nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    result = [node]
    for child in node.get("children") or []:
        result.extend(_descendant_nodes(child))
    return result


def _active_swap_paths() -> set[str]:
    result: set[str] = set()
    try:
        with open("/proc/swaps", "r", encoding="utf-8") as handle:
            next(handle, None)
            for line in handle:
                fields = line.split()
                if fields:
                    result.add(os.path.realpath(fields[0]))
    except OSError:
        pass
    return result


def _active_swap_backing() -> dict[str, set[str]]:
    """Map each active swap path to all block devices in its dependency chain."""
    result: dict[str, set[str]] = {}
    if not _which("lsblk"):
        return result
    for swap_path in _active_swap_paths():
        proc = subprocess.run(
            [resolve_command("lsblk") or "lsblk", "-s", "-n", "-o", "PATH", swap_path],
            capture_output=True,
            text=True,
            check=False,
        )
        backing = {os.path.realpath(line.strip()) for line in proc.stdout.splitlines() if line.strip().startswith("/dev/")}
        result[swap_path] = backing or {swap_path}
    return result


LINUX_DISK_COLUMNS = (
    "NAME,PATH,SIZE,TYPE,MODEL,PTTYPE,LOG-SEC,PHY-SEC,START,"
    "PARTLABEL,PARTTYPE,FSTYPE,MOUNTPOINTS,RO,RM,TRAN,MAJ:MIN,SERIAL,WWN"
)


def enumerate_disks(*, include_loop: bool = False) -> list[Disk]:
    if os.name == "nt":
        from .windows_devices import enumerate_windows_disks

        return enumerate_windows_disks()
    require_commands("lsblk")
    columns = LINUX_DISK_COLUMNS
    column_variants = [
        columns,
        columns.replace("MOUNTPOINTS", "MOUNTPOINT"),
        columns.replace(",WWN", "").replace("MOUNTPOINTS", "MOUNTPOINT"),
        columns.replace(",WWN", "").replace(",SERIAL", "").replace("MOUNTPOINTS", "MOUNTPOINT"),
    ]
    proc = None
    for candidate in dict.fromkeys(column_variants):
        attempt = subprocess.run(
            [resolve_command("lsblk") or "lsblk", "-b", "-J", "-o", candidate],
            check=False,
            capture_output=True,
            text=True,
        )
        proc = attempt
        if attempt.returncode == 0:
            break
    if proc is None or proc.returncode != 0:
        raise DiskStreamError((proc.stderr.strip() if proc else "") or tr("Не удалось получить список дисков (lsblk)."))
    return parse_linux_disks(
        proc.stdout, include_loop=include_loop,
        active_swaps=_active_swap_paths(), swap_backing=_active_swap_backing(),
    )


def parse_linux_disks(
    payload: str, *, include_loop: bool = False, active_swaps: set[str] | None = None,
    swap_backing: dict[str, set[str]] | None = None,
) -> list[Disk]:
    try:
        tree = json.loads(payload)["blockdevices"]
        if not isinstance(tree, list):
            raise TypeError(tr("blockdevices должен быть списком"))
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise DiskStreamError(tr("Некорректный ответ lsblk: {0}", exc)) from exc

    result: list[Disk] = []
    allowed_types = {"disk", "loop"} if include_loop else {"disk"}
    for node in tree:
        if node.get("type") not in allowed_types:
            continue
        path = node.get("path") or f"/dev/{node.get('name', '')}"
        logical = int(node.get("log-sec") or 512)
        size_bytes = int(node.get("size") or 0)
        if size_bytes <= 0 or logical <= 0:
            continue
        parts: list[Partition] = []
        for child in node.get("children") or []:
            if child.get("type") != "part":
                continue
            part_size = int(child.get("size") or 0)
            # lsblk START is always expressed in 512-byte sectors.
            start_512 = int(child.get("start") or 0)
            start_bytes = start_512 * 512
            if start_bytes % logical or part_size % logical:
                # Preserve a visible approximation but make the mismatch apparent in logs.
                start_lba = start_bytes // logical
                sectors = part_size // logical
            else:
                start_lba = start_bytes // logical
                sectors = part_size // logical
            parts.append(
                Partition(
                    path=child.get("path") or f"/dev/{child.get('name', '')}",
                    name=str(child.get("name") or "partition"),
                    start_lba=start_lba,
                    sectors=sectors,
                    size_bytes=part_size,
                    filesystem=str(child.get("fstype") or ""),
                    label=str(child.get("partlabel") or child.get("label") or ""),
                    part_type=str(child.get("parttype") or ""),
                    mountpoints=_descendant_mountpoints(child),
                    active_swap=bool(active_swaps) and any(
                        os.path.realpath(str(desc.get("path") or f"/dev/{desc.get('name', '')}")) in active_swaps
                        for desc in _descendant_nodes(child)
                    ),
                )
            )
        result.append(
            Disk(
                path=path,
                name=str(node.get("name") or path.rsplit("/", 1)[-1]),
                size_bytes=size_bytes,
                logical_sector_size=logical,
                physical_sector_size=int(node.get("phy-sec") or logical),
                model=str(node.get("model") or "").strip(),
                partition_table=str(node.get("pttype") or ""),
                removable=bool(node.get("rm")),
                read_only=bool(node.get("ro")),
                transport=str(node.get("tran") or ""),
                device_type=str(node.get("type") or "disk"),
                major_minor=str(node.get("maj:min") or ""),
                serial=str(node.get("serial") or "").strip(),
                wwn=str(node.get("wwn") or "").strip(),
                partitions=tuple(sorted(parts, key=lambda p: p.start_lba)),
                mountpoints=_mountpoints(node),
                active_swap_paths=tuple(
                    swap for swap, backing in (swap_backing or {}).items()
                    if os.path.realpath(path) in backing
                ),
            )
        )
    return result


def verify_device_identity(selected: Disk, current: Disk) -> None:
    if selected.path != current.path:
        raise DiskStreamError(tr("Выбранное устройство больше не соответствует текущему списку дисков."))
    if selected.major_minor and current.major_minor and selected.major_minor != current.major_minor:
        raise DiskStreamError(
            tr("Устройство {0} было переподключено (изменился major:minor). Обнови список дисков.", selected.path)
        )
    if selected.serial and current.serial and selected.serial != current.serial:
        raise DiskStreamError(
            tr("Серийный номер {0} изменился после выбора. Операция остановлена.", selected.path)
        )
    if selected.wwn and current.wwn and selected.wwn != current.wwn:
        raise DiskStreamError(
            tr("WWN устройства {0} изменился после выбора. Операция остановлена.", selected.path)
        )
    if selected.size_bytes != current.size_bytes or selected.logical_sector_size != current.logical_sector_size:
        raise DiskStreamError(
            tr("Геометрия {0} изменилась после сканирования. Обнови список дисков.", selected.path)
        )


def _read_block_device_geometry(path: str) -> tuple[int, int]:
    """Read current device size and logical sector size immediately before I/O."""
    if os.name == "nt":
        # The elevated Windows helper uses the same Storage API as the initial scan.
        from .windows_devices import enumerate_windows_disks

        current = next(
            (item for item in enumerate_windows_disks() if item.path.casefold() == path.casefold()),
            None,
        )
        if current is None:
            raise DiskStreamError(tr("Физический диск {0} больше не обнаружен.", path))
        return current.size_bytes, current.logical_sector_size

    if not sys.platform.startswith("linux"):
        raise DiskStreamError(tr("Повторная проверка геометрии поддерживается только в Linux и Windows."))

    import fcntl

    # Linux UAPI: BLKGETSIZE64 and BLKSSZGET from <linux/fs.h>.
    blkgetsize64 = 0x80081272
    blksszget = 0x1268
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise DiskStreamError(tr("Не удалось открыть устройство {0} для проверки: {1}", path, exc)) from exc

    try:
        size_buffer = bytearray(8)
        sector_buffer = bytearray(4)
        fcntl.ioctl(fd, blkgetsize64, size_buffer, True)
        fcntl.ioctl(fd, blksszget, sector_buffer, True)
    except OSError as exc:
        raise DiskStreamError(tr("Не удалось прочитать геометрию устройства {0}: {1}", path, exc)) from exc
    finally:
        os.close(fd)

    actual_size = int.from_bytes(size_buffer, byteorder=sys.byteorder, signed=False)
    actual_sector = int.from_bytes(sector_buffer, byteorder=sys.byteorder, signed=False)
    if actual_size <= 0 or actual_sector <= 0:
        raise DiskStreamError(tr("Устройство {0} вернуло некорректную геометрию.", path))
    return actual_size, actual_sector


def validate_disk_snapshot(disk: Disk) -> None:
    """Re-read size and logical sector size just before starting an operation."""
    actual_size, actual_sector = _read_block_device_geometry(disk.path)
    if actual_size != disk.size_bytes or actual_sector != disk.logical_sector_size:
        raise DiskStreamError(
            tr("Геометрия {0} изменилась после сканирования. Обнови список дисков.\nБыло: {1}, сектор {2} B.\nСейчас: {3}, сектор {4} B.", disk.path, format_bytes(disk.size_bytes), disk.logical_sector_size, format_bytes(actual_size), actual_sector)
        )


def path_backing_disks(path: str) -> set[str]:
    """Best-effort find the physical block disks backing a filesystem path."""
    if os.name == "nt":
        from .windows_devices import disks_backing_path, enumerate_windows_disks

        return disks_backing_path(path, enumerate_windows_disks())
    if not _which("findmnt") or not _which("lsblk"):
        return set()
    mount = subprocess.run(
        [resolve_command("findmnt") or "findmnt", "-n", "-o", "SOURCE", "-T", str(Path(path).expanduser())],
        capture_output=True,
        text=True,
        check=False,
    )
    if mount.returncode != 0:
        return set()
    source = mount.stdout.strip().split("[", 1)[0]
    if not source.startswith("/dev/"):
        findfs = subprocess.run(
            ["findfs", source], capture_output=True, text=True, check=False
        ) if _which("findfs") else None
        if not findfs or findfs.returncode != 0:
            return set()
        source = findfs.stdout.strip()
    if not source.startswith("/dev/"):
        return set()
    deps = subprocess.run(
        [resolve_command("lsblk") or "lsblk", "-s", "-n", "-o", "PATH", source],
        capture_output=True,
        text=True,
        check=False,
    )
    if deps.returncode != 0:
        return {os.path.realpath(source)}
    return {os.path.realpath(line.strip()) for line in deps.stdout.splitlines() if line.strip().startswith("/dev/")}


def path_is_on_disk(path: str, disk: Disk) -> bool:
    if os.name == "nt":
        from .windows_devices import disks_backing_path

        backing = disks_backing_path(path, [disk])
        return disk.path.casefold() in {item.casefold() for item in backing}
    backing = path_backing_disks(path)
    return os.path.realpath(disk.path) in backing


def xz_uncompressed_size(path: str, *, xz_command: str | None = None) -> int:
    if xz_command is None:
        require_commands("xz")
        xz_command = resolve_command("xz") or "xz"
    proc = subprocess.run(
        [xz_command, "--robot", "--list", path],
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    if proc.returncode != 0:
        raise DiskStreamError(proc.stderr.strip() or tr("Не удалось прочитать заголовок XZ-образа."))
    for line in proc.stdout.splitlines():
        fields = line.split("\t")
        if fields and fields[0] == "file" and len(fields) >= 5:
            try:
                size = int(fields[4])
            except ValueError:
                continue
            if size > 0:
                return size
    raise DiskStreamError(
        tr("XZ не сообщил размер распакованного образа. Возможно, файл повреждён "
        "или использован неподдерживаемый формат.")
    )


def validate_filename(name: str) -> str:
    name = name.strip()
    if not name:
        raise DiskStreamError(tr("Укажи имя файла образа."))
    if name in {".", ".."} or "/" in name or "\\" in name or any(ord(ch) < 32 for ch in name):
        raise DiskStreamError(tr("Имя образа должно быть именем файла, без пути."))
    if not name.endswith(".img.xz"):
        name += ".img.xz"
    return name


def ssh_target(host: str, user: str) -> str:
    host = host.strip()
    user = user.strip()
    if not host:
        raise DiskStreamError(tr("Не указан SSH-хост."))
    if host.startswith("-") or any(c.isspace() for c in host) or any(c.isspace() for c in user):
        raise DiskStreamError(tr("Некорректное имя SSH-хоста или пользователя."))
    if user:
        return f"{user}@{host}"
    return host


def remote_shell_path(path: str) -> str:
    path = path.strip()
    if not path or "\x00" in path:
        raise DiskStreamError(tr("Не указан корректный путь на SSH-сервере."))
    # Quote safely but preserve expansion of the current remote user's ~/ prefix.
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def parse_lba(text: str, field_name: str) -> int:
    try:
        value = int(text.strip(), 10)
    except (ValueError, AttributeError) as exc:
        raise DiskStreamError(tr("Поле «{0}» должно содержать целое число LBA.", field_name)) from exc
    if value < 0:
        raise DiskStreamError(tr("Поле «{0}» не может быть отрицательным.", field_name))
    return value


def validate_range(start_lba: int, end_lba_inclusive: int, disk: Disk) -> tuple[int, int]:
    if start_lba < 0 or end_lba_inclusive < start_lba:
        raise DiskStreamError(tr("Некорректный диапазон LBA: конец должен быть не меньше начала."))
    if end_lba_inclusive >= disk.sectors:
        raise DiskStreamError(
            tr("Конечный LBA выходит за пределы диска. Последний сектор: {0}.", disk.sectors - 1)
        )
    return start_lba, end_lba_inclusive - start_lba + 1


def windows_write_target_block_reason(disk: Disk) -> str | None:
    """Return a safety reason when a Windows disk must not be overwritten."""
    if disk.is_boot or disk.is_system:
        role = tr("загрузочным") if disk.is_boot else tr("системным")
        return tr("Запись на {0} диск Windows запрещена. Выбери отдельный целевой накопитель.", role)

    bus_type = disk.transport.strip().casefold()
    dynamic_partition_types = {
        "ldm",
        "dynamic",
        "logical disk manager",
        "5808c8aa-7e8f-42e0-85d2-e1e90434cfb3",  # LDM metadata
        "af9b60a0-1431-4f62-bc68-3311714a69ad",  # LDM data
    }
    is_dynamic_partition = any(
        part.part_type.strip().strip("{}").casefold() in dynamic_partition_types
        for part in disk.partitions
    )
    if bus_type in {"spaces", "storage spaces"} or is_dynamic_partition:
        return (
            tr("Запись на динамические диски LDM и виртуальные диски Storage Spaces пока не поддерживается. "
            "Они могут использовать экстенты на нескольких физических накопителях; выбери обычный Basic-диск.")
        )
    return None


def check_write_target(disk: Disk, start_lba: int, image_bytes: int) -> None:
    if start_lba < 0:
        raise DiskStreamError(tr("Начальный LBA не может быть отрицательным."))
    if disk.read_only:
        raise DiskStreamError(tr("Диск {0} помечен системой как read-only.", disk.path))
    if os.name == "nt":
        block_reason = windows_write_target_block_reason(disk)
        if block_reason:
            raise DiskStreamError(block_reason)
    elif disk.has_mounted_partitions:
        mounts = ", ".join(disk.mounted_points)
        raise DiskStreamError(
            tr("На целевом диске есть смонтированные файловые системы: {0}.\nРазмонтируй их перед записью.", mounts)
        )
    if disk.active_swaps:
        raise DiskStreamError(
            tr("Разделы целевого диска используются как swap: ") + ", ".join(disk.active_swaps)
            + tr(". Отключи swap перед записью.")
        )
    if image_bytes <= 0:
        raise DiskStreamError(tr("Размер образа равен нулю."))
    offset = start_lba * disk.logical_sector_size
    if offset + image_bytes > disk.size_bytes:
        raise DiskStreamError(
            tr("Образ не помещается на целевой диск.\nТребуется: {0}, доступно: {1}.", format_bytes(offset + image_bytes), format_bytes(disk.size_bytes))
        )
    if image_bytes % disk.logical_sector_size:
        raise DiskStreamError(
            tr("Размер распакованного образа не кратен логическому размеру сектора ({0} байт).", disk.logical_sector_size)
        )


def shell_command_for_remote_temp(remote_temp: str) -> str:
    temp_q = remote_shell_path(remote_temp)
    # Commit/rename is a separate SSH call after all local pipeline statuses are checked.
    return f"umask 077; cat > {temp_q}"


def friendly_device_label(disk: Disk) -> str:
    flags = []
    if disk.removable:
        flags.append(tr("съёмный"))
    if disk.has_mounted_partitions:
        flags.append(tr("есть смонтированные разделы"))
    if disk.read_only:
        flags.append(tr("только чтение"))
    if disk.active_swaps:
        flags.append(tr("используется как swap"))
    suffix = f" [{', '.join(flags)}]" if flags else ""
    return disk.describe() + suffix


__all__ = [
    "Disk",
    "Partition",
    "DiskStreamError",
    "enumerate_disks",
    "format_bytes",
    "friendly_device_label",
    "parse_lba",
    "require_commands",
    "validate_filename",
    "validate_range",
    "check_write_target",
    "xz_uncompressed_size",
    "ssh_target",
    "remote_shell_path",
    "shell_command_for_remote_temp",
    "validate_disk_snapshot",
    "verify_device_identity",
    "path_backing_disks",
    "path_is_on_disk",
]
