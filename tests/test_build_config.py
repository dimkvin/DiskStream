from __future__ import annotations

import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_pyencase_uses_package_mode_and_pyside6_plugin_for_nuitka():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    nuitka = config["tool"]["pyencase"]["nuitka"]

    assert nuitka["python_flags"] == ["-m"]
    assert nuitka["plugins"] == ["pyside6"]
    assert "qtbase_ru" in nuitka["qt_translations"]


def test_windows_vendor_tools_are_included_by_pyencase_installer():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    installer = config["tool"]["pyencase"]["installer"]

    assert installer["vendor_data_dirs"] == ["vendor_tools"]
    assert set(installer["vendor_exclude"]) == {"README.md", ".gitkeep"}


def test_windows_vendor_instructions_name_dd_and_current_xz():
    guide = (ROOT / "vendor_tools" / "README.md").read_text(encoding="utf-8")

    assert "dd.exe" in guide
    assert "xz-5.8.5-windows.zip" in guide
    assert "5.8.5" in guide


def test_readme_documents_portable_onefile_build():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "python -m tools.pyencase make_nuitka_onefile" in readme
    assert "output/portable/" in readme
    assert "На флешку нужно копировать весь каталог" in readme
