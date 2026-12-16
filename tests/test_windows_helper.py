import hashlib
import os

import pytest

from diskstream.core import Disk, DiskStreamError, Partition
from diskstream.windows_helper import _volume_paths_for_disk
from diskstream.windows_privileged import WindowsPrivilegedSession, _decode_frame


@pytest.mark.parametrize(
    ("same_digest", "approved", "client_waiting", "expected_error"),
    [
        (False, True, True, "изменился"),
        (True, False, True, "отменён"),
        (True, True, False, "больше не ожидается"),
        (True, True, True, None),
    ],
)
def test_external_dd_requires_matching_file_native_approval_and_live_client(
    monkeypatch, tmp_path, same_digest, approved, client_waiting, expected_error,
):
    from diskstream import windows_helper

    executable = tmp_path / "dd.exe"
    executable.write_bytes(b"selected executable")
    digest = hashlib.sha256(executable.read_bytes() if same_digest else b"old executable").hexdigest()
    request = {"external_dd": {"path": str(executable), "sha256": digest}}
    prompts = []
    events = []
    opened = []

    class Connection:
        def poll(self, _timeout):
            return client_waiting

    def open_executable(path):
        fd = os.open(path, os.O_RDONLY)
        opened.append(fd)
        return fd

    def confirm(path, sha256, _disk, _reading):
        prompts.append((path, sha256))
        return approved

    monkeypatch.setattr(windows_helper, "open_locked_executable_fd", open_executable)
    monkeypatch.setattr(windows_helper, "_confirm_external_dd", confirm)
    monkeypatch.setattr(windows_helper, "_send_json", lambda _connection, **event: events.append(event))
    monkeypatch.setattr(windows_helper, "_receive_frame", lambda _connection: (
        "json", {"action": "start_external_dd", "token": events[-1]["token"]},
    ))
    operation = windows_helper._dd_for_operation(Connection(), request, None, reading=True)
    if expected_error:
        with pytest.raises(DiskStreamError, match=expected_error), operation:
            pytest.fail("Запуск внешнего DD не должен быть разрешён")
    else:
        with operation as path:
            assert path == str(executable.resolve())
            assert os.fstat(opened[-1]).st_size == executable.stat().st_size
    assert prompts == ([(executable.resolve(), digest)] if same_digest else [])
    assert [event["event"] for event in events] == (["external_dd_approved"] if same_digest and approved else [])
    with pytest.raises(OSError):
        os.fstat(opened[-1])

def _disk(partition: Partition) -> Disk:
    return Disk(
        path=r"\\.\PhysicalDrive2",
        name="PhysicalDrive2",
        size_bytes=1024 * 1024,
        logical_sector_size=512,
        physical_sector_size=512,
        partitions=(partition,),
    )


def test_windows_helper_frame_protocol_decodes_data_and_json():
    assert _decode_frame(b"Dpayload") == ("data", b"payload")
    assert _decode_frame(b"E") == ("eof", b"")
    assert _decode_frame(b'J{"event":"ready"}') == ("json", {"event": "ready"})


def test_volume_paths_use_guid_volume_path_when_available():
    volume_path = "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\"
    disk = _disk(
        Partition(
            path="partition", name="Partition 1", start_lba=2048, sectors=1024,
            size_bytes=512 * 1024, filesystem="NTFS", mountpoints=("E:\\",), volume_path=volume_path,
        )
    )
    expected = r"\\?\Volume{12345678-1234-1234-1234-123456789abc}"
    assert _volume_paths_for_disk(disk) == {expected.casefold(): expected}


def test_volume_paths_can_fall_back_to_drive_letter():
    disk = _disk(
        Partition(
            path="partition", name="Partition 1", start_lba=2048, sectors=1024,
            size_bytes=512 * 1024, filesystem="NTFS", mountpoints=("E:\\",),
        )
    )
    assert _volume_paths_for_disk(disk) == {r"\\.\E:".casefold(): r"\\.\E:"}


def test_volume_paths_refuse_unresolvable_folder_mounted_volume():
    disk = _disk(
        Partition(
            path="partition", name="Partition 1", start_lba=2048, sectors=1024,
            size_bytes=512 * 1024, filesystem="NTFS", mountpoints=("C:\\mount\\disk",),
        )
    )
    with pytest.raises(DiskStreamError, match="(?i)не удалось определить"):
        _volume_paths_for_disk(disk)


def test_uac_session_does_not_reap_a_live_ready_helper(monkeypatch):
    import diskstream.windows_privileged as module

    session = WindowsPrivilegedSession()
    session._state = "ready"
    session._process_handle = 123
    actions = []
    monkeypatch.setattr(module, "_terminate_and_wait", lambda *args, **kwargs: actions.append("terminate"))
    monkeypatch.setattr(module, "_close_process_handle", lambda handle: actions.append(("close", handle)))

    session._reap_previous_process()

    assert actions == []
    assert session._process_handle == 123


