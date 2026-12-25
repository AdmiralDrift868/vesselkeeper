import json


def test_json_export_redacts_pin_hash_and_includes_notice(core, db):
    db.set_setting("pin_hash", "super-secret")

    payload = db.export_all_user_data()

    assert "super-secret" not in json.dumps(payload)  # nosec B101
    assert all(  # nosec B101
        row["value"] != "super-secret"
        for row in payload["settings"]
        if row["key"] == "pin_hash"
    )
    assert "Not legal advice" in payload["legal_notice"]  # nosec B101


def test_csv_safe_prevents_formula_injection(core):
    csv_safe = core.ThreadSafeDatabase._csv_safe

    assert csv_safe("=SUM(A1)") == "'=SUM(A1)"  # nosec B101
    assert csv_safe("+cmd") == "'+cmd"  # nosec B101
    assert csv_safe("@ref") == "'@ref"  # nosec B101
    assert csv_safe(None) == ""  # nosec B101
    assert csv_safe(5) == 5  # nosec B101


def test_csv_export_is_encrypted_and_keeps_provenance(core, db, tmp_path):
    db.add_vessel(core.Vessel(name='=HYPERLINK("x")', vessel_type="Pirogue"))
    output = tmp_path / "vessels.csv"

    count = db.export_csv(
        str(output),
        "SELECT name FROM vessels ORDER BY id",
        (),
        ("VesselKeeper export", "Informational only"),
    )

    assert count == 1  # nosec B101
    raw = output.read_bytes()
    assert raw.startswith(core.APP_FILE_MAGIC)  # nosec B101

    text = core.secure_read_bytes(str(output)).decode("utf-8")
    assert text.startswith("# VesselKeeper export")  # nosec B101
    assert "'=HYPERLINK" in text  # nosec B101
