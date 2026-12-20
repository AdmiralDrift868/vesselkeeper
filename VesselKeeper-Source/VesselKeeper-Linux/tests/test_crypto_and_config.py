import os
from pathlib import Path


def test_config_is_encrypted_at_rest_and_reloads(core, tmp_path):
    config_file = tmp_path / "config.json"
    manager = core.ConfigManager(str(config_file))

    assert manager.set("company_name", "Test Co")  # nosec B101
    manager.save()

    raw = config_file.read_bytes()
    assert raw.startswith(core.APP_FILE_MAGIC)  # nosec B101
    assert b"Test Co" not in raw  # nosec B101
    assert core.ConfigManager(str(config_file)).get("company_name") == "Test Co"  # nosec B101

    if os.name != "nt":
        assert (config_file.stat().st_mode & 0o777) == 0o600  # nosec B101


def test_secure_temp_path_is_private_and_inside_data_dir(core):
    path = core.secure_temp_path(prefix="vk_test_")
    try:
        target = Path(path)
        assert target.parent == Path(core.DATA_DIR) / ".tmp"  # nosec B101
        if os.name != "nt":
            assert (target.stat().st_mode & 0o777) == 0o600  # nosec B101
    finally:
        os.remove(path)


def test_environment_override_honored(core, monkeypatch, tmp_path):
    expected = str(tmp_path / "vk-custom-config")
    monkeypatch.setenv("VK_TEST_CONFIG_DIR", expected)
    resolved = core._product_dir("VK_TEST_CONFIG_DIR", "APPDATA", (".config", "vessel_keeper"))
    assert resolved == expected  # nosec B101
