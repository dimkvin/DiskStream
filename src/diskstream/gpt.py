"""Read and relocate the standard GPT headers/partition-entry array.

Only the primary header and its entry array are needed to reconstruct the backup
copy. The module deliberately uses the GPT on-disk format and the Python standard
library; it does not depend on sgdisk, libfdisk, or libblockdev.
"""

from __future__ import annotations

import os
import struct
import zlib
from dataclasses import dataclass
from typing import BinaryIO

from .core import DiskStreamError

GPT_SIGNATURE = b"EFI PART"
_HEADER = struct.Struct("<8sIIIIQQQQ16sQIII")
_HEADER_CRC_OFFSET = 16
_BACKUP_LBA_OFFSET = 32
_LAST_USABLE_LBA_OFFSET = 48
_CURRENT_LBA_OFFSET = 24
_ENTRIES_LBA_OFFSET = 72
_MAX_ENTRY_BYTES = 64 * 1024 * 1024


class GPTNotFound(DiskStreamError):
    """The selected byte range/device does not contain a primary GPT header."""


@dataclass(frozen=True)
class GPTLayout:
    sector_size: int
    total_sectors: int
    primary_header_sector: bytes
    header_size: int
    current_lba: int
    backup_lba: int
    first_usable_lba: int
    last_usable_lba: int
    entries_lba: int
    entry_count: int
    entry_size: int
    entry_crc32: int
    entry_bytes: bytes
    table_sectors: int
    last_used_exclusive: int

    @property
    def minimum_image_sectors(self) -> int:
        """Minimum contiguous image length that leaves room for backup GPT."""
        return self.last_used_exclusive + self.table_sectors + 1


def _pread_exact(fd: int, size: int, offset: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    position = offset
    pread = getattr(os, "pread", None)
    if callable(pread):
        while remaining:
            chunk = pread(fd, remaining, position)
            if not chunk:
                raise DiskStreamError("Не удалось полностью прочитать структуры GPT.")
            chunks.append(chunk)
            position += len(chunk)
            remaining -= len(chunk)
    else:
        original_position = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, offset, os.SEEK_SET)
            while remaining:
                chunk = os.read(fd, remaining)
                if not chunk:
                    raise DiskStreamError("Не удалось полностью прочитать структуры GPT.")
                chunks.append(chunk)
                remaining -= len(chunk)
        finally:
            os.lseek(fd, original_position, os.SEEK_SET)
    return b"".join(chunks)


def _header_crc(header_sector: bytes, header_size: int) -> int:
    header = bytearray(header_sector[:header_size])
    struct.pack_into("<I", header, _HEADER_CRC_OFFSET, 0)
    return zlib.crc32(header) & 0xFFFFFFFF


