from __future__ import annotations

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_wheel_includes_both_helper_launchers():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for platform in ("privileged", "windows"):
        name = f"diskstream-{platform}.py"
        assert (ROOT / "tools" / name).is_file()
        assert scripts[f"tools/{name}"] == f"diskstream/_launchers/{name}"


@pytest.mark.skipif(not shutil.which("make"), reason="make is not installed")
@pytest.mark.parametrize("system, command", [
    ("Darwin", "make"),
    ("Linux", "make_nuitka_onefile"),
    ("MINGW64_NT", "make_nuitka_onefile"),
])
def test_default_make_selects_native_build(system, command):
    result = subprocess.run(["make", "-n", f"UNAME_S={system}"], cwd=ROOT,
                            text=True, capture_output=True, check=True)
    assert result.stdout.strip() == f"python3 -m tools.pyencase {command}"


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
