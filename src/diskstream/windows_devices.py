"""Windows physical-disk discovery and DD command construction.

Disk layout is queried read-only through the built-in Storage PowerShell module.
Raw block I/O is performed only by the elevated Windows helper using bundled
RebootTools/Chrysocome dd.exe.
"""

from __future__ import annotations

import base64
import html
import os
import re
import shutil
import subprocess
from pathlib import Path, PureWindowsPath
from typing import Any

from .core import Disk, DiskStreamError, Partition, resolve_command

_PHYSICAL_DRIVE_RE = re.compile("^" + re.escape(r"\\.\PhysicalDrive") + r"(?P<number>\d+)$", re.IGNORECASE)
_VOLUME_GUID_RE = re.compile(r"^\\\\\?\\Volume\{[^}]+\}\\?$", re.IGNORECASE)
_MAX_DD_BLOCK_SIZE = 1024 * 1024


# WinPE PowerShell урезан: нет ConvertTo-Json, поэтому оба скрипта печатают
# строки с табуляцией и экранированием, а разбирает их Python.
_PS_OUTPUT_HELPERS = r"""
function ConvertTo-DsField($value) {
    if ($null -eq $value) { return '' }
    return ([string]$value).Replace('\', '\\').Replace("`t", '\t').Replace("`r", '\r').Replace("`n", '\n')
}
function Format-DsLine([string]$kind, [object[]]$fields) {
    $parts = @($kind)
    foreach ($field in $fields) { $parts += (ConvertTo-DsField $field) }
    return ($parts -join "`t")
}
function Write-DsDisks($disks) {
    $lines = New-Object System.Collections.ArrayList
    foreach ($disk in @($disks)) {
        [void]$lines.Add((Format-DsLine 'DISK' @(
            $disk.Number, $disk.Size, $disk.LogicalSectorSize, $disk.PhysicalSectorSize,
            $disk.FriendlyName, $disk.SerialNumber, $disk.UniqueId, $disk.BusType,
            $disk.PartitionStyle, $disk.IsReadOnly, $disk.IsOffline, $disk.IsBoot, $disk.IsSystem)))
        foreach ($partition in @($disk.Partitions)) {
            [void]$lines.Add((Format-DsLine 'PART' @(
                $disk.Number, $partition.Number, $partition.Offset, $partition.Size,
                $partition.Type, $partition.GptType, $partition.FileSystem, $partition.Label,
                $partition.VolumePath)))
            foreach ($mount in @($partition.Mountpoints)) {
                if ($mount) {
                    [void]$lines.Add((Format-DsLine 'MNT' @($disk.Number, $partition.Number, $mount)))
                }
            }
        }
    }
    if ($lines.Count -gt 0) {
        [Console]::Out.Write(($lines -join "`n") + "`n")
    }
}
"""

