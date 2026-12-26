import os

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QDialogButtonBox, QLineEdit

from diskstream import app
from diskstream.core import Disk, Partition


@pytest.mark.skipif(os.name == "nt", reason="Linux settings dialog")
def test_optional_completion_sound(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    ini = tmp_path / "DiskStream.ini"
    monkeypatch.setattr(app, "settings_path", lambda: ini)
    monkeypatch.setattr(app, "enumerate_disks", lambda **kwargs: [])
    played = []
    monkeypatch.setattr(app._chime, "play", lambda: played.append(True))
    window = app.MainWindow()
    window.messages = SimpleNamespace(critical=lambda *args: None, information=lambda *args: None)
    try:
        assert not window.settings.sound
        window.active_worker = SimpleNamespace(success=True, message="test")
        window._operation_completed()
        assert not played

        def enable():
            dialog = qt.activeModalWidget()
            dialog.findChild(QCheckBox, "sound").click()
            dialog.findChild(QCheckBox, "saveSettings").setChecked(True)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

        QTimer.singleShot(0, enable)
        window._open_settings()
        assert app.Settings.load(ini).sound
        assert len(played) == 1
        for success in (False, True):
            window.active_worker = SimpleNamespace(success=success, message="test")
            window._operation_completed()
            assert len(played) == 1 + success
    finally:
        window.active_worker = None
        window.close()


@pytest.mark.skipif(os.name == "nt", reason="Linux settings dialog")
def test_holiday_theme_switch_keeps_disk_selection(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    ini = tmp_path / "DiskStream.ini"
    monkeypatch.setattr(app, "settings_path", lambda: ini)
    monkeypatch.setattr(app, "enumerate_disks", lambda **kwargs: [])
    window = app.MainWindow()
    window.show()
    scans = []
    monkeypatch.setattr(window, "_image_selected", lambda: scans.append(True))
    try:
        for theme in ("christmas", "new-year", "neon"):
            def submit():
                dialog = qt.activeModalWidget()
                picker = dialog.findChild(app.FormComboBox, "themePicker")
                picker.setCurrentIndex(picker.findData(theme))
                dialog.findChild(QCheckBox, "saveSettings").setChecked(True)
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

            QTimer.singleShot(0, submit)
            window._open_settings()
            assert window.settings.theme == app.Settings.load(ini).theme == theme
            assert window.title_bar.ribbon.isVisible() == (theme != "neon")
            assert "#ff63ce" in window.styleSheet()
        assert not scans
        ini.write_text("[DiskStream]\ntheme = unknown\n", encoding="utf-8")
        assert app.Settings.load(ini).theme == "neon"
    finally:
        window.close()


@pytest.mark.skipif(os.name == "nt", reason="Linux system tools")
def test_linux_ignores_saved_tool_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    ini = tmp_path / "DiskStream.ini"
    previous = "[DiskStream]\nxz_folder = tools\nlinux_xz_path = /old/custom-xz\n"
    ini.write_text(previous, encoding="utf-8")
    monkeypatch.setattr(app, "settings_path", lambda: ini)
    monkeypatch.setattr(app, "enumerate_disks", lambda **_options: [])
    monkeypatch.setattr(app, "resolve_command", lambda name: f"/usr/bin/{name}")
    window = app.MainWindow()
    try:
        assert window.settings.persistent
        assert window._xz_command() == "/usr/bin/xz"
        assert ini.read_text(encoding="utf-8") == previous
    finally:
        window.close()


@pytest.mark.skipif(os.name == "nt", reason="Linux-only settings dialog")
def test_linux_settings_offer_sound_and_ini_persistence(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    ini = tmp_path / "DiskStream.ini"
    monkeypatch.setattr(app, "settings_path", lambda: ini)
    monkeypatch.setattr(app, "enumerate_disks", lambda **_options: [])
    window = app.MainWindow()
    try:
        for enabled in (True, False):
            observed = []

            def submit():
                dialog = qt.activeModalWidget()
                if isinstance(dialog, QDialog):
                    checkboxes = dialog.findChildren(QCheckBox)
                    observed.append((len(checkboxes), len(dialog.findChildren(QLineEdit))))
                    if len(checkboxes) == 2:
                        dialog.findChild(QCheckBox, "saveSettings").setChecked(enabled)
                        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
                    else:
                        dialog.reject()

            QTimer.singleShot(0, submit)
            window._open_settings()
            assert observed == [(2, 0)]
            assert ini.exists() == enabled
            if enabled:
                assert ini.read_text(encoding="utf-8").strip() == "[DiskStream]"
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
        assert window.operation_group.x() < window.storage_group.x()
        assert window.route_arrow.text() == "→"
        assert window.storage_group.isAncestorOf(window.image_selection_stack)
        assert window.operation_group.isAncestorOf(window.disk_combo)
        assert window.map_panel.y() > window.storage_group.geometry().bottom()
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
        assert window.storage_group.x() < window.operation_group.x()
        assert window.route_arrow.text() == "→"
        assert window.image_label.text() == "Готовый образ:"
        assert window.lba0_checkbox.isChecked()
        assert window.disk_map.start_lba == window.disk_map.end_lba_exclusive
        assert window.disk_map.height() == map_height
        assert window.forms_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff

        window.resize(780, 600)
        qt.processEvents()
        assert window.storage_group.y() < window.operation_group.y()
        assert window.route_arrow.text() == "↓"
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


def _window_for(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "settings_path", lambda: tmp_path / "DiskStream.ini")
    monkeypatch.setattr(app, "enumerate_disks", lambda **_options: [])
    window = app.MainWindow()
    window.show()
    qt.processEvents()
    return qt, window


def test_settings_glyph_is_optically_centered(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        button = window.title_bar.settings_button
        image = button.grab().toImage()
        points = [
            (x, y)
            for y in range(image.height()) for x in range(image.width())
            if sum(image.pixelColor(x, y).getRgb()[:3]) > 300
        ]
        assert points
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        assert abs((min(xs) + max(xs)) / 2 - (image.width() - 1) / 2) <= 1
        assert abs((min(ys) + max(ys)) / 2 - (image.height() - 1) / 2) <= 1
    finally:
        window.close()


def test_every_checkbox_uses_form_painter(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        boxes = window.findChildren(QCheckBox)
        assert boxes
        assert all(isinstance(box, app.FormCheckBox) for box in boxes)
        assert window.source_freeze in boxes
    finally:
        window.close()


def test_ssh_source_button_connects_and_confirms_disconnect(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        window.read_source.setCurrentIndex(window.read_source.findData("linux-ssh"))
        window.source_host.setText("rk3399")
        window.source_user.setText("user")
        assert window.refresh_disks_btn.text() == "Подключить"
        assert window.refresh_disks_btn.isCheckable()
        assert not window.refresh_disks_btn.isChecked()

        class Client:
            closed = False

            def get_transport(self):
                return self

            def is_active(self):
                return not self.closed

            def close(self):
                self.closed = True

        client = Client()
        window.scanned_source = window._linux_source()
        window.source_client = client
        window._update_source_scan_status()
        assert window.refresh_disks_btn.text() == "Подключено"
        assert window.refresh_disks_btn.isChecked()
        assert window.source_summary.isVisible()
        assert not window.source_fields.isVisible()
        assert window.source_freeze.isVisible()

        monkeypatch.setattr(
            app.QMessageBox, "question", lambda *args, **kwargs: app.QMessageBox.StandardButton.No,
        )
        window.refresh_disks()
        assert client.closed is False
        assert window.scanned_source == window._linux_source()
        assert window.refresh_disks_btn.text() == "Подключено"

        monkeypatch.setattr(
            app.QMessageBox, "question", lambda *args, **kwargs: app.QMessageBox.StandardButton.Yes,
        )
        window.refresh_disks()
        assert client.closed is True
        assert window.source_client is None
        assert window.scanned_source is None
        assert window.refresh_disks_btn.text() == "Подключить"
        assert window.source_fields.isVisible()
        assert not window.refresh_disks_btn.isChecked()
    finally:
        window.close()


def _host_key_scan(window):
    from types import SimpleNamespace

    from diskstream.remote_linux import UnknownHostKeyError

    class Key:
        def get_name(self):
            return "ssh-ed25519"

        def get_base64(self):
            return "AAAATest"

        def asbytes(self):
            return b"host-key"

    error = UnknownHostKeyError(window._linux_source().target, Key())
    return SimpleNamespace(
        source=window._linux_source(),
        error=str(error),
        host_key_error=error,
        client=None,
        disks=[],
        deleteLater=lambda: None,
    )


def test_unknown_host_key_prompt_accepts_and_reconnects(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        window.read_source.setCurrentIndex(window.read_source.findData("linux-ssh"))
        window.source_host.setText("192.168.32.241")
        window.source_user.setText("user")
        window.source_password.setText("secret")
        scan = _host_key_scan(window)
        window.source_scan = scan
        remembered = []
        refreshes = []
        monkeypatch.setattr(app.LinuxSSHSource, "remember_host_key", lambda self, error: remembered.append(error))
        monkeypatch.setattr(window, "_confirm_host_key", lambda error: True)
        monkeypatch.setattr(window, "refresh_disks", lambda *_: refreshes.append(True))
        window._source_scan_finished()
        assert remembered == [scan.host_key_error]
        assert refreshes == [True]
        assert scan.host_key_error.fingerprint.startswith("SHA256:")
    finally:
        window.close()


def test_unknown_host_key_prompt_rejection_does_not_reconnect(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        window.read_source.setCurrentIndex(window.read_source.findData("linux-ssh"))
        window.source_host.setText("192.168.32.241")
        window.source_user.setText("user")
        window.source_password.setText("secret")
        scan = _host_key_scan(window)
        window.source_scan = scan
        remembered = []
        refreshes = []
        monkeypatch.setattr(app.LinuxSSHSource, "remember_host_key", lambda self, error: remembered.append(error))
        monkeypatch.setattr(window, "_confirm_host_key", lambda error: False)
        monkeypatch.setattr(window, "refresh_disks", lambda *_: refreshes.append(True))
        window._source_scan_finished()
        assert remembered == []
        assert refreshes == []
        assert window.refresh_disks_btn.text() == "Подключить"
    finally:
        window.close()
def test_ssh_tab_after_user_focuses_password(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        window.read_source.setCurrentIndex(window.read_source.findData("linux-ssh"))
        window.source_user.setFocus()
        QTest.keyClick(window.source_user, Qt.Key.Key_Tab)
        assert qt.focusWidget() is window.source_password
    finally:
        window.close()


def test_log_copy_button_copies_all_lines(monkeypatch, tmp_path):
    qt, window = _window_for(monkeypatch, tmp_path)
    try:
        assert not window.log_copy_button.isVisible()
        window.log.setPlainText("Первая строка\nПоследняя строка")
        window.log_toggle_button.click()
        assert window.log_copy_button.isVisible()
        window.log_copy_button.click()
        assert qt.clipboard().text() == "Первая строка\nПоследняя строка"
    finally:
        window.close()
