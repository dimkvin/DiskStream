#!/usr/bin/env python3
"""Собрать пустой Debian metapackage с системными зависимостями DiskStream.

Зависимости читаются из [tool.pyencase.installer].depends, чтобы метапакет для
разработчика и Depends рабочего приложения не расходились.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "output"


def load_project_config() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


def render_control(config: dict) -> str:
    project = config["project"]
    installer = config["tool"]["pyencase"]["installer"]
    optional = config.get("tool", {}).get("diskstream", {}).get("system_deps", {})

    package = f"{project['name'].replace('_', '-')}-system-deps"
    version = project["version"]
    depends = installer.get("depends", [])
    recommends = optional.get("recommends", [])
    if not depends:
        raise ValueError("[tool.pyencase.installer].depends пуст: metapackage нечего устанавливать")

    authors = project.get("authors", [])
    maintainer = authors[0].get("name", "DiskStream contributors") if authors else "DiskStream contributors"

    lines = [
        f"Package: {package}",
        f"Version: {version}",
        "Section: admin",
        "Priority: optional",
        "Architecture: all",
        "Maintainer: " + maintainer,
        "Depends: " + ", ".join(depends),
    ]
    if recommends:
        lines.append("Recommends: " + ", ".join(recommends))
    lines.extend(
        [
            "Description: system tools required by DiskStream",
            " Empty metapackage. It contains no application files; APT installs and",
            " tracks the command-line utilities used by DiskStream.",
        ]
    )
    return "\n".join(lines) + "\n"


def build(output_dir: Path) -> Path:
    dpkg_deb = shutil.which("dpkg-deb")
    if not dpkg_deb:
        raise RuntimeError("dpkg-deb не найден. Установи пакет dpkg-dev.")

    config = load_project_config()
    control = render_control(config)
    project_name = config["project"]["name"].replace("_", "-")
    version = config["project"]["version"]
    package = f"{project_name}-system-deps"
    output_dir.mkdir(parents=True, exist_ok=True)
    deb_path = output_dir / f"{package}_{version}_all.deb"

    with tempfile.TemporaryDirectory(prefix="diskstream-deb-") as temp_dir:
        staging = Path(temp_dir) / "package"
        debian = staging / "DEBIAN"
        debian.mkdir(parents=True)
        (debian / "control").write_text(control, encoding="utf-8")
        # В staging больше нет файлов: пакет намеренно пустой, кроме control.
        subprocess.run(
            [dpkg_deb, "--build", "--root-owner-group", str(staging), str(deb_path)],
            check=True,
        )
    return deb_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="каталог для .deb (по умолчанию ./output)")
    args = parser.parse_args()
    path = build(args.output.resolve())
    print(f"Создан пустой пакет: {path}")
    print("Проверка содержимого: dpkg-deb -c", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