_POWERSHELL_SCRIPT = _PS_OUTPUT_HELPERS + r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$disks = @(Get-Disk | Sort-Object Number | ForEach-Object {
    $disk = $_
    $partitions = @(Get-Partition -DiskNumber $disk.Number -ErrorAction SilentlyContinue | ForEach-Object {
        $partition = $_
        $volume = $null
        try {
            $volume = Get-Volume -Partition $partition -ErrorAction Stop | Select-Object -First 1
        } catch { }
        # Prefer the stable volume-GUID path. AccessPaths also contains folder
        # mount points, which cannot be opened directly as a volume handle.
        $volumePath = @($partition.AccessPaths) | Where-Object {
            [string]$_ -match '^\\\\\?\\Volume\{[^}]+\}\\?$'
        } | Select-Object -First 1
        if (-not $volumePath -and $volume) {
            $volumePath = @($volume.Path) | Where-Object {
                [string]$_ -match '^\\\\\?\\Volume\{[^}]+\}\\?$'
            } | Select-Object -First 1
        }
        $mounts = @()
        if ($partition.DriveLetter) {
            $mounts += ([string]$partition.DriveLetter + ':\')
        }
        foreach ($accessPath in @($partition.AccessPaths)) {
            # Volume GUID paths identify the volume but are not user mount
            # points. Keep only drive letters and mounted-folder paths here.
            if ($accessPath -and [string]$accessPath -notmatch '^\\\\\?\\Volume\{[^}]+\}\\?$') {
                $mounts += [string]$accessPath
            }
        }
        [pscustomobject]@{
            Number = [int]$partition.PartitionNumber
            Offset = [UInt64]$partition.Offset
            Size = [UInt64]$partition.Size
            Type = [string]$partition.Type
            GptType = [string]$partition.GptType
            FileSystem = [string]$volume.FileSystem
            Label = [string]$volume.FileSystemLabel
            VolumePath = [string]$volumePath
            Mountpoints = @($mounts | Select-Object -Unique)
        }
    })
    [pscustomobject]@{
        Number = [int]$disk.Number
        Size = [UInt64]$disk.Size
        LogicalSectorSize = [int]$disk.LogicalSectorSize
        PhysicalSectorSize = [int]$disk.PhysicalSectorSize
        FriendlyName = [string]$disk.FriendlyName
        SerialNumber = [string]$disk.SerialNumber
        UniqueId = [string]$disk.UniqueId
        BusType = [string]$disk.BusType
        PartitionStyle = [string]$disk.PartitionStyle
        IsReadOnly = [bool]$disk.IsReadOnly
        IsOffline = [bool]$disk.IsOffline
        IsBoot = [bool]$disk.IsBoot
        IsSystem = [bool]$disk.IsSystem
        Partitions = $partitions
    }
})
Write-DsDisks $disks
"""

# WinPE содержит WMI-провайдер Storage (классы MSFT_*), но не PowerShell-модуль
# Storage с Get-Disk/Get-Partition/Get-Volume. Поэтому при недоступности cmdlet'ов
# читаем те же сведения через Get-WmiObject из root\Microsoft\Windows\Storage.
_WMI_POWERSHELL_SCRIPT = _PS_OUTPUT_HELPERS + r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$volumesByPath = @{}
$volumesByLetter = @{}
foreach ($volume in @(Get-WmiObject -Namespace root\Microsoft\Windows\Storage -Class MSFT_Volume -ErrorAction SilentlyContinue)) {
    if ($volume.Path) {
        $key = ([string]$volume.Path).TrimEnd('\').ToLowerInvariant()
        $volumesByPath[$key] = $volume
    }
    if ($volume.DriveLetter) {
        $letter = ([string]$volume.DriveLetter).TrimEnd(':').ToUpperInvariant()
        $volumesByLetter[$letter] = $volume
    }
}
$allPartitions = @(Get-WmiObject -Namespace root\Microsoft\Windows\Storage -Class MSFT_Partition -ErrorAction SilentlyContinue)
$busNames = @{
    0 = 'Unknown'; 1 = 'SCSI'; 2 = 'ATAPI'; 3 = 'ATA'; 4 = '1394'; 5 = 'SSA'
    6 = 'Fibre'; 7 = 'USB'; 8 = 'RAID'; 9 = 'iSCSI'; 10 = 'SAS'; 11 = 'SATA'
    12 = 'SD'; 13 = 'MMC'; 14 = 'Virtual'; 15 = 'File Backed Virtual'
    16 = 'Spaces'; 17 = 'NVMe'; 18 = 'SCM'; 19 = 'UFS'
}
$styleNames = @{ 0 = 'RAW'; 1 = 'MBR'; 2 = 'GPT' }
$disks = @(Get-WmiObject -Namespace root\Microsoft\Windows\Storage -Class MSFT_Disk -ErrorAction Stop | Sort-Object Number | ForEach-Object {
    $disk = $_
    $diskNumber = [int]$disk.Number
    $partitions = @($allPartitions | Where-Object { [int]$_.DiskNumber -eq $diskNumber } | Sort-Object PartitionNumber | ForEach-Object {
        $partition = $_
        $accessPaths = @($partition.AccessPaths)
        $volumePath = @($accessPaths | Where-Object {
            [string]$_ -match '^\\\\\?\\Volume\{[^}]+\}\\?$'
        }) | Select-Object -First 1
        $volume = $null
        if ($volumePath) {
            $key = ([string]$volumePath).TrimEnd('\').ToLowerInvariant()
            if ($volumesByPath.ContainsKey($key)) { $volume = $volumesByPath[$key] }
        }
        if (-not $volume -and $partition.DriveLetter) {
            $letter = ([string]$partition.DriveLetter).TrimEnd(':').ToUpperInvariant()
            if ($volumesByLetter.ContainsKey($letter)) { $volume = $volumesByLetter[$letter] }
        }
        # Prefer the stable volume-GUID path. AccessPaths also contains folder
        # mount points, which cannot be opened directly as a volume handle.
        $mounts = @()
        if ($partition.DriveLetter) {
            $mounts += ([string]$partition.DriveLetter + ':\')
        }
        foreach ($accessPath in $accessPaths) {
            # Volume GUID paths identify the volume but are not user mount
            # points. Keep only drive letters and mounted-folder paths here.
            if ($accessPath -and [string]$accessPath -notmatch '^\\\\\?\\Volume\{[^}]+\}\\?$') {
                $mounts += [string]$accessPath
            }
        }
        $partType = ''
        $typeName = ''
        if ($partition.GptType) {
            $partType = [string]$partition.GptType
            $typeName = 'GPT'
        } elseif ($partition.MbrType) {
            $typeName = 'MBR'
            if ([int]$partition.MbrType -eq 66) { $partType = 'LDM' }
        }
        $fileSystem = ''
        $label = ''
        if ($volume) {
            $fileSystem = [string]$volume.FileSystem
            $label = [string]$volume.FileSystemLabel
        }
        [pscustomobject]@{
            Number = [int]$partition.PartitionNumber
            Offset = [UInt64]$partition.Offset
            Size = [UInt64]$partition.Size
            Type = $typeName
            GptType = $partType
            FileSystem = $fileSystem
            Label = $label
            VolumePath = [string]$volumePath
            Mountpoints = @($mounts | Select-Object -Unique)
        }
    })
    $bus = [int]$disk.BusType
    $busName = [string]$bus
    if ($busNames.ContainsKey($bus)) { $busName = [string]$busNames[$bus] }
    $style = [int]$disk.PartitionStyle
    $styleName = [string]$style
    if ($styleNames.ContainsKey($style)) { $styleName = [string]$styleNames[$style] }
    [pscustomobject]@{
        Number = $diskNumber
        Size = [UInt64]$disk.Size
        LogicalSectorSize = [int]$disk.LogicalSectorSize
        PhysicalSectorSize = [int]$disk.PhysicalSectorSize
        FriendlyName = [string]$disk.FriendlyName
        SerialNumber = ([string]$disk.SerialNumber).Trim()
        UniqueId = ([string]$disk.UniqueId).Trim()
        BusType = $busName
        PartitionStyle = $styleName
        IsReadOnly = [bool]$disk.IsReadOnly
        IsOffline = [bool]$disk.IsOffline
        IsBoot = [bool]$disk.IsBoot
        IsSystem = [bool]$disk.IsSystem
        Partitions = $partitions
    }
})
Write-DsDisks $disks
"""


def physical_drive_number(path: str) -> int:
    match = _PHYSICAL_DRIVE_RE.fullmatch(str(path))
    if not match:
        raise DiskStreamError("Windows helper принимает только устройства вида \\\\.\\PhysicalDriveN.")
    return int(match.group("number"))


def windows_powershell() -> str:
    candidates = (
        shutil.which("powershell.exe"),
        shutil.which("powershell"),
        str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
    )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise DiskStreamError(
        "Не найден Windows PowerShell. Для обнаружения дисков требуется встроенный модуль Storage (Get-Disk/Get-Partition)."
    )


def _clean_powershell_error(text: str) -> str:
    """Достать читаемый текст ошибки из CLIXML, который PowerShell пишет в stderr
    при перенаправлении вывода (иначе в диалог попадает весь XML)."""

    if "#< CLIXML" not in text:
        return text.strip()
    parts = re.findall(r'<S S="Error">(.*?)</S>', text, re.DOTALL)
    if not parts:
        return text.strip()
    cleaned = []
    for part in parts:
        value = html.unescape(part)
        value = (
            value.replace("_x000D_", "\r")
            .replace("_x000A_", "\n")
            .replace("_x0009_", "\t")
        )
        value = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda match: chr(int(match.group(1), 16)), value)
        cleaned.append(value)
    return "".join(cleaned).strip()


