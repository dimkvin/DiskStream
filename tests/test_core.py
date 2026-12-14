import tempfile
import subprocess
import unittest
import json
import pytest
from pathlib import Path

from diskstream import core
from diskstream.core import (
    Disk, DiskStreamError, Partition, parse_lba, validate_range,
    check_write_target, remote_shell_path, shell_command_for_remote_temp,
    verify_device_identity, xz_uncompressed_size,
)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.disk = Disk(
            path="/dev/test",
            name="test",
            size_bytes=512 * 1000,
            logical_sector_size=512,
            physical_sector_size=4096,
            partitions=(
                Partition("/dev/test1", "test1", 2048, 100, 51200),
            ),
        )

    def test_validate_inclusive_range(self):
        start, sectors = validate_range(10, 19, self.disk)
        self.assertEqual(start, 10)
        self.assertEqual(sectors, 10)

    def test_range_rejects_last_sector_outside_disk(self):
        with self.assertRaises(DiskStreamError):
            validate_range(0, 1000, self.disk)

    def test_parse_lba(self):
        self.assertEqual(parse_lba(" 2048 ", "start"), 2048)
        with self.assertRaises(DiskStreamError):
            parse_lba("-1", "start")

    def test_write_target_fits(self):
        check_write_target(self.disk, 100, 512 * 10)

    def test_write_target_rejects_overflow(self):
        with self.assertRaises(DiskStreamError):
            check_write_target(self.disk, 999, 512 * 2)

    def test_write_target_rejects_mounted_partition(self):
        mounted = Disk(
            path="/dev/test",
            name="test",
            size_bytes=512 * 1000,
            logical_sector_size=512,
            physical_sector_size=4096,
            partitions=(
                Partition("/dev/test1", "test1", 0, 100, 51200, mountpoints=("/mnt/test",)),
            ),
        )
        with self.assertRaises(DiskStreamError):
            check_write_target(mounted, 0, 512)


    def test_remote_tilde_path_is_expanded_safely(self):
        self.assertEqual(remote_shell_path("~/disk images"), '"$HOME"/' + "'disk images'")
        command = shell_command_for_remote_temp("~/disk.img.xz.partial")
        self.assertIn('"$HOME"/', command)
        self.assertNotIn("mv", command)  # Final rename happens only after local pipeline success.

    def test_device_identity_detects_replacement(self):
        selected = Disk(
            path="/dev/sdb", name="sdb", size_bytes=512000, logical_sector_size=512,
            physical_sector_size=512, major_minor="8:16", serial="SERIAL-A",
        )
        replacement = Disk(
            path="/dev/sdb", name="sdb", size_bytes=512000, logical_sector_size=512,
            physical_sector_size=512, major_minor="8:16", serial="SERIAL-B",
        )
        with self.assertRaises(DiskStreamError):
            verify_device_identity(selected, replacement)

    def test_xz_uncompressed_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "raw.bin"
            compressed = Path(tmp) / "raw.img.xz"
            raw.write_bytes(b"diskstream-test" * 1000)
            with compressed.open("wb") as out:
                subprocess.run(["xz", "-3", "-c", str(raw)], stdout=out, check=True)
            self.assertEqual(xz_uncompressed_size(str(compressed)), raw.stat().st_size)

    def test_write_target_rejects_active_swap(self):
        swap_disk = Disk(
            path="/dev/test",
            name="test",
            size_bytes=512 * 1000,
            logical_sector_size=512,
            physical_sector_size=4096,
            partitions=(
                Partition("/dev/test2", "test2", 200, 100, 51200, active_swap=True),
            ),
        )
        with self.assertRaises(DiskStreamError):
            check_write_target(swap_disk, 0, 512)


def test_loop_devices_are_hidden_unless_explicitly_requested(monkeypatch):
    payload = {
        "blockdevices": [
            {
                "name": "sda", "path": "/dev/sda", "size": 1024 * 1024,
                "type": "disk", "log-sec": 512, "phy-sec": 4096,
                "maj:min": "8:0", "children": [],
            },
            {
                "name": "loop0", "path": "/dev/loop0", "size": 1024 * 512,
                "type": "loop", "log-sec": 512, "phy-sec": 512,
                "maj:min": "7:0", "children": [],
            },
        ]
    }

    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps(payload)

    monkeypatch.setattr(core, "require_commands", lambda *_: None)
    monkeypatch.setattr(core, "_active_swap_paths", lambda: set())
    monkeypatch.setattr(core, "_active_swap_backing", lambda: {})
    monkeypatch.setattr(core.subprocess, "run", lambda *_args, **_kwargs: Result())

    assert [disk.path for disk in core.enumerate_disks()] == ["/dev/sda"]
    assert [disk.path for disk in core.enumerate_disks(include_loop=True)] == ["/dev/sda", "/dev/loop0"]


def test_enumerate_disks_uses_windows_storage_api_without_lsblk(monkeypatch):
    from types import SimpleNamespace

    from diskstream import windows_devices

    expected = [
        Disk(
            path=r"\\.\PhysicalDrive2",
            name="PhysicalDrive2",
            size_bytes=4096,
            logical_sector_size=512,
            physical_sector_size=4096,
        )
    ]
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(windows_devices, "enumerate_windows_disks", lambda: expected)
    monkeypatch.setattr(
        core,
        "require_commands",
        lambda *_: pytest.fail("Windows disk enumeration must not require lsblk"),
    )

    assert core.enumerate_disks() == expected


