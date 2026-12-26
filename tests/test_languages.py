import ast
from pathlib import Path
from string import Formatter

from diskstream import app, i18n
from diskstream.settings import Settings


def test_catalog_preserves_fields_and_covers_ui():
    def fields(text):
        return sorted(field for _, field, _, _ in Formatter().parse(text) if field is not None)

    sources = set()
    for module in Path(i18n.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr":
                source = ast.literal_eval(node.args[0])
                sources.add(source)
                assert fields(source) == sorted(map(str, range(len(node.args) - 1)))
    assert sources == i18n.MESSAGES.keys()
    for source, english in i18n.MESSAGES.items():
        assert fields(source) == fields(english)


def test_language_setting_and_fallback(tmp_path):
    ini = tmp_path / "DiskStream.ini"
    assert Settings.load(ini).language == "ru"
    Settings(persistent=True, language="en").save(ini, Settings())
    assert Settings.load(ini).language == "en"
    ini.write_text("[DiskStream]\nlanguage = unknown\n", encoding="utf-8")
    assert Settings.load(ini).language == "ru"


def test_english_window(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app, "settings_path", lambda: tmp_path / "DiskStream.ini")
    monkeypatch.setattr(app, "enumerate_disks", lambda **kwargs: [])
    qt = app.QApplication.instance() or app.QApplication([])
    monkeypatch.setattr(i18n, "_messages", i18n.CATALOGS["en"])
    w = app.MainWindow()
    try:
        assert w.start_button.text() == "Create image"
        assert w.title_bar.settings_button.toolTip() == "Settings"
        assert w.title_bar.about_button.toolTip() == "About (F1)"
        w.title_bar.about_button.click()
        dialog = w.findChild(app.QDialog)
        assert dialog.windowTitle() == "About"
        assert any(label.accessibleName() == "DK" and not label.pixmap().isNull()
                   for label in dialog.findChildren(app.QLabel))
        dialog.reject()
        assert "Backup GPT" in w.clone_gpt_checkbox.text()
    finally:
        w.close()