def test_uac_session_reaps_failed_helper_before_retry(monkeypatch):
    import diskstream.windows_privileged as module

    session = WindowsPrivilegedSession()
    session._state = "failed"
    session._process_handle = 123
    actions = []
    monkeypatch.setattr(module, "_terminate_and_wait", lambda handle, **kwargs: actions.append(("terminate", handle)))
    monkeypatch.setattr(module, "_close_process_handle", lambda handle: actions.append(("close", handle)))

    session._reap_previous_process()

    assert actions == [("terminate", 123), ("close", 123)]
    assert session._process_handle is None


def test_dd_helper_stop_terminates_running_external_process():
    from diskstream.windows_helper import _stop_dd

    class FakeProcess:
        def __init__(self):
            self.terminated = False
            self.waited = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            self.waited = True
            return 0

    process = FakeProcess()
    _stop_dd(process)
    assert process.terminated is True
    assert process.waited is True



def test_onefile_uac_helper_uses_original_exe_from_argv_when_compiled_path_missing(tmp_path, monkeypatch):
    import sys
    import types
    import diskstream.windows_privileged as module

    executable = tmp_path / "DiskStream.exe"
    executable.write_bytes(b"stub")
    monkeypatch.setattr(module, "__compiled__", types.SimpleNamespace(process_exe=None), raising=False)
    monkeypatch.setattr(sys, "argv", [str(executable)])

    session = WindowsPrivilegedSession()
    session._pipe_name = r"\\.\pipe\DiskStream-test"
    session._auth_key = b"x" * 32
    target, arguments, working_directory = session._helper_target()

    assert target == str(executable)
    assert arguments == ["--diskstream-windows-helper", session._pipe_name, (b"x" * 32).hex(), str(__import__("os").getpid())]
    assert working_directory == str(tmp_path)


def test_source_uac_helper_uses_base_python_instead_of_venv_launcher(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    base_python = tmp_path / "python.exe"
    monkeypatch.setattr(sys, "executable", str(tmp_path / ".venv" / "Scripts" / "python.exe"))
    monkeypatch.setattr(sys, "_base_executable", str(base_python))
    monkeypatch.setattr(sys, "argv", ["diskstream"])
    session = WindowsPrivilegedSession()
    session._pipe_name = r"\\.\pipe\DiskStream-test"
    session._auth_key = b"x" * 32

    target, arguments, _ = session._helper_target()

    assert target == str(base_python)
    assert Path(arguments[0]).name == "diskstream-windows.py"


def test_dd_write_coalesces_short_pipe_frames_into_full_records():
    from diskstream.windows_helper import _write_dd_blocks

    class FakeStream:
        def __init__(self):
            self.writes = []

        def write(self, data):
            self.writes.append(bytes(data))
            return len(data)

    pending = bytearray()
    stream = FakeStream()
    _write_dd_blocks(stream, pending, b"abc", 4)
    assert stream.writes == []
    _write_dd_blocks(stream, pending, b"defghij", 4)
    assert stream.writes == [b"abcd", b"efgh"]
    assert pending == b"ij"
    _write_dd_blocks(stream, pending, b"kl", 4)
    assert stream.writes == [b"abcd", b"efgh", b"ijkl"]
    assert pending == b""


def test_windows_helper_rejects_a_pipe_owned_by_another_gui_process(monkeypatch):
    import diskstream.windows_helper as module

    class FakeConnection:
        def fileno(self):
            return 123

    monkeypatch.setattr(module, "_named_pipe_server_pid", lambda handle: 4321)
    with pytest.raises(DiskStreamError, match="другому процессу"):
        module.verify_pipe_server(FakeConnection(), expected_pid=9876)


def test_windows_helper_accepts_the_expected_gui_process(monkeypatch):
    import diskstream.windows_helper as module

    class FakeConnection:
        def fileno(self):
            return 123

    monkeypatch.setattr(module, "_named_pipe_server_pid", lambda handle: 9876)
    module.verify_pipe_server(FakeConnection(), expected_pid=9876)


def test_raw_partition_is_not_opened_as_a_filesystem_volume():
    disk = _disk(
        Partition(
            path="partition", name="RAW data", start_lba=2048, sectors=1024,
            size_bytes=512 * 1024, filesystem="", mountpoints=(),
        )
    )
    assert _volume_paths_for_disk(disk) == {}


def test_formatted_but_unmounted_volume_does_not_need_a_lock_handle():
    disk = _disk(
        Partition(
            path="partition", name="Unmounted NTFS", start_lba=2048, sectors=1024,
            size_bytes=512 * 1024, filesystem="NTFS", mountpoints=(), volume_path="",
        )
    )
    assert _volume_paths_for_disk(disk) == {}