def test_path_backing_disks_uses_windows_storage_mounts_without_findmnt_or_lsblk(monkeypatch):
    from types import SimpleNamespace

    from diskstream import windows_devices

    disk = Disk(
        path=r"\\.\PhysicalDrive2",
        name="PhysicalDrive2",
        size_bytes=4096,
        logical_sector_size=512,
        physical_sector_size=4096,
        partitions=(
            Partition(
                path=r"\\.\PhysicalDrive2#Partition1",
                name="Partition 1",
                start_lba=0,
                sectors=8,
                size_bytes=4096,
                mountpoints=("D:\\",),
            ),
        ),
    )
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(windows_devices, "enumerate_windows_disks", lambda: [disk])

    assert core.path_backing_disks("D:\\images") == {disk.path}


def test_path_is_on_disk_uses_windows_mount_paths(monkeypatch):
    from types import SimpleNamespace

    disk = Disk(
        path=r"\\.\PhysicalDrive2",
        name="PhysicalDrive2",
        size_bytes=4096,
        logical_sector_size=512,
        physical_sector_size=4096,
        partitions=(
            Partition(
                path=r"\\.\PhysicalDrive2#Partition1",
                name="Partition 1",
                start_lba=0,
                sectors=8,
                size_bytes=4096,
                mountpoints=("D:\\",),
            ),
        ),
    )
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))

    assert core.path_is_on_disk("D:\\images", disk)
    assert not core.path_is_on_disk("E:\\images", disk)


if __name__ == "__main__":
    unittest.main()


def test_ssh_is_never_resolved_from_vendor_tools(monkeypatch, tmp_path):
    import shutil

    vendor = tmp_path / "vendor_tools"
    vendor.mkdir()
    bundled_ssh = vendor / "ssh.exe"
    bundled_ssh.write_text("not a real ssh client", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    assert core.resolve_command("ssh") is None

def test_read_block_device_geometry_uses_kernel_ioctls_without_blockdev(monkeypatch):
    import fcntl
    import sys

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux block-device ioctls only")

    expected_size = 512 * 1000
    expected_sector = 4096
    closed = []
    calls = []

    monkeypatch.setattr(core.os, "open", lambda _path, _flags: 123)
    monkeypatch.setattr(core.os, "close", lambda fd: closed.append(fd))

    def fake_ioctl(fd, request, buffer, mutate):
        calls.append((fd, request, mutate))
        value = expected_size if request == 0x80081272 else expected_sector
        buffer[:] = value.to_bytes(len(buffer), byteorder=sys.byteorder)
        return 0

    monkeypatch.setattr(fcntl, "ioctl", fake_ioctl)

    assert core._read_block_device_geometry("/dev/test") == (expected_size, expected_sector)
    assert closed == [123]
    assert [call[1] for call in calls] == [0x80081272, 0x1268]
    assert all(call[2] is True for call in calls)


def test_validate_disk_snapshot_accepts_unchanged_ioctl_geometry(monkeypatch):
    monkeypatch.setattr(
        core, "_read_block_device_geometry",
        lambda _path: (512 * 1000, 512),
    )
    core.validate_disk_snapshot(Disk(
        path="/dev/test", name="test", size_bytes=512 * 1000,
        logical_sector_size=512, physical_sector_size=4096,
    ))


def test_validate_disk_snapshot_rejects_changed_ioctl_geometry(monkeypatch):
    disk = Disk(
        path="/dev/test", name="test", size_bytes=512 * 1000,
        logical_sector_size=512, physical_sector_size=4096,
    )
    monkeypatch.setattr(core, "_read_block_device_geometry", lambda _path: (512 * 2000, 512))
    with pytest.raises(DiskStreamError, match="Геометрия .* изменилась"):
        core.validate_disk_snapshot(disk)


def test_read_block_device_geometry_uses_windows_storage_api(monkeypatch):
    from types import SimpleNamespace
    from diskstream import windows_devices

    disk = Disk(
        path=r"\\.\PhysicalDrive2", name="PhysicalDrive2", size_bytes=4096,
        logical_sector_size=512, physical_sector_size=4096,
    )
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(windows_devices, "enumerate_windows_disks", lambda: [disk])

    assert core._read_block_device_geometry(disk.path) == (4096, 512)


def test_read_block_device_geometry_detects_a_changed_windows_disk(monkeypatch):
    from types import SimpleNamespace
    from diskstream import windows_devices

    disk = Disk(
        path=r"\\.\PhysicalDrive2", name="PhysicalDrive2", size_bytes=4096,
        logical_sector_size=512, physical_sector_size=4096,
    )
    changed = Disk(
        path=r"\\.\PhysicalDrive2", name="PhysicalDrive2", size_bytes=8192,
        logical_sector_size=512, physical_sector_size=4096,
    )
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(windows_devices, "enumerate_windows_disks", lambda: [changed])

    assert core._read_block_device_geometry(disk.path) == (8192, 512)


def test_resolve_command_uses_nuitka_onefile_containing_dir(monkeypatch, tmp_path):
    import shutil
    from types import SimpleNamespace

    vendor = tmp_path / "vendor_tools"
    vendor.mkdir()
    bundled = vendor / "xz.exe"
    bundled.write_text("placeholder", encoding="utf-8")
    monkeypatch.setattr(core, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        core, "__compiled__", SimpleNamespace(containing_dir=str(tmp_path)), raising=False
    )

    assert core.resolve_command("xz") == str(bundled)


@pytest.mark.parametrize("name", ["dd", "xz"])
def test_linux_disk_tools_are_resolved_only_from_path(monkeypatch, tmp_path, name):
    import shutil
    from types import SimpleNamespace

    (tmp_path / name).touch(mode=0o755)
    monkeypatch.setattr(core, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(core, "__compiled__", SimpleNamespace(containing_dir=str(tmp_path)), raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert core.resolve_command(name) is None
    monkeypatch.setattr(shutil, "which", lambda requested: f"/usr/bin/{requested}")
    assert core.resolve_command(name) == f"/usr/bin/{name}"
