import os
from types import SimpleNamespace

import pytest

from diskstream import settings as settings_module
from diskstream.settings import Settings


def test_settings_are_saved_only_when_enabled(tmp_path):
    path = tmp_path / "DiskStream.ini"
    initial = Settings.load(path)
    assert initial == Settings()

    Settings("tools").save(path, initial)
    assert not path.exists()

    saved = Settings("tools", persistent=True)
    saved.save(path, initial)
    assert Settings.load(path) == saved

    Settings("other").save(path, saved)
    assert not path.exists()


def test_settings_do_not_overwrite_an_unrelated_ini(tmp_path):
    path = tmp_path / "DiskStream.ini"
    path.write_text("[Other]\nkey = value\n", encoding="utf-8")
    previous = Settings.load(path)

    with pytest.raises(ValueError, match="уже существует"):
        Settings("tools", persistent=True).save(path, previous)

    assert path.read_text(encoding="utf-8") == "[Other]\nkey = value\n"


def test_windows_tools_path_round_trips_alongside_legacy_xz(tmp_path):
    path = tmp_path / "DiskStream.ini"
    previous = Settings("legacy", persistent=True)
    previous.save(path, Settings())
    assert Settings.load(path) == previous
    updated = Settings("legacy", persistent=True, windows_tools_folder=r"C:\Мои программы %")
    updated.save(path, previous)
    assert Settings.load(path) == updated


@pytest.mark.parametrize("folder", ["..", "../outside", r"C:\tools", "sub/dir"])
def test_settings_accept_a_single_subdirectory(folder):
    with pytest.raises(ValueError, match="имя одного подкаталога"):
        Settings(folder)


def test_legacy_windows_xz_must_be_an_executable_in_the_configured_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(settings_module, "os", SimpleNamespace(name="nt", access=os.access, X_OK=os.X_OK))
    settings = Settings("my tools")
    assert Settings().xz_path(tmp_path) is None
    with pytest.raises(ValueError, match="XZ не найден"):
        settings.xz_path(tmp_path)
    folder = tmp_path / "my tools"
    folder.mkdir()
    executable = folder / "xz.exe"
    executable.touch(mode=0o755)
    assert settings.xz_path(tmp_path) == executable.resolve()
