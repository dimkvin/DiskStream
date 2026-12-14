import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QPushButton, QVBoxLayout

from diskstream import app
from diskstream.core import Disk, Partition


@pytest.mark.skipif(os.name == "nt", reason="Linux XZ picker")
def test_linux_xz_picker_changes_the_executable_used_by_the_app(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "settings_path", lambda: tmp_path / "DiskStream.ini")
    monkeypatch.setattr(app, "enumerate_disks", lambda **_options: [])
    executable = tmp_path / "custom xz"
    executable.touch(mode=0o755)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(executable), ""))
    window = app.MainWindow()
    try:
        dialog = QDialog(window)
        settings = window._linux_xz_settings(dialog, QVBoxLayout(dialog))
        choose, reset = dialog.findChildren(QPushButton)
        choose.click()
        selected = settings(True)
        assert window._xz_command(selected) == str(executable.resolve())
        selected.save(window.settings_file, window.settings)
        assert app.Settings.load(window.settings_file) == selected
        reset.click()
        assert settings(True).xz_path(tmp_path) is None
    finally:
        window.close()


def test_main_window_keeps_both_forms_open_and_footer_outside_scroll(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "settings_path", lambda: tmp_path / "DiskStream.ini")
    disk = Disk("/dev/example", "Example disk", 2**30, 512, 4096)
    monkeypatch.setattr(app, "enumerate_disks", lambda **_options: [disk])
    window = app.MainWindow()
    try:
        window.resize(1120, 1100)
        window.show()
        qt.processEvents()
        assert window.storage_group.content.isVisible()
        assert window.operation_group.content.isVisible()
        assert window.storage_group.y() < window.operation_group.y()
        assert window.forms_scroll.verticalScrollBar().maximum() == 0
        assert window.mode_switch.geometry().bottom() < window.forms_scroll.y()
        assert window.start_button.text() == "Создать образ"
        assert window.image_label.text() == "Новый образ:"
        assert window.title_bar.settings_button.isVisible()
        assert window.title_bar.settings_button.x() < window.title_bar.close_button.x()
        assert not window.log.isVisible()

        map_height = window.disk_map.height()
        window.local_page[1].setText(str(tmp_path))
        window.write_button.click()
        qt.processEvents()
        assert window.start_button.text() == "Записать образ на диск"
        assert window.image_label.text() == "Готовый образ:"
        assert window.lba0_checkbox.isChecked()
        assert window.disk_map.start_lba == window.disk_map.end_lba_exclusive
        assert window.disk_map.height() == map_height
        assert window.forms_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff

        window.resize(780, 600)
        qt.processEvents()
        assert window.forms_scroll.verticalScrollBar().maximum() > 0
        assert window.forms_scroll.horizontalScrollBar().maximum() == 0
        assert not window.forms_scroll.isAncestorOf(window.start_button)
        assert window.start_button.geometry().bottom() < window.height()
    finally:
        window.close()


def test_disk_metadata_stays_below_partition_names(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    disk_map = app.DiskMapWidget()
    disk_map.resize(680, disk_map.minimumHeight())
    partitions = tuple(
        Partition(f"/dev/example{index}", f"p{index}", index * 2048, 1024, 512 * 1024,
                  "NTFS", f"Длинное имя раздела {index}")
        for index in range(10)
    )
    disk_map.set_disk(Disk("/dev/example", "example", 2**30, 512, 4096,
                          partition_table="gpt", partitions=partitions))
    chips = []
    links = []

    class LinkPainter:
        def setPen(self, _pen):
            pass

        def drawPolyline(self, points):
            links.append(list(points))

        def fillRect(self, _rect, _color):
            pass

    def draw_chip(_painter, x, y, text, *, max_width, height, **_style):
        chips.append((x, y, text, max_width, height))
        return max_width

    monkeypatch.setattr(disk_map, "_draw_chip", draw_chip)
    bar = disk_map._bar_rect()
    disk_map._draw_partition_legend(LinkPainter(), bar, {})

    names = chips[:-3]
    metadata = chips[-3:]
    assert names[-1][2].startswith("ещё ")
    assert [chip[2] for chip in metadata] == [
        "Защитный MBR · LBA 0", "Основная GPT · LBA 1", "Резервная GPT · конец диска",
    ]
    assert len({y for _, y, _, _, _ in metadata}) == 1
    assert metadata[0][1] > max(y + height for _, y, _, _, height in names)
    assert all(x + width <= bar.right() + 1 and y + height <= disk_map.height()
               for x, y, _, width, height in chips)
    for (x, y, _, width, _), points, lba in zip(metadata, links, (0, 1, disk_map.disk.sectors - 1), strict=True):
        assert points[0].x() == min(bar.right(), int(disk_map._lba_to_x(lba)))
        assert points[0].y() == bar.bottom()
        assert x <= points[-1].x() < x + width
        assert points[-1].y() == y
        assert all(disk_map.rect().contains(point) for point in points)
        assert [point.y() for point in points] == sorted(point.y() for point in points)


def test_write_map_marks_only_shared_sectors_and_links_partition_hover(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    partitions = (
        Partition("/dev/nvme0n1p1", "nvme0n1p1", 10, 10, 5120, "vfat", "BOOT"),
        Partition("/dev/nvme0n1p2", "nvme0n1p2", 30, 20, 10240, "exfat"),
    )
    disk_map = app.DiskMapWidget()
    disk_map.resize(780, 252)
    disk_map.set_disk(Disk("/dev/nvme0n1", "nvme0n1", 50 * 512, 512, 4096, partitions=partitions))
    assert disk_map._write_overlaps() == {}
    disk_map.set_mode("write")
    disk_map.set_write_range(20, 10)
    assert disk_map._write_overlaps() == {}
    disk_map.set_write_range(7, 0)
    assert disk_map._write_overlaps() == {}
    disk_map.set_write_range(15, 40)
    assert disk_map._write_overlaps() == {0: (15, 20), 1: (30, 50)}
    disk_map.show()
    try:
        qt.processEvents()
        segment, chip = [rect for index, rect in disk_map._partition_hits if index == 0]
        for rect in (segment, chip):
            QTest.mouseMove(disk_map, rect.center())
            assert disk_map._hovered_partition == 0
        QTest.mouseMove(disk_map, disk_map.rect().topLeft())
        assert disk_map._hovered_partition is None
    finally:
        disk_map.close()
