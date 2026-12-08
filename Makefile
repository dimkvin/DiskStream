.PHONY: all build upgrade_venv

PYTHON := python3

all: build

build:
	@ $(PYTHON) -m tools.pyencase make_nuitka_onefile

# ЕДИНСТВЕННОЕ, что поднимает версии зависимостей до новейших (uv lock --upgrade);
# обычные make/build/installer ставят строго по uv.lock и версий не трогают
upgrade_venv:
	@ $(PYTHON) -m tools.pyencase upgrade
