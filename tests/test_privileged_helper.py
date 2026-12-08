import pytest

from diskstream import privileged_helper
from diskstream.core import Disk, DiskStreamError, Partition


def make_disk(*, mounted: bool = False) -> Disk:
    partitions = ()
    if mounted:
        partitions = (
            Partition(
                path="/dev/loop7p1",
                name="loop7p1",
                start_lba=2048,
                sectors=1024,
                size_bytes=512 * 1024,
                mountpoints=("/mnt/test",),
            ),
        )
    return Disk(
        path="/dev/loop7",
        name="loop7",
        size_bytes=1024 * 1024,
        logical_sector_size=512,
        physical_sector_size=512,
        device_type="loop",
        major_minor="7:7",
        serial="LOOP-TEST",
        partitions=partitions,
    )


def make_request(action: str = "read") -> dict:
    return {
        "action": action,
        "disk_path": "/dev/loop7",
        "sector_size": 512,
        "disk_size_bytes": 1024 * 1024,
        "start_lba": 8,
        "byte_count": 4096,
        "disk_major_minor": "7:7",
        "disk_serial": "LOOP-TEST",
        "disk_wwn": "",
    }


def stub_disk_checks(monkeypatch, disk: Disk) -> None:
    monkeypatch.setattr(privileged_helper, "enumerate_disks", lambda **_kwargs: [disk])
    monkeypatch.setattr(privileged_helper, "validate_disk_snapshot", lambda _disk: None)


def test_helper_validates_a_read_range(monkeypatch):
    disk = make_disk()
    stub_disk_checks(monkeypatch, disk)

    current, offset, count = privileged_helper._validate_request(make_request("read"))

    assert current.path == "/dev/loop7"
    assert offset == 8 * 512
    assert count == 4096


def test_helper_allows_write_only_to_unmounted_target(monkeypatch):
    disk = make_disk()
    stub_disk_checks(monkeypatch, disk)

    current, offset, count = privileged_helper._validate_request(make_request("write"))

    assert current is disk
    assert offset == 8 * 512
    assert count == 4096


def test_helper_rejects_write_to_disk_with_mounted_child(monkeypatch):
    stub_disk_checks(monkeypatch, make_disk(mounted=True))

    with pytest.raises(DiskStreamError, match="смонтирован"):
        privileged_helper._validate_request(make_request("write"))


def test_helper_rejects_unknown_device(monkeypatch):
    monkeypatch.setattr(privileged_helper, "enumerate_disks", lambda **_kwargs: [])
    monkeypatch.setattr(privileged_helper, "validate_disk_snapshot", lambda _disk: None)

    with pytest.raises(DiskStreamError, match="не найдено"):
        privileged_helper._validate_request(make_request())


def test_helper_rejects_unaligned_or_out_of_bounds_ranges(monkeypatch):
    stub_disk_checks(monkeypatch, make_disk())

    unaligned = make_request()
    unaligned["byte_count"] = 513
    with pytest.raises(DiskStreamError, match="кратен сектору"):
        privileged_helper._validate_request(unaligned)

    out_of_bounds = make_request()
    out_of_bounds["start_lba"] = 2048
    with pytest.raises(DiskStreamError, match="за пределы"):
        privileged_helper._validate_request(out_of_bounds)


def test_development_launcher_uses_project_python_helper(monkeypatch):
    import sys
    from pathlib import Path

    from diskstream.privileged import PrivilegedClient

    client = PrivilegedClient()
    monkeypatch.setattr(sys, "argv", [str(Path(__file__).resolve())])
    command = client._helper_command()

    assert command[0] == str(Path(sys.executable).absolute())
    assert Path(command[1]).name == "diskstream-privileged.py"
    assert Path(command[1]).is_file()


def test_compiled_launcher_uses_nuitka_process_exe_not_sys_executable(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    import diskstream.privileged as privileged
    from diskstream.privileged import PrivilegedClient

    binary = tmp_path / "diskstream"
    binary.write_text("compiled placeholder", encoding="utf-8")
    binary.chmod(0o755)
    missing_python = tmp_path / "python"
    monkeypatch.setattr(privileged, "__compiled__", SimpleNamespace(process_exe=str(binary)), raising=False)
    monkeypatch.setattr(sys, "executable", str(missing_python))
    monkeypatch.setattr(sys, "argv", [str(binary)])

    assert PrivilegedClient()._helper_command() == [str(binary.absolute()), "--diskstream-privileged-helper"]


def test_compiled_launcher_falls_back_to_argv0_when_nuitka_process_exe_is_unavailable(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    import diskstream.privileged as privileged
    from diskstream.privileged import PrivilegedClient

    binary = tmp_path / "diskstream"
    binary.write_text("compiled placeholder", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setattr(privileged, "__compiled__", SimpleNamespace(process_exe=None), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr(sys, "argv", [str(binary)])

    assert PrivilegedClient()._helper_command() == [str(binary.absolute()), "--diskstream-privileged-helper"]


def test_compiled_launcher_reports_missing_binary_instead_of_running_python(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    import diskstream.privileged as privileged
    from diskstream.core import DiskStreamError
    from diskstream.privileged import PrivilegedClient

    monkeypatch.setattr(privileged, "__compiled__", SimpleNamespace(process_exe=None), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "missing-diskstream")])

    with pytest.raises(DiskStreamError, match="исполняемый файл DiskStream"):
        PrivilegedClient()._helper_command()


def test_smb_password_is_not_stripped_but_control_chars_are_rejected():
    assert privileged_helper._field_text(
        {"password": "  secret with spaces  "}, "password", strip=False
    ) == "  secret with spaces  "
    with pytest.raises(DiskStreamError, match="управляющие символы"):
        privileged_helper._field_text(
            {"password": "secret\npassword"}, "password", strip=False
        )

def test_helper_required_commands_do_not_include_blockdev():
    assert privileged_helper._REQUIRED_HELPER_COMMANDS == ("dd", "lsblk")