def read_gpt_fd(fd: int, sector_size: int, total_sectors: int) -> GPTLayout:
    """Read and validate the primary GPT from an already-open block/file fd."""
    if sector_size < 512 or sector_size > 65536 or sector_size & (sector_size - 1):
        raise DiskStreamError(f"Неподдерживаемый размер логического сектора: {sector_size}.")
    if total_sectors < 3:
        raise GPTNotFound("Устройство слишком мало для GPT.")

    header_sector = _pread_exact(fd, sector_size, sector_size)
    if header_sector[:8] != GPT_SIGNATURE:
        raise GPTNotFound("Первичная GPT не обнаружена.")

    (
        signature,
        revision,
        header_size,
        stored_header_crc,
        reserved,
        current_lba,
        backup_lba,
        first_usable_lba,
        last_usable_lba,
        _disk_guid,
        entries_lba,
        entry_count,
        entry_size,
        entry_crc,
    ) = _HEADER.unpack_from(header_sector)

    if signature != GPT_SIGNATURE or revision < 0x00010000:
        raise DiskStreamError("Заголовок GPT имеет неподдерживаемую сигнатуру или версию.")
    if not (_HEADER.size <= header_size <= sector_size) or reserved != 0:
        raise DiskStreamError("Некорректный размер или reserved-поле заголовка GPT.")
    if current_lba != 1 or backup_lba <= current_lba:
        raise DiskStreamError("Некорректные ссылки LBA в первичном заголовке GPT.")
    if _header_crc(header_sector, header_size) != stored_header_crc:
        raise DiskStreamError("CRC первичного заголовка GPT не совпадает.")
    if not entry_count or entry_size < 128 or entry_size % 8:
        raise DiskStreamError("Некорректные размеры массива записей GPT.")

    entry_bytes_count = entry_count * entry_size
    if entry_bytes_count > _MAX_ENTRY_BYTES:
        raise DiskStreamError("Массив GPT необычно велик; отказ от автоматической обработки.")
    table_sectors = (entry_bytes_count + sector_size - 1) // sector_size
    if entries_lba < 2 or entries_lba + table_sectors > total_sectors:
        raise DiskStreamError("Массив записей первичной GPT выходит за пределы устройства.")
    if entries_lba + table_sectors > first_usable_lba:
        raise DiskStreamError("Массив записей первичной GPT пересекается с областью разделов.")

    entry_bytes = _pread_exact(fd, entry_bytes_count, entries_lba * sector_size)
    if (zlib.crc32(entry_bytes) & 0xFFFFFFFF) != entry_crc:
        raise DiskStreamError("CRC массива разделов GPT не совпадает.")

    if first_usable_lba > last_usable_lba or last_usable_lba >= total_sectors:
        raise DiskStreamError("Некорректные границы доступных LBA в GPT.")

    last_used_exclusive = first_usable_lba
    for index in range(entry_count):
        offset = index * entry_size
        entry = entry_bytes[offset : offset + entry_size]
        if entry[:16] == b"\0" * 16:
            continue
        first_lba, last_lba = struct.unpack_from("<QQ", entry, 32)
        if first_lba < first_usable_lba or last_lba > last_usable_lba or first_lba > last_lba:
            raise DiskStreamError(f"Запись GPT №{index + 1} содержит некорректный диапазон LBA.")
        last_used_exclusive = max(last_used_exclusive, last_lba + 1)

    return GPTLayout(
        sector_size=sector_size,
        total_sectors=total_sectors,
        primary_header_sector=header_sector,
        header_size=header_size,
        current_lba=current_lba,
        backup_lba=backup_lba,
        first_usable_lba=first_usable_lba,
        last_usable_lba=last_usable_lba,
        entries_lba=entries_lba,
        entry_count=entry_count,
        entry_size=entry_size,
        entry_crc32=entry_crc,
        entry_bytes=entry_bytes,
        table_sectors=table_sectors,
        last_used_exclusive=last_used_exclusive,
    )


def make_relocated_gpt(layout: GPTLayout, target_sectors: int) -> tuple[bytes, bytes, bytes]:
    """Return (primary_header_sector, backup_entries_padded, backup_header_sector)."""
    if target_sectors <= 0:
        raise DiskStreamError("Размер целевого образа должен быть положительным.")
    backup_header_lba = target_sectors - 1
    backup_entries_lba = backup_header_lba - layout.table_sectors
    last_usable_lba = backup_entries_lba - 1
    if backup_entries_lba <= layout.entries_lba:
        raise DiskStreamError("Недостаточно места для резервной GPT.")
    if layout.last_used_exclusive > last_usable_lba + 1:
        raise DiskStreamError(
            "Для резервной GPT нет свободного места после последнего раздела. "
            "Увеличь диапазон чтения или выбери более ёмкий целевой диск."
        )
    if layout.first_usable_lba > last_usable_lba:
        raise DiskStreamError("Новый диапазон не оставляет места между GPT и разделами.")

    primary = bytearray(layout.primary_header_sector)
    struct.pack_into("<Q", primary, _BACKUP_LBA_OFFSET, backup_header_lba)
    struct.pack_into("<Q", primary, _LAST_USABLE_LBA_OFFSET, last_usable_lba)
    struct.pack_into("<I", primary, _HEADER_CRC_OFFSET, 0)
    primary_crc = zlib.crc32(primary[: layout.header_size]) & 0xFFFFFFFF
    struct.pack_into("<I", primary, _HEADER_CRC_OFFSET, primary_crc)

    backup = bytearray(primary)
    struct.pack_into("<Q", backup, _CURRENT_LBA_OFFSET, backup_header_lba)
    struct.pack_into("<Q", backup, _BACKUP_LBA_OFFSET, 1)
    struct.pack_into("<Q", backup, _ENTRIES_LBA_OFFSET, backup_entries_lba)
    struct.pack_into("<I", backup, _HEADER_CRC_OFFSET, 0)
    backup_crc = zlib.crc32(backup[: layout.header_size]) & 0xFFFFFFFF
    struct.pack_into("<I", backup, _HEADER_CRC_OFFSET, backup_crc)

    padded_entries = layout.entry_bytes.ljust(layout.table_sectors * layout.sector_size, b"\0")
    return bytes(primary), padded_entries, bytes(backup)


