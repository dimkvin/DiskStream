import sys

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("Linux terminal client", allow_module_level=True)

from diskstream import app, tui
from diskstream.core import Disk, Partition


class Screen:
    def __init__(self, keys):
        self.keys = iter(keys)
        self.text = []

    def getmaxyx(self):
        return 24, 80

    def erase(self):
        self.text.clear()

    def addnstr(self, y, x, text, limit, style):
        self.text.append(text[:limit])

    def timeout(self, value):
        pass

    def get_wch(self):
        return next(self.keys)


def test_terminal_route_and_password(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(tui.curses, "has_colors", lambda: False)
    monkeypatch.setattr(app, "settings_path", lambda: tmp_path / "DiskStream.ini")
    disk = Disk("/dev/example", "example", 2**30, 512, 4096)
    monkeypatch.setattr(app, "enumerate_disks", lambda **kwargs: [disk])
    qt = app.QApplication.instance() or app.QApplication([])
    window = app.MainWindow()
    screen = Screen([])
    terminal = tui.Terminal(screen)
    try:
        assert terminal.draw(window)[1] is window.read_source
        assert "ОТКУДА · ДИСК" in screen.text
        window.read_source.setCurrentIndex(1)
        window.source_password.setText("sensitive")
        terminal.draw(window)
        assert "sensitive" not in "".join(screen.text)
        window.set_mode("write")
        assert terminal.draw(window)[1] is window.storage_kind
        assert "КУДА · ДИСК" in screen.text
        assert window.disk_map._write_overlaps() == {}
    finally:
        window.close()


def test_terminal_theme_is_session_only_without_ini(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(tui.curses, "has_colors", lambda: False)
    ini = tmp_path / "DiskStream.ini"
    monkeypatch.setattr(app, "settings_path", lambda: ini)
    monkeypatch.setattr(app, "enumerate_disks", lambda **kwargs: [])
    qt = app.QApplication.instance() or app.QApplication([])
    window = app.MainWindow()
    screen = Screen([tui.curses.KEY_F5, tui.curses.KEY_F5, "q"])
    assert tui.Terminal(screen).loop(window) == 0
    assert window.settings.theme == "new-year"
    assert "❄" in "".join(screen.text)
    assert not ini.exists()


def test_terminal_partition_faces_and_write_range_are_separate(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(tui.curses, "has_colors", lambda: False)
    qt = app.QApplication.instance() or app.QApplication([])
    m = app.DiskMapWidget()
    m.set_disk(Disk("/dev/sda", "sda", 512000, 512, 4096, partitions=(
        Partition("/dev/sda1", "sda1", 1, 9, 4608),
        Partition("/dev/sda2", "sda2", 10, 800, 409600),
    )))
    screen = Screen([])
    terminal = tui.Terminal(screen)
    m.set_mode("write")
    m.set_write_range(9, 1)
    terminal.draw_map(m, 1, 77)
    tiles = [s for s in screen.text if s.startswith("▌")]
    assert len(tiles) == 2 and "sda1" in tiles[0] and "sda2" in tiles[1]
    assert any("╳" in line for line in screen.text)
    assert screen.text[-1] == "Перезапись: #1 sda1"
    screen.erase()
    m.set_write_range(810, 190)
    terminal.draw_map(m, 1, 77)
    assert not any("╳" in line for line in screen.text)


@pytest.mark.parametrize("keys, accepted", [
    (["\n"], False), (["\x1b"], False), (["y", "\x1b"], False),
    ([tui.curses.KEY_NPAGE, "y"], True),
])
def test_confirmation_requires_explicit_choice_after_last_page(monkeypatch, keys, accepted):
    monkeypatch.setattr(tui.curses, "has_colors", lambda: False)
    screen = Screen(keys)
    terminal = tui.Terminal(screen)
    assert terminal.notice("Запись", "Предупреждение\n" * 25, confirm=True) is accepted