def _unescape_ps_field(value: str) -> str:
    return re.sub(
        r"\\([\\trn])",
        lambda match: {"\\": "\\", "t": "\t", "r": "\r", "n": "\n"}[match.group(1)],
        value,
    )


def _parse_bool(value: str) -> bool:
    return value.strip().casefold() in {"true", "1", "yes"}


def _parse_powershell_output(text: str) -> list[dict[str, Any]]:
    disks: dict[int, dict[str, Any]] = {}
    partitions: dict[tuple[int, int], dict[str, Any]] = {}
    mounts: dict[tuple[int, int], list[str]] = {}
    for raw_line in text.splitlines():
        if not raw_line:
            continue
        kind, *raw_fields = raw_line.split("\t")
        fields = [_unescape_ps_field(field) for field in raw_fields]
        if kind == "DISK" and len(fields) >= 13:
            try:
                number = int(fields[0])
                disk = {
                    "Number": number,
                    "Size": int(fields[1]),
                    "LogicalSectorSize": int(fields[2]),
                    "PhysicalSectorSize": int(fields[3]),
                    "FriendlyName": fields[4],
                    "SerialNumber": fields[5],
                    "UniqueId": fields[6],
                    "BusType": fields[7],
                    "PartitionStyle": fields[8],
                    "IsReadOnly": _parse_bool(fields[9]),
                    "IsOffline": _parse_bool(fields[10]),
                    "IsBoot": _parse_bool(fields[11]),
                    "IsSystem": _parse_bool(fields[12]),
                    "Partitions": [],
                }
            except ValueError as exc:
                raise DiskStreamError(f"Windows вернула некорректные сведения о диске: {exc}") from exc
            disks[number] = disk
        elif kind == "PART" and len(fields) >= 9:
            try:
                disk_number = int(fields[0])
                part_number = int(fields[1])
                partition = {
                    "Number": part_number,
                    "Offset": int(fields[2]),
                    "Size": int(fields[3]),
                    "Type": fields[4],
                    "GptType": fields[5],
                    "FileSystem": fields[6],
                    "Label": fields[7],
                    "VolumePath": fields[8],
                    "Mountpoints": [],
                }
            except ValueError as exc:
                raise DiskStreamError(f"Windows вернула некорректные сведения о разделе: {exc}") from exc
            partitions[(disk_number, part_number)] = partition
            mounts[(disk_number, part_number)] = []
        elif kind == "MNT" and len(fields) >= 3:
            try:
                key = (int(fields[0]), int(fields[1]))
            except ValueError:
                continue
            mounts.setdefault(key, []).append(fields[2])
    for key, mountpoints in mounts.items():
        if key in partitions:
            partitions[key]["Mountpoints"] = mountpoints
    for (disk_number, _part_number), partition in partitions.items():
        if disk_number in disks:
            disks[disk_number]["Partitions"].append(partition)
    result = []
    for disk in sorted(disks.values(), key=lambda item: item["Number"]):
        disk["Partitions"].sort(key=lambda item: item["Number"])
        result.append(disk)
    return result


