from pathlib import Path


def test_schema_v14_is_seeded(core, db):
    version = db.q("PRAGMA user_version")[0]["user_version"]
    assert version == core.MAX_SCHEMA_VERSION == 14  # nosec B101

    categories = db.q("SELECT name FROM part_categories")
    assert len(categories) >= 19  # nosec B101

    templates = db.get_task_templates()
    assert len(templates) >= 25  # nosec B101

    stored_version = db.q("SELECT value FROM app_settings WHERE key='schema_version'")[0]["value"]
    assert stored_version == "14"  # nosec B101

    tables = {row["name"] for row in db.q("SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {"schema_migrations", "db_version", "summary_cache", "jobs", "outbox", "audit_chain", "attachments", "rule_packs", "search_index"}
    assert expected <= tables  # nosec B101

    indexes = {row["name"] for row in db.q("SELECT name FROM sqlite_master WHERE type='index'")}
    expected_indexes = {
        "idx_mt_vessel_due", "idx_ii_category", "idx_exp_category_date",
        "idx_cert_expiry_crew", "idx_watch_date_vessel", "idx_audit_user_action",
    }
    assert expected_indexes <= indexes  # nosec B101

    settings = {row["key"] for row in db.q("SELECT key FROM app_settings")}
    assert "cache_ttl_seconds" in settings  # nosec B101
    assert "export_page_size" in settings  # nosec B101


def test_sql_splitter_preserves_semicolons_inside_quotes(core):
    statements = core.ThreadSafeDatabase._split_sql(
        "INSERT INTO t VALUES ('a;b'); SELECT 1;"
    )
    assert statements == ["INSERT INTO t VALUES ('a;b')", "SELECT 1"]  # nosec B101


def test_backup_is_encrypted_and_can_be_restored(core, db, tmp_path):
    db.add_vessel(core.Vessel(name="Restore Boat", vessel_type="Pirogue"))

    backup_path = Path(core.BACKUP_DIR) / "test_backup.db"
    assert db.create_backup(str(backup_path))  # nosec B101

    raw = backup_path.read_bytes()
    assert raw.startswith(core.APP_FILE_MAGIC)  # nosec B101
    assert b"Restore Boat" not in raw  # nosec B101

    restored = core.ThreadSafeDatabase(str(tmp_path / "restored.db"))
    try:
        assert restored.restore_from_backup(str(backup_path))  # nosec B101
        assert any(v["name"] == "Restore Boat" for v in restored.get_vessels())  # nosec B101
    finally:
        restored.close()


def test_backup_path_outside_backup_dir_is_rejected(core, db, tmp_path):
    assert db.create_backup(str(tmp_path / "outside.db")) is False  # nosec B101


def test_invalid_backup_fails_closed(core, db, tmp_path):
    bad_backup = tmp_path / "not-a-db.db"
    bad_backup.write_text("this is not sqlite", encoding="utf-8")

    assert db.restore_from_backup(str(bad_backup)) is False  # nosec B101
    assert db.get_vessels() == []  # nosec B101


def test_db_version_bumps_on_writes(core, db):
    before = db.current_db_version()
    db.add_vessel(core.Vessel(name="Version Boat", vessel_type="Pirogue"))
    after = db.current_db_version()

    assert after > before  # nosec B101


def test_summary_cache_reuses_until_write(core, db):
    calls = []

    def producer():
        calls.append(1)
        return {"count": len(db.get_vessels())}

    first = db.get_summary("vessel_total", producer)
    second = db.get_summary("vessel_total", producer)
    assert first == second == {"count": 0}  # nosec B101
    assert len(calls) == 1  # nosec B101

    db.add_vessel(core.Vessel(name="Cache Boat", vessel_type="Pirogue"))
    third = db.get_summary("vessel_total", producer)
    assert third == {"count": 1}  # nosec B101
    assert len(calls) == 2  # nosec B101


def test_search_index_tracks_new_records(core, db):
    db.add_vessel(core.Vessel(name="Harbour Master", vessel_type="Tug", current_location="Chaguaramas"))

    results = db.search_records("Chaguaramas")
    assert any(r["entity_type"] == "vessel" and r["title"] == "Harbour Master" for r in results)  # nosec B101


def test_audit_chain_verifies_and_detects_tampering(core, db):
    db.add_vessel(core.Vessel(name="Chain Boat", vessel_type="Pirogue"))
    assert db.verify_audit_chain() is True  # nosec B101

    db.u("UPDATE audit_chain SET entry_hash=? WHERE seq=1", ("0" * 64,))
    assert db.verify_audit_chain() is False  # nosec B101


def test_outbox_and_jobs_tables_are_usable(core, db):
    db.ins(
        "INSERT INTO outbox(op_type,entity_type,entity_id,payload_encrypted) VALUES(?,?,?,?)",
        ("sync", "vessel", 1, b"placeholder"),
    )
    db.ins("INSERT INTO jobs(kind,status) VALUES(?,?)", ("backup", "queued"))

    assert len(db.q("SELECT * FROM outbox")) == 1  # nosec B101
    assert len(db.q("SELECT * FROM jobs")) == 1  # nosec B101
