.PHONY: all build upgrade_venv

PYTHON := python3
UNAME_S := $(shell uname -s)

all: build

build:
ifeq ($(UNAME_S),Darwin)
	@ $(PYTHON) -m tools.pyencase make
else
	@ $(PYTHON) -m tools.pyencase make_nuitka_onefile
endif

# ЕДИНСТВЕННОЕ, что поднимает версии зависимостей до новейших (uv lock --upgrade);
# обычные make/build/installer ставят строго по uv.lock и версий не трогают
upgrade_venv:
	@ $(PYTHON) -m tools.pyencase upgrade
