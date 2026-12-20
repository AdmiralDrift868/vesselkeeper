import pytest


def test_admin_and_user_authentication(core, db):
    admin_id = db.create_user("admin1", "Admin", "admin", "AdminPass1")
    user_id = db.create_user("crew1", "Crew", "user", "CrewPass1")

    assert db.authenticate_user("admin1", "AdminPass1")["role"] == "admin"  # nosec B101
    assert db.authenticate_user("crew1", "CrewPass1")["role"] == "user"  # nosec B101
    assert db.authenticate_user("admin1", "wrong-password") is None  # nosec B101
    assert db.get_user(admin_id)["role"] == "admin"  # nosec B101
    assert db.get_user(user_id)["role"] == "user"  # nosec B101


def test_last_active_admin_cannot_be_demoted_or_deleted(core, db):
    admin_id = db.create_user("admin2", "Admin", "admin", "AdminPass2")

    with pytest.raises(core.ValidationError):
        db.update_user(admin_id, "Admin", "user", True)
    with pytest.raises(core.ValidationError):
        db.delete_user(admin_id)


def test_audit_redacts_secrets_and_is_not_pruned(core, db):
    secret = "hunter2"  # nosec B105
    db.audit("test_secret_redaction", "test", 1, new_values={"password": secret, "note": "safe"})
    db.prune_old_data()

    rows = [
        row for row in db.get_audit_log(50)
        if row["action"] == "test_secret_redaction"
    ]
    assert rows  # nosec B101
    payload = rows[0]["new_values"]
    assert "hunter2" not in payload  # nosec B101
    assert "***REDACTED***" in payload  # nosec B101
    assert "safe" in payload  # nosec B101
