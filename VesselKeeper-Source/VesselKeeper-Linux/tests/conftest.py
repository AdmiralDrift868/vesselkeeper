import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(scope="session")
def isolated_app_dirs(tmp_path_factory):
    """Keep every test away from the real user config/data directories."""
    base = tmp_path_factory.mktemp("vk_isolated")
    config_dir = base / "config"
    data_dir = base / "data"
    config_dir.mkdir()
    data_dir.mkdir()
    os.environ["VESSEL_KEEPER_CONFIG_DIR"] = str(config_dir)
    os.environ["VESSEL_KEEPER_DATA_DIR"] = str(data_dir)
    return base


@pytest.fixture(scope="session")
def core(isolated_app_dirs):
    """Import the backend only after the environment overrides are in place."""
    import vessel_keeper_core as core

    assert core.CONFIG_DIR == str(isolated_app_dirs / "config")  # nosec B101
    assert core.DATA_DIR == str(isolated_app_dirs / "data")  # nosec B101
    return core


@pytest.fixture
def db(core, tmp_path):
    database = core.ThreadSafeDatabase(str(tmp_path / "vessel_keeper.db"))
    try:
        yield database
    finally:
        database.close()
