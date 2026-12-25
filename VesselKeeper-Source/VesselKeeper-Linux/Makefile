.PHONY: compile test check run run-gtk4 run-gtk3 clean

PYTHON ?= python3
PYTEST ?= $(PYTHON) -m pytest
TOOLS_PYTHON ?= $(PYTHON)
ROOT := $(CURDIR)/..

compile:
	$(PYTHON) -m py_compile vessel_keeper_core.py vessel_keeper_gtk4.py vessel_keeper.py jurisdictions/*.py

test:
	$(PYTEST) -q

check:
	cd $(ROOT) && $(TOOLS_PYTHON) -m ruff check --output-format concise .
	cd $(ROOT) && $(TOOLS_PYTHON) -m bandit -r VesselKeeper-Linux VesselKeeper-Windows -f txt
	cd $(ROOT) && $(TOOLS_PYTHON) -m mypy VesselKeeper-Linux --no-incremental
	cd $(ROOT) && $(TOOLS_PYTHON) -m mypy VesselKeeper-Windows --no-incremental

run: run-gtk4

run-gtk4:
	VESSEL_KEEPER_BUILD=linux-gtk4 $(PYTHON) vessel_keeper_gtk4.py

run-gtk3:
	VESSEL_KEEPER_BUILD=linux-gtk3 $(PYTHON) vessel_keeper.py

clean:
	$(PYTHON) -c "import pathlib, shutil; [shutil.rmtree(p) for p in pathlib.Path('.').rglob('__pycache__')]; [p.unlink() for p in pathlib.Path('.').rglob('*.pyc')]"
