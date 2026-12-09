import pytest

from diskstream.core import DiskStreamError
from diskstream.windows_smb import normalize_smb_share


def test_normalize_smb_share():
    assert normalize_smb_share("//nas/archive") == r"\\nas\archive"
    assert normalize_smb_share(r"//nas\archive") == r"\\nas\archive"


@pytest.mark.parametrize("value", ["", "nas/archive", "//nas", "//nas/archive/folder", "//nas/../share", "//nas/share name"])
def test_normalize_smb_share_rejects_invalid_values(value):
    with pytest.raises(DiskStreamError):
        normalize_smb_share(value)


def test_preexisting_smb_connection_is_not_disconnected(monkeypatch):
    import diskstream.windows_smb as module

    class FakeFunction:
        def __init__(self, result=0):
            self.result = result
            self.calls = []
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            self.calls.append(args)
            return self.result

    cancel = FakeFunction(0)
    fake_mpr = type("FakeMpr", (), {"WNetCancelConnection2W": cancel})()
    monkeypatch.setattr(module.ctypes, "WinDLL", lambda *args, **kwargs: fake_mpr, raising=False)
    module._OWNED_CONNECTIONS.pop(r"\\nas\archive".casefold(), None)

    module.disconnect_smb("//nas/archive")

    assert cancel.calls == []


def test_owned_smb_connection_disconnect_is_not_forced(monkeypatch):
    import diskstream.windows_smb as module

    class FakeFunction:
        def __init__(self, result=0):
            self.result = result
            self.calls = []
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            self.calls.append(args)
            return self.result

    cancel = FakeFunction(0)
    fake_mpr = type("FakeMpr", (), {"WNetCancelConnection2W": cancel})()
    monkeypatch.setattr(module.ctypes, "WinDLL", lambda *args, **kwargs: fake_mpr, raising=False)
    key = r"\\nas\archive".casefold()
    module._OWNED_CONNECTIONS[key] = 1

    module.disconnect_smb("//nas/archive")

    assert len(cancel.calls) == 1
    assert cancel.calls[0][2] is False
    assert key not in module._OWNED_CONNECTIONS
