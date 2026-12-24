import pytest

from diskstream.core import Disk, DiskStreamError, Partition, windows_write_target_block_reason
from diskstream.windows_devices import (
    build_windows_dd_command,
    choose_dd_block_size,
    disks_backing_path,
    parse_windows_disk_payload,
    physical_drive_number,
)


def sample_payload():
    return [
        {
            "Number": 2,
            "Size": 64 * 1024**3,
            "LogicalSectorSize": 512,
            "PhysicalSectorSize": 4096,
            "FriendlyName": "USB SSD",
            "SerialNumber": "SERIAL-2",
            "UniqueId": "WWN-2",
            "BusType": "USB",
            "PartitionStyle": "GPT",
            "IsReadOnly": False,
            "IsOffline": False,
            "IsBoot": False,
            "IsSystem": False,
            "Partitions": [
                {
                    "Number": 1,
                    "Offset": 1024 * 1024,
                    "Size": 16 * 1024**3,
                    "Type": "Basic",
                    "GptType": "{basic-data}",
                    "FileSystem": "NTFS",
                    "Label": "DATA",
                    "VolumePath": "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\",
                    "Mountpoints": ["E:"],
                },
                {
                    "Number": 2,
                    "Offset": 17 * 1024**3,
                    "Size": 8 * 1024**3,
                    "Type": "Basic",
                    "GptType": "{basic-data}",
                    "FileSystem": "exFAT",
                    "Label": "MEDIA",
                    "VolumePath": "\\\\?\\Volume{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}\\",
                    "Mountpoints": ["C:\\mount\\media\\"],
                },
            ],
        }
    ]


def test_parse_windows_disk_payload_keeps_geometry_and_volume_information():
    disks = parse_windows_disk_payload(sample_payload())
    assert len(disks) == 1
    disk = disks[0]
    assert disk.path == r"\\.\PhysicalDrive2"
    assert disk.size_bytes == 64 * 1024**3
    assert disk.logical_sector_size == 512
    assert disk.physical_sector_size == 4096
    assert disk.partition_table == "gpt"
    assert disk.removable is True
    assert disk.serial == "SERIAL-2"
    assert disk.partitions[0].start_lba == (1024 * 1024) // 512
    assert disk.partitions[0].volume_path.endswith("123456789abc}\\")
    assert disk.partitions[1].mountpoints == ("C:\\mount\\media\\",)


def test_parse_windows_disk_marks_boot_and_system_flags():
    payload = sample_payload()
    payload[0]["IsBoot"] = True
    payload[0]["IsSystem"] = True
    disk = parse_windows_disk_payload(payload)[0]
    assert disk.is_boot is True
    assert disk.is_system is True


def test_parse_windows_disk_accepts_single_object_response():
    disk = parse_windows_disk_payload(sample_payload())[0]
    assert disk.transport == "USB"


def test_physical_drive_number_accepts_only_physical_disk_paths():
    assert physical_drive_number(r"\\.\PhysicalDrive12") == 12
    for path in (r"\\.\PhysicalDrive", r"\\.\PhysicalDrive1\Partition1", "E:\\", "/dev/sda"):
        with pytest.raises(DiskStreamError):
            physical_drive_number(path)


def test_choose_dd_block_size_is_sector_aligned_and_capped():
    assert choose_dd_block_size(512, 1024 * 1024, 4 * 1024 * 1024) == 1024 * 1024
    assert choose_dd_block_size(4096, 4096, 4096 * 3) == 4096
    with pytest.raises(DiskStreamError):
        choose_dd_block_size(4096, 1, 4096)