def _run_powershell_script(script: str) -> list[dict[str, Any]]:
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    command = [
        windows_powershell(),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
        encoded,
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DiskStreamError(f"Не удалось запросить список дисков Windows: {exc}") from exc
    if result.returncode != 0:
        details = _clean_powershell_error(result.stderr.strip() or result.stdout.strip())
        raise DiskStreamError(
            details or "PowerShell не смог получить сведения о дисках. Проверь доступность модуля Storage."
        )
    try:
        return _parse_powershell_output(result.stdout or "")
    except DiskStreamError:
        raise


def _powershell_payload() -> list[dict[str, Any]]:
    try:
        return _run_powershell_script(_POWERSHELL_SCRIPT)
    except DiskStreamError as primary_error:
        try:
            return _run_powershell_script(_WMI_POWERSHELL_SCRIPT)
        except DiskStreamError as fallback_error:
            raise DiskStreamError(
                f"{primary_error}\nРезервный WMI-запрос списка дисков тоже не сработал: {fallback_error}"
            ) from fallback_error


def parse_windows_disk_payload(payload: list[dict[str, Any]]) -> list[Disk]:
    disks: list[Disk] = []
    for item in payload:
        try:
            number = int(item["Number"])
            size_bytes = int(item["Size"])
            logical = int(item.get("LogicalSectorSize") or 512)
            physical = int(item.get("PhysicalSectorSize") or logical)
        except (KeyError, TypeError, ValueError) as exc:
            raise DiskStreamError("Windows вернула неполные сведения о физическом диске.") from exc
        if number < 0 or size_bytes <= 0 or logical <= 0 or size_bytes % logical:
            continue
        disk_path = rf"\\.\PhysicalDrive{number}"
        partitions: list[Partition] = []
        for part in item.get("Partitions") or []:
            try:
                partition_number = int(part.get("Number") or 0)
                offset = int(part.get("Offset") or 0)
                part_size = int(part.get("Size") or 0)
            except (TypeError, ValueError):
                continue
            if partition_number <= 0 or part_size <= 0 or offset % logical or part_size % logical:
                continue
            raw_mounts = part.get("Mountpoints") or []
            if isinstance(raw_mounts, str):
                raw_mounts = [raw_mounts]
            mounts = tuple(sorted({
                str(value).strip()
                for value in raw_mounts
                if str(value).strip() and not _VOLUME_GUID_RE.fullmatch(str(value).strip())
            }))
            partitions.append(
                Partition(
                    path=f"{disk_path}#Partition{partition_number}",
                    name=f"Partition {partition_number}",
                    start_lba=offset // logical,
                    sectors=part_size // logical,
                    size_bytes=part_size,
                    filesystem=str(part.get("FileSystem") or ""),
                    label=str(part.get("Label") or ""),
                    part_type=str(part.get("GptType") or part.get("Type") or ""),
                    mountpoints=mounts,
                    volume_path=str(part.get("VolumePath") or "").strip(),
                )
            )
        bus = str(item.get("BusType") or "")
        unique_id = str(item.get("UniqueId") or "").strip()
        serial = str(item.get("SerialNumber") or "").strip()
        disks.append(
            Disk(
                path=disk_path,
                name=f"PhysicalDrive{number}",
                size_bytes=size_bytes,
                logical_sector_size=logical,
                physical_sector_size=physical,
                model=str(item.get("FriendlyName") or "").strip(),
                partition_table=str(item.get("PartitionStyle") or "").lower(),
                removable=bus.casefold() in {"usb", "sd", "mmc"},
                read_only=bool(item.get("IsReadOnly")) or bool(item.get("IsOffline")),
                transport=bus,
                device_type="disk",
                major_minor=str(number),
                serial=serial,
                wwn=unique_id,
                partitions=tuple(sorted(partitions, key=lambda part: part.start_lba)),
                is_boot=bool(item.get("IsBoot")),
                is_system=bool(item.get("IsSystem")),
            )
        )
    return disks


def enumerate_windows_disks() -> list[Disk]:
    return parse_windows_disk_payload(_powershell_payload())


def windows_dd_executable() -> str:
    """Return the bundled raw-device-capable Chrysocome dd executable."""
    executable = resolve_command("dd")
    if not executable:
        raise DiskStreamError(
            "Не найден совместимый DD для Windows. Проверь установку DiskStream "
            "или выбери папку с RawWrite DD и XZ в настройках."
        )
    return executable


def choose_dd_block_size(sector_size: int, byte_offset: int, byte_count: int) -> int:
    """Choose the largest sector-aligned dd block size that divides both values."""
    if sector_size <= 0 or byte_offset < 0 or byte_count <= 0:
        raise DiskStreamError("Некорректный диапазон для Windows dd.")
    if byte_offset % sector_size or byte_count % sector_size:
        raise DiskStreamError("Диапазон Windows dd должен быть выровнен по логическому сектору.")
    block_size = sector_size
    candidate = sector_size
    while candidate * 2 <= _MAX_DD_BLOCK_SIZE:
        candidate *= 2
        if byte_offset % candidate == 0 and byte_count % candidate == 0:
            block_size = candidate
        else:
            break
    return block_size


def build_windows_dd_command(
    command: str,
    action: str,
    disk_path: str,
    sector_size: int,
    byte_offset: int,
    byte_count: int,
) -> list[str]:
    """Build RebootTools/Chrysocome dd args; skip/seek/count are block counts."""
    physical_drive_number(disk_path)
    block_size = choose_dd_block_size(sector_size, byte_offset, byte_count)
    if byte_count % block_size or byte_offset % block_size:
        raise DiskStreamError("Не удалось подобрать выровненный размер блока для Windows dd.")
    blocks = byte_count // block_size
    offset_blocks = byte_offset // block_size
    if action == "read":
        return [
            command,
            f"if={disk_path}",
            "of=-",
            f"bs={block_size}",
            f"skip={offset_blocks}",
            f"count={blocks}",
        ]
    if action == "write":
        return [
            command,
            "if=-",
            f"of={disk_path}",
            f"bs={block_size}",
            f"seek={offset_blocks}",
            f"count={blocks}",
        ]
    raise DiskStreamError(f"Неизвестный режим Windows dd: {action}")


def _normalise_windows_path(path: str) -> str:
    value = str(path).replace("/", "\\")
    if value.startswith("\\\\"):
        return value.rstrip("\\").casefold()
    return str(PureWindowsPath(value)).rstrip("\\").casefold()


def disks_backing_path(path: str, disks: list[Disk]) -> set[str]:
    """Resolve a local path to the disk owning its longest matching mount path."""
    candidate = _normalise_windows_path(path)
    if candidate.startswith("\\\\"):
        return set()
    matches: list[tuple[int, str]] = []
    for disk in disks:
        for partition in disk.partitions:
            roots = list(partition.mountpoints)
            if partition.volume_path:
                roots.append(partition.volume_path)
            for mountpoint in roots:
                root = _normalise_windows_path(mountpoint)
                if not root or root.startswith("\\\\"):
                    continue
                if candidate == root or candidate.startswith(root + "\\"):
                    matches.append((len(root), disk.path))
    if not matches:
        return set()
    longest = max(length for length, _ in matches)
    return {disk_path for length, disk_path in matches if length == longest}