def transform_read_stream(
    source: BinaryIO,
    sink: BinaryIO,
    total_bytes: int,
    layout: GPTLayout,
) -> None:
    """Copy a raw LBA-0 image stream, rebuilding its backup GPT at the image end."""
    sector_size = layout.sector_size
    if total_bytes <= 0 or total_bytes % sector_size:
        raise DiskStreamError("Размер образа для GPT должен быть кратен размеру сектора.")
    total_sectors = total_bytes // sector_size
    primary, backup_entries, backup_header = make_relocated_gpt(layout, total_sectors)
    prefix_bytes = (layout.entries_lba * sector_size) + len(layout.entry_bytes)
    prefix_bytes = ((prefix_bytes + sector_size - 1) // sector_size) * sector_size
    tail_bytes = len(backup_entries) + sector_size
    if prefix_bytes + tail_bytes > total_bytes:
        raise DiskStreamError("Диапазон слишком короткий для переноса резервной GPT.")

    # Stream the prefix instead of buffering it: GPT permits a nonstandard
    # primary-entry-array location, and the prefix may be larger than a few sectors.
    remaining_prefix = prefix_bytes
    absolute_offset = 0
    while remaining_prefix:
        chunk = bytearray(source.read(min(1024 * 1024, remaining_prefix)))
        if not chunk:
            raise DiskStreamError("Поток чтения оборвался внутри первичной GPT.")
        chunk_start = absolute_offset
        chunk_end = absolute_offset + len(chunk)
        header_start = sector_size
        header_end = 2 * sector_size
        overlap_start = max(chunk_start, header_start)
        overlap_end = min(chunk_end, header_end)
        if overlap_start < overlap_end:
            source_start = overlap_start - chunk_start
            primary_start = overlap_start - header_start
            overlap_size = overlap_end - overlap_start
            chunk[source_start : source_start + overlap_size] = primary[primary_start : primary_start + overlap_size]
        sink.write(chunk)
        absolute_offset = chunk_end
        remaining_prefix -= len(chunk)

    pending = bytearray()
    remaining = total_bytes - prefix_bytes
    while remaining:
        chunk = source.read(min(1024 * 1024, remaining))
        if not chunk:
            raise DiskStreamError("Поток чтения оборвался до конца диапазона GPT.")
        pending.extend(chunk)
        remaining -= len(chunk)
        if len(pending) > tail_bytes:
            flush_size = len(pending) - tail_bytes
            sink.write(pending[:flush_size])
            del pending[:flush_size]
    if len(pending) != tail_bytes:
        raise DiskStreamError("Не удалось выделить хвост образа под резервную GPT.")

    sink.write(backup_entries)
    sink.write(backup_header)


def _read_stream_exact(source: BinaryIO, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = source.read(min(1024 * 1024, remaining))
        if not chunk:
            raise DiskStreamError("Поток чтения оборвался внутри первичной GPT.")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _pwrite_all(fd: int, data: bytes, offset: int) -> None:
    view = memoryview(data)
    pwrite = getattr(os, "pwrite", None)
    if callable(pwrite):
        while view:
            written = pwrite(fd, view, offset)
            if written <= 0:
                raise DiskStreamError("Не удалось полностью записать структуры GPT.")
            offset += written
            view = view[written:]
        return

    original_position = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise DiskStreamError("Не удалось полностью записать структуры GPT.")
            view = view[written:]
    finally:
        os.lseek(fd, original_position, os.SEEK_SET)


def relocate_gpt_fd(fd: int, sector_size: int, target_sectors: int, image_sectors: int) -> bool:
    """Relocate a written image's backup GPT to the physical end of the target disk."""
    if image_sectors <= 0 or target_sectors < image_sectors:
        raise DiskStreamError("Размер записанного образа не помещается на целевом диске.")
    layout = read_gpt_fd(fd, sector_size, target_sectors)
    if layout.minimum_image_sectors > image_sectors:
        raise DiskStreamError("Образ содержит разделы, для которых не осталось места под резервную GPT.")

    primary, backup_entries, backup_header = make_relocated_gpt(layout, target_sectors)
    new_backup_lba = target_sectors - 1
    new_entries_lba = new_backup_lba - layout.table_sectors

    old_backup_lba = layout.backup_lba
    old_entries_lba = old_backup_lba - layout.table_sectors
    if (
        old_backup_lba < image_sectors
        and old_backup_lba != new_backup_lba
        and old_entries_lba >= layout.last_used_exclusive
        and old_entries_lba >= 2
    ):
        _pwrite_all(fd, b"\0" * ((layout.table_sectors + 1) * sector_size), old_entries_lba * sector_size)

    _pwrite_all(fd, primary, sector_size)
    _pwrite_all(fd, backup_entries, new_entries_lba * sector_size)
    _pwrite_all(fd, backup_header, new_backup_lba * sector_size)
    os.fsync(fd)
    return True
