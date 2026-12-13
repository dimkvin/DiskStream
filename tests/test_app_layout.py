from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from diskstream import app


def test_main_window_keeps_both_forms_open_and_footer_outside_scroll(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "settings_path", lambda: tmp_path / "DiskStream.ini")
    monkeypatch.setattr(app.MainWindow, "refresh_disks", lambda self: None)
    window = app.MainWindow()
    try:
        window.resize(1120, 1000)
        window.show()
        qt.processEvents()
        assert window.storage_group.content.isVisible()
        assert window.operation_group.content.isVisible()
        assert window.storage_group.y() < window.operation_group.y()
        assert window.forms_scroll.verticalScrollBar().maximum() == 0
        assert window.title_bar.settings_button.isVisible()
        assert window.title_bar.settings_button.x() < window.title_bar.close_button.x()
        assert not window.log.isVisible()

        map_height = window.disk_map.height()
        window.set_mode("write")
        qt.processEvents()
        assert window.lba0_checkbox.isChecked()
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
