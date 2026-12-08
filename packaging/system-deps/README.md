# Debian system dependency metapackage

Пустой metapackage собирается скриптом `tools/build_system_deps_deb.py` в `output/`.
Его `Depends` берётся непосредственно из `[tool.pyencase.installer].depends` в корневом
`pyproject.toml`; внутри пакета только `DEBIAN/control`.
