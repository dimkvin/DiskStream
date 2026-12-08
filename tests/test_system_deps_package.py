import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "build_system_deps_deb", ROOT / "tools" / "build_system_deps_deb.py"
)
module = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(module)


def test_metapackage_depends_match_pyencase_installer_config():
    config = module.load_project_config()
    control = module.render_control(config)

    expected = ", ".join(config["tool"]["pyencase"]["installer"]["depends"])
    assert f"Depends: {expected}\n" in control
    assert "Package: diskstream-system-deps\n" in control
    assert "Architecture: all\n" in control
    assert "cifs-utils" in expected.split(", ")
    assert "pkexec" in expected.split(", ")
    assert "Recommends:" not in control


def test_metapackage_control_has_no_payload_in_package_staging(tmp_path):
    config = module.load_project_config()
    control = module.render_control(config)

    assert "Empty metapackage" in control
    assert "python3" not in control.lower()
    assert "pyside6" not in control.lower()
