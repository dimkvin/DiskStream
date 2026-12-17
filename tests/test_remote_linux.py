import lzma
import subprocess
import sys

import pytest

from diskstream.core import Disk, DiskStreamError, resolve_command
from diskstream.remote_linux import LinuxSSHSource
from diskstream.worker import OperationSpec, OperationWorker


def test_ssh_source_uses_no_tty_and_only_reads_a_whole_disk(monkeypatch):
    monkeypatch.setattr("diskstream.remote_linux.resolve_command", lambda _: "ssh")
    source = LinuxSSHSource("rk3399", "backup", 2222)
    command = source.read_command("/dev/mmcblk0")

    assert command[:4] == ["ssh", "-T", "-p", "2222"]
    assert command[-3:-1] == ["--", "backup@rk3399"]
    assert 'dd if="$1" bs=1048576' in command[-1]
    assert " of=" not in command[-1]
    with pytest.raises(DiskStreamError):
        source.read_command("/dev/mmcblk0; exit")


@pytest.mark.parametrize(("size", "valid"), [(4096, True), (2048, False), (4097, False)])
def test_ssh_stream_publishes_only_exact_size_without_local_privileges(tmp_path, size, valid):
    xz = resolve_command("xz")
    if not xz:
        pytest.skip("XZ is needed to exercise the stream")
    disk = Disk("/dev/mmcblk0", "mmcblk0", 4096, 512, 512)

    class Source:
        password = ""

        def disks(self, client=None):
            assert client is None
            return [disk]

        def read_command(self, path, *, freeze=False):
            assert path == disk.path
            assert freeze is False
            return [sys.executable, "-c", f"import sys; sys.stdout.buffer.write(b'x' * {size})"]

    # No local privileged client is required for a remote read.
    final = tmp_path / "rk3399.img.xz"
    final.write_bytes(b"previous image")
    worker = OperationWorker(OperationSpec(
        direction="read", disk_path=disk.path, sector_size=512,
        disk_size_bytes=4096, start_lba=0, end_lba_inclusive=7,
        storage_kind="local", directory=str(tmp_path), filename=final.name,
        linux_source=Source(), xz_command=xz,
    ), None)
    worker.run()

    assert worker.success == valid, worker.message
    assert list(tmp_path.iterdir()) == [final]
    if valid:
        assert lzma.decompress(final.read_bytes()) == b"x" * 4096
    else:
        assert final.read_bytes() == b"previous image"


def test_password_read_takes_sudo_password_from_stdin_not_argv():
    script = LinuxSSHSource.disk_read_script("/dev/mmcblk0", sudo_password=True)

    assert 'dd if="$1" bs=1048576' in script
    assert "sudo -S -p ''" in script
    assert "read -r pw" in script
    assert "exec sudo -n dd" in script
    assert "sudo -S" not in LinuxSSHSource.disk_read_script("/dev/mmcblk0")


def test_password_is_hidden_from_repr():
    assert "secret" not in repr(LinuxSSHSource("rk3399", "user", 22, "secret"))


class FakeChannel:
    def __init__(self, stdout=b"", stderr=b"", status=0):
        self._stdout = [stdout[i:i + 4] for i in range(0, len(stdout), 4)]
        self._stderr = bytearray(stderr)
        self._status = status

    def recv_ready(self):
        return bool(self._stdout)

    def recv(self, size):
        return self._stdout.pop(0)

    def recv_stderr_ready(self):
        return bool(self._stderr)

    def recv_stderr(self, size):
        chunk = bytes(self._stderr[:size])
        del self._stderr[:size]
        return chunk

    def exit_status_ready(self):
        return not self._stdout

    @property
    def eof_received(self):
        return True

    @property
    def closed(self):
        return False

    def recv_exit_status(self):
        return self._status


def test_channel_output_streams_data_and_reports_sudo_failure():
    from diskstream.remote_linux import RemoteCommandError, _channel_output
    from threading import Event

    assert b"".join(_channel_output(FakeChannel(b"image data"), Event(), 5)) == b"image data"
    with pytest.raises(RemoteCommandError, match="sudo"):
        list(_channel_output(FakeChannel(stderr=b"Sorry, try again.", status=1), Event(), 5))