def test_windows_dd_commands_use_block_offsets_for_read_and_write():
    read = build_windows_dd_command(
        r"C:\DiskStream\vendor_tools\dd.exe", "read", r"\\.\PhysicalDrive2", 512,
        1024 * 1024, 4 * 1024 * 1024,
    )
    assert read == [
        r"C:\DiskStream\vendor_tools\dd.exe",
        r"if=\\.\PhysicalDrive2", "of=-", "bs=1048576", "skip=1", "count=4",
    ]
    write = build_windows_dd_command(
        "dd.exe", "write", r"\\.\PhysicalDrive2", 512,
        2 * 1024 * 1024, 4 * 1024 * 1024,
    )
    assert write == [
        "dd.exe", "if=-", r"of=\\.\PhysicalDrive2", "bs=1048576", "seek=2", "count=4"
    ]


def _disk_payload(number: int, serial: str, mountpoint: str, volume: str):
    return {
        "Number": number,
        "Size": 100 * 1024**2,
        "LogicalSectorSize": 512,
        "PhysicalSectorSize": 512,
        "FriendlyName": f"Disk {number}",
        "SerialNumber": serial,
        "UniqueId": serial,
        "BusType": "USB",
        "PartitionStyle": "GPT",
        "IsReadOnly": False,
        "IsOffline": False,
        "IsBoot": False,
        "IsSystem": False,
        "Partitions": [
            {
                "Number": 1,
                "Offset": 0,
                "Size": 50 * 1024**2,
                "VolumePath": volume,
                "Mountpoints": [mountpoint],
            }
        ],
    }


def test_windows_path_backing_uses_longest_mount_path():
    disks = parse_windows_disk_payload(
        [
            _disk_payload(0, "A", "C:\\", "\\\\?\\Volume{system}\\"),
            _disk_payload(1, "B", "C:\\Mount\\Data\\", "\\\\?\\Volume{mounted}\\"),
        ]
    )
    disk_a, disk_b = disks
    assert disks_backing_path("C:\\Users\\Public\\backup", [disk_a, disk_b]) == {disk_a.path}
    assert disks_backing_path("C:\\Mount\\Data\\backup", [disk_a, disk_b]) == {disk_b.path}
    assert disks_backing_path(r"\\server\share\backup", [disk_a, disk_b]) == set()


def test_windows_parser_does_not_count_volume_guid_paths_as_mountpoints():
    payload = sample_payload()
    payload[0]["Partitions"] = payload[0]["Partitions"][:1]
    payload[0]["Partitions"][0]["Mountpoints"] = [
        "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\",
    ]
    disk = parse_windows_disk_payload(payload)[0]
    assert disk.partitions[0].volume_path
    assert disk.partitions[0].mountpoints == ()
    assert disk.has_mounted_partitions is False


def test_windows_write_guard_rejects_dynamic_disk_metadata_and_storage_spaces():
    base = Disk(
        path=r"\\.\PhysicalDrive2", name="PhysicalDrive2", size_bytes=1024 * 1024,
        logical_sector_size=512, physical_sector_size=512,
    )
    assert windows_write_target_block_reason(base) is None

    ldm_disk = Disk(
        **{**base.__dict__, "partitions": (
            Partition("partition", "LDM", 2048, 1024, 512 * 1024, part_type="{af9b60a0-1431-4f62-bc68-3311714a69ad}"),
        )}
    )
    assert "LDM" in (windows_write_target_block_reason(ldm_disk) or "")

    spaces_disk = Disk(**{**base.__dict__, "transport": "Spaces"})
    assert "Storage Spaces" in (windows_write_target_block_reason(spaces_disk) or "")

    boot_disk = Disk(**{**base.__dict__, "is_boot": True})
    assert "загрузочным" in (windows_write_target_block_reason(boot_disk) or "")


def test_powershell_enumerator_filters_volume_guid_paths_from_mountpoints():
    from diskstream.windows_devices import _POWERSHELL_SCRIPT

    assert "Volume GUID paths identify the volume but are not user mount" in _POWERSHELL_SCRIPT
    assert r"-notmatch '^\\\\\?\\Volume\{[^}]+\}\\?$'" in _POWERSHELL_SCRIPT


