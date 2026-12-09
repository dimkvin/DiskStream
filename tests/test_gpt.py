import io
import os
import struct
import tempfile
import zlib

import pytest

from diskstream.gpt import (
    GPTNotFound,
    make_relocated_gpt,
    read_gpt_fd,
    relocate_gpt_fd,
    transform_read_stream,
)


SECTOR = 512
SECTORS = 100
ENTRY_COUNT = 128
ENTRY_SIZE = 128
ENTRY_BYTES = ENTRY_COUNT * ENTRY_SIZE
TABLE_SECTORS = ENTRY_BYTES // SECTOR


def _build_disk_image(sectors=SECTORS):
    image = bytearray(sectors * SECTOR)
    entries = bytearray(ENTRY_BYTES)
    # One ordinary data partition: LBA 40..50.
    type_guid = bytes.fromhex("a2a0d0ebe5b9334487c068b6b72699c7")
    unique_guid = bytes.fromhex("11223344556677889900aabbccddeeff")
    struct.pack_into("<16s16sQQQ", entries, 0, type_guid, unique_guid, 40, 50, 0)
    entries_crc = zlib.crc32(entries) & 0xFFFFFFFF
    image[2 * SECTOR : 2 * SECTOR + ENTRY_BYTES] = entries

    header = bytearray(SECTOR)
    struct.pack_into(
        "<8sIIIIQQQQ16sQIII",
        header,
        0,
        b"EFI PART",
        0x00010000,
        92,
        0,
        0,
        1,
        sectors - 1,
        34,
        sectors - TABLE_SECTORS - 2,
        bytes.fromhex("ffeeddccbbaa99887766554433221100"),
        2,
        ENTRY_COUNT,
        ENTRY_SIZE,
        entries_crc,
    )
    crc = zlib.crc32(header[:92]) & 0xFFFFFFFF
    struct.pack_into("<I", header, 16, crc)
    image[SECTOR : 2 * SECTOR] = header
    return bytes(image)


def _layout_from_bytes(raw, sectors):
    with tempfile.TemporaryFile() as stream:
        stream.write(raw)
        stream.flush()
        return read_gpt_fd(stream.fileno(), SECTOR, sectors)


def test_read_gpt_layout_calculates_the_minimum_image_size():
    raw = _build_disk_image()
    layout = _layout_from_bytes(raw, SECTORS)

    assert layout.table_sectors == TABLE_SECTORS
    assert layout.last_used_exclusive == 51
    assert layout.minimum_image_sectors == 84


def test_make_relocated_gpt_updates_both_headers_and_crc_fields():
    layout = _layout_from_bytes(_build_disk_image(), SECTORS)
    primary, backup_entries, backup_header = make_relocated_gpt(layout, 84)

    assert struct.unpack_from("<Q", primary, 32)[0] == 83
    assert struct.unpack_from("<Q", primary, 48)[0] == 50
    assert struct.unpack_from("<Q", backup_header, 24)[0] == 83
    assert struct.unpack_from("<Q", backup_header, 32)[0] == 1
    assert struct.unpack_from("<Q", backup_header, 72)[0] == 51
    assert zlib.crc32(backup_entries[:ENTRY_BYTES]) & 0xFFFFFFFF == layout.entry_crc32


def test_transform_read_stream_creates_a_self_consistent_shortened_image():
    raw = _build_disk_image()
    layout = _layout_from_bytes(raw, SECTORS)
    output = io.BytesIO()

    transform_read_stream(io.BytesIO(raw[: 84 * SECTOR]), output, 84 * SECTOR, layout)
    transformed = output.getvalue()

    assert len(transformed) == 84 * SECTOR
    result = _layout_from_bytes(transformed, 84)
    assert result.backup_lba == 83
    assert result.last_usable_lba == 50
    assert transformed[83 * SECTOR : 83 * SECTOR + 8] == b"EFI PART"


def test_transform_read_stream_rejects_an_image_without_gpt_tail_space():
    raw = _build_disk_image()
    layout = _layout_from_bytes(raw, SECTORS)
    with pytest.raises(Exception, match="свободного места|короткий"):
        transform_read_stream(io.BytesIO(raw[: 80 * SECTOR]), io.BytesIO(), 80 * SECTOR, layout)


def test_relocate_gpt_moves_backup_copy_to_actual_target_end():
    raw = _build_disk_image()
    layout = _layout_from_bytes(raw, SECTORS)
    image = io.BytesIO()
    transform_read_stream(io.BytesIO(raw[: 84 * SECTOR]), image, 84 * SECTOR, layout)
    image_bytes = image.getvalue()

    with tempfile.TemporaryFile() as target:
        target.write(image_bytes)
        target.truncate(120 * SECTOR)
        target.flush()
        relocate_gpt_fd(target.fileno(), SECTOR, 120, 84)
        relocated = read_gpt_fd(target.fileno(), SECTOR, 120)
        assert relocated.backup_lba == 119
        assert relocated.last_usable_lba == 86
        assert os.pread(target.fileno(), 8, 119 * SECTOR) == b"EFI PART"
        assert os.pread(target.fileno(), SECTOR, 83 * SECTOR) == b"\0" * SECTOR


def test_read_gpt_fd_reports_non_gpt_device():
    with tempfile.TemporaryFile() as stream:
        stream.truncate(100 * SECTOR)
        with pytest.raises(GPTNotFound):
            read_gpt_fd(stream.fileno(), SECTOR, 100)


def test_read_gpt_rejects_primary_entry_array_after_first_usable_lba():
    raw = bytearray(_build_disk_image())
    header = bytearray(raw[SECTOR : 2 * SECTOR])
    struct.pack_into("<Q", header, 72, 50)  # table would cross first_usable_lba=34
    struct.pack_into("<I", header, 16, 0)
    struct.pack_into("<I", header, 16, zlib.crc32(header[:92]) & 0xFFFFFFFF)
    raw[SECTOR : 2 * SECTOR] = header

    with tempfile.TemporaryFile() as stream:
        stream.write(raw)
        stream.flush()
        with pytest.raises(Exception, match="пересекается"):
            read_gpt_fd(stream.fileno(), SECTOR, SECTORS)


def test_gpt_io_falls_back_to_seek_read_write_without_pread_pwrite(monkeypatch):
    import diskstream.gpt as gpt

    monkeypatch.setattr(gpt.os, "pread", None, raising=False)
    monkeypatch.setattr(gpt.os, "pwrite", None, raising=False)
    with tempfile.TemporaryFile() as stream:
        stream.write(b"abcdefgh")
        stream.flush()
        os.lseek(stream.fileno(), 5, os.SEEK_SET)

        assert gpt._pread_exact(stream.fileno(), 3, 2) == b"cde"
        # The fallback preserves the caller's current file position.
        assert os.lseek(stream.fileno(), 0, os.SEEK_CUR) == 5
        gpt._pwrite_all(stream.fileno(), b"XY", 1)
        assert os.lseek(stream.fileno(), 0, os.SEEK_CUR) == 5
        os.lseek(stream.fileno(), 0, os.SEEK_SET)
        assert os.read(stream.fileno(), 8) == b"aXYdefgh"