def test_password_disk_scan_does_not_send_a_secret_to_lsblk():
    from contextlib import nullcontext
    from types import SimpleNamespace

    channel = FakeChannel(b'{"blockdevices": []}')
    commands = []
    channel.exec_command = commands.append
    channel.settimeout = lambda timeout: None
    channel.shutdown_write = lambda: None
    transport = SimpleNamespace(open_session=lambda **kwargs: nullcontext(channel))
    client = SimpleNamespace(get_transport=lambda: transport)

    assert LinuxSSHSource("rk3399", "user", password="secret").disks(client=client) == []
    assert len(commands) == 1
    assert commands[0].startswith("lsblk ")


def test_freeze_read_wraps_dd_with_freeze_and_thaw():
    inner = LinuxSSHSource.freeze_read_script()

    assert 'dd if="$disk" bs=1048576' in inner
    assert '"$fz" --freeze "$target"' in inner
    assert '"$fz" --unfreeze "$t"' in inner
    assert "trap unfreeze_all EXIT HUP INT TERM" in inner
    assert "findmnt" in inner

    key_script, key_inner = LinuxSSHSource._disk_read_parts("/dev/mmcblk0", freeze=True)
    assert key_inner == inner
    assert 'sudo -n sh -c "$2"' in key_script
    password_script, password_inner = LinuxSSHSource._disk_read_parts(
        "/dev/mmcblk0", sudo_password=True, freeze=True,
    )
    assert password_inner == inner
    assert "sudo -S -p '' sh -c \"$2\"" in password_script
    shell = LinuxSSHSource.disk_read_shell("/dev/mmcblk0", sudo_password=True, freeze=True)
    assert "secret" not in shell and "--freeze" in shell


def test_password_source_rejects_bad_port():
    from threading import Event

    with pytest.raises(DiskStreamError, match="порт"):
        next(LinuxSSHSource("rk3399", "user", 0, "secret").password_stream("true", Event()))


def test_port_field_is_plain_line_edit_with_validator(monkeypatch, tmp_path):
    from PySide6.QtGui import QValidator
    from PySide6.QtWidgets import QApplication, QLineEdit

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr("diskstream.app.settings_path", lambda: tmp_path / "DiskStream.ini")
    monkeypatch.setattr("diskstream.app.enumerate_disks", lambda **_options: [])
    from diskstream import app

    window = app.MainWindow()
    try:
        assert type(window.source_port) is QLineEdit
        assert type(window.ssh_port) is QLineEdit
        assert window.source_port.text() == "22"
        validator = window.source_port.validator()
        assert validator is not None
        assert validator.validate("22", 0)[0] == QValidator.State.Acceptable
        assert validator.validate("70000", 0)[0] != QValidator.State.Acceptable
        assert validator.validate("abc", 0)[0] == QValidator.State.Invalid
        assert window.source_freeze.isChecked() is False
    finally:
        window.close()