def test_wmi_enumerator_filters_volume_guid_paths_from_mountpoints():
    from diskstream.windows_devices import _WMI_POWERSHELL_SCRIPT

    assert "Volume GUID paths identify the volume but are not user mount" in _WMI_POWERSHELL_SCRIPT
    assert "MSFT_Disk" in _WMI_POWERSHELL_SCRIPT
    assert "Get-WmiObject" in _WMI_POWERSHELL_SCRIPT
    assert "Get-Disk" not in _WMI_POWERSHELL_SCRIPT


def test_powershell_payload_falls_back_to_wmi_when_storage_module_is_unavailable(monkeypatch):
    from diskstream import windows_devices

    calls = []

    def fake_run(script):
        calls.append(script)
        if len(calls) == 1:
            raise DiskStreamError("Get-Disk : не распознано как имя командлета")
        return sample_payload()

    monkeypatch.setattr(windows_devices, "_run_powershell_script", fake_run)

    assert windows_devices._powershell_payload() == sample_payload()
    assert len(calls) == 2
    assert "Get-Disk" in calls[0]
    assert "MSFT_Disk" in calls[1]


def test_powershell_output_parser_builds_disk_payload_with_escaped_fields():
    from diskstream.windows_devices import _parse_powershell_output

    output = "\n".join(
        [
            "DISK\t2\t68719476736\t512\t4096\tUSB\\tSSD\tSERIAL-2\tWWN-2\tUSB\tGPT\tFalse\tFalse\tTrue\tFalse",
            "PART\t2\t1\t1048576\t17179869184\tGPT\t{basic-data}\tNTFS\tDATA\t\\\\\\\\?\\\\Volume{123}\\\\",
            "MNT\t2\t1\tE:\\",
            "MNT\t2\t1\tC:\\mount\\\\media\\",
        ]
    )

    payload = _parse_powershell_output(output)

    assert payload == [
        {
            "Number": 2,
            "Size": 68719476736,
            "LogicalSectorSize": 512,
            "PhysicalSectorSize": 4096,
            "FriendlyName": "USB\tSSD",
            "SerialNumber": "SERIAL-2",
            "UniqueId": "WWN-2",
            "BusType": "USB",
            "PartitionStyle": "GPT",
            "IsReadOnly": False,
            "IsOffline": False,
            "IsBoot": True,
            "IsSystem": False,
            "Partitions": [
                {
                    "Number": 1,
                    "Offset": 1048576,
                    "Size": 17179869184,
                    "Type": "GPT",
                    "GptType": "{basic-data}",
                    "FileSystem": "NTFS",
                    "Label": "DATA",
                    "VolumePath": "\\\\?\\Volume{123}\\",
                    "Mountpoints": ["E:\\", "C:\\mount\\media\\"],
                }
            ],
        }
    ]
    assert _parse_powershell_output("") == []


def test_wmi_and_storage_scripts_avoid_convertto_json_for_winpe():
    from diskstream.windows_devices import _POWERSHELL_SCRIPT, _WMI_POWERSHELL_SCRIPT

    for script in (_POWERSHELL_SCRIPT, _WMI_POWERSHELL_SCRIPT):
        assert "ConvertTo-Json" not in script
        assert "Write-DsDisks $disks" in script


def test_powershell_error_clixml_is_shown_as_readable_text():
    from diskstream.windows_devices import _clean_powershell_error

    raw = (
        '#< CLIXML\r\n<Objs Version="1.1.0.1"><Obj S="progress"></Obj>'
        '<S S="Error">Get-Disk : не распознано&lt;x&gt;</S>'
        '<S S="Error">_x000D__x000A_+ CategoryInfo : ObjectNotFound</S></Objs>'
    )

    assert _clean_powershell_error(raw) == "Get-Disk : не распознано<x>\r\n+ CategoryInfo : ObjectNotFound"
    assert _clean_powershell_error("  обычная ошибка  ") == "обычная ошибка"
