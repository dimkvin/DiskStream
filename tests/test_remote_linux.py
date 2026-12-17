import lzma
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
        def disks(self):
            return [disk]

        def read_command(self, path):
            assert path == disk.path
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