def test_freeze_script_freezes_each_device_once_and_skips_unsupported(tmp_path):
    import os

    inner = LinuxSSHSource.freeze_read_script()
    assert "MAJ:MIN,TARGET,FSTYPE,OPTIONS" in inner
    assert "vfat" not in inner
    assert '" $seen "' in inner
    assert "Пропущена заморозка" in inner

    log = tmp_path / "log"
    (tmp_path / "findmnt").write_text(
        "#!/bin/sh\n"
        "cat <<'LIST'\n"
        "179:2 / ext4 rw,relatime\n"
        "179:2 /var/log.hdd ext4 rw,relatime\n"
        "179:1 /boot vfat rw,relatime\n"
        "179:3 /mnt/ro ext4 ro,relatime\n"
        "LIST\n"
    )
    (tmp_path / "fsfreeze").write_text(
        f'#!/bin/sh\necho "$@" >> "{log}"\nexit 0\n'
    )
    (tmp_path / "dd").write_text("#!/bin/sh\nprintf image\nexit 0\n")
    for name in ("findmnt", "fsfreeze", "dd"):
        (tmp_path / name).chmod(0o755)

    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}")
    # All disk I/O is mocked; let the script use the fixture directory as its device.
    inner = inner.replace('test -b "$disk"', 'test -d "$disk"', 1)
    result = subprocess.run(["sh", "-c", inner, "diskstream-inner", str(tmp_path)], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "image"
    assert log.read_text().splitlines() == ["--freeze /", "--unfreeze /"]


def test_channel_output_reports_dropped_connection_distinctly():
    from threading import Event

    from diskstream.remote_linux import _channel_output

    with pytest.raises(DiskStreamError, match="разорвано"):
        list(_channel_output(
            FakeChannel(stderr="Пропущена заморозка /boot (vfat); чтение продолжится.".encode(), status=-1),
            Event(), 5,
        ))


def test_password_stream_reports_transport_exception_without_message():
    from contextlib import nullcontext
    from threading import Event
    from types import SimpleNamespace

    from cryptography.exceptions import InvalidTag

    channel = FakeChannel(b"data", status=-1)
    channel.settimeout = lambda timeout: None
    channel.exec_command = lambda command: None
    channel.shutdown_write = lambda: None
    transport = SimpleNamespace(
        open_session=lambda **kwargs: nullcontext(channel),
        get_exception=InvalidTag,
    )
    client = SimpleNamespace(get_transport=lambda: transport)
    source = LinuxSSHSource("rk3399", "user", password="secret")

    with pytest.raises(DiskStreamError, match=r"до разрыва: 4 байт\.\nПричина SSH: InvalidTag"):
        list(source.password_stream("read", Event(), client=client))


class FakeClient:
    def __init__(self, active=True):
        self.active = active
        self.closed = False

    def get_transport(self):
        return self

    def is_active(self):
        return self.active and not self.closed

    def close(self):
        self.closed = True


def test_source_scan_connects_once_and_returns_the_same_client():
    from diskstream.app import SourceDiskScan

    disk = Disk("/dev/mmcblk0", "mmcblk0", 4096, 512, 512)
    client = FakeClient()

    class Source:
        password = "secret"
        target = "user@rk3399"

        def connect(self):
            return client

        def disks(self, client=None):
            assert client is self_client
            return [disk]

    source = Source()
    self_client = client
    scan = SourceDiskScan(source)
    scan.run()
    assert scan.error == ""
    assert scan.client is client
    assert scan.disks == [disk]
    assert client.closed is False


def test_read_reuses_supplied_ssh_client_and_leaves_it_open(tmp_path):
    xz = resolve_command("xz")
    if not xz:
        pytest.skip("XZ is needed to exercise the stream")
    disk = Disk("/dev/mmcblk0", "mmcblk0", 4096, 512, 512)
    client = FakeClient()
    seen = []

    class Source:
        password = "secret"
        target = "user@rk3399"

        def disks(self, client=None):
            assert client is expected
            return [disk]

        def disk_read_shell(self, path, *, sudo_password=False, freeze=False):
            assert path == disk.path
            assert sudo_password is True
            assert freeze is False
            return "shell"

        def password_stream(self, command, cancel, *, stdin_secret="", client=None):
            assert command == "shell"
            assert stdin_secret == "secret"
            assert client is expected
            seen.append(client)
            yield b"x" * 4096

    expected = client
    final = tmp_path / "rk3399.img.xz"
    worker = OperationWorker(OperationSpec(
        direction="read", disk_path=disk.path, sector_size=512,
        disk_size_bytes=4096, start_lba=0, end_lba_inclusive=7,
        storage_kind="local", directory=str(tmp_path), filename=final.name,
        linux_source=Source(), source_client=client, xz_command=xz,
    ), None)
    worker.run()
    assert worker.success, worker.message
    assert seen == [client]
    assert client.closed is False
    assert lzma.decompress(final.read_bytes()) == b"x" * 4096


class FakeHostKey:
    def get_name(self):
        return "ssh-ed25519"

    def get_base64(self):
        return "AAAAC3NzaC1lZDI1NTE5AAAAITest"

    def asbytes(self):
        return b"test-host-key"


def test_unknown_host_key_reports_fingerprint_and_is_saved_after_accept(monkeypatch, tmp_path):
    import base64
    import hashlib

    from diskstream.remote_linux import UnknownHostKeyError

    monkeypatch.setenv("HOME", str(tmp_path))
    source = LinuxSSHSource("rk3399", "user", 2222, "secret")
    error = UnknownHostKeyError("[rk3399]:2222", FakeHostKey())

    expected = "SHA256:" + base64.b64encode(
        hashlib.sha256(b"test-host-key").digest()
    ).decode("ascii").rstrip("=")
    assert error.host == "[rk3399]:2222"
    assert error.key_type == "ssh-ed25519"
    assert error.fingerprint == expected

    source.remember_host_key(error)
    source.remember_host_key(error)
    known_hosts = (tmp_path / ".ssh" / "known_hosts").read_text(encoding="utf-8")
    assert known_hosts.splitlines() == [
        "[rk3399]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest",
    ]
