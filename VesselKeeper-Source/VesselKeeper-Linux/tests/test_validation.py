import pytest


def test_duplicate_vessel_name_is_rejected(core, db):
    db.add_vessel(core.Vessel(name="Harbour Star", vessel_type="Tug"))
    with pytest.raises(core.ValidationError, match="already exists"):
        db.add_vessel(core.Vessel(name="harbour star", vessel_type="Tug"))  # nosec B101


def test_trip_validation_requires_destination_and_valid_order(core, db):
    vid = db.add_vessel(core.Vessel(name="Trip Boat"))
    with pytest.raises(core.ValidationError, match="Destination"):
        db.add_trip(core.TripLog(vessel_id=vid, departure="2026-01-01 08:00"))  # nosec B101
    with pytest.raises(core.ValidationError, match="Arrival"):
        db.add_trip(core.TripLog(
            vessel_id=vid,
            departure="2026-01-01 08:00",
            arrival="2026-01-01 07:00",
            destination="Port of Spain",
        ))  # nosec B101
    tid = db.add_trip(core.TripLog(
        vessel_id=vid,
        departure="2026-01-01 08:00",
        arrival="2026-01-01 11:30",
        destination="Scarborough",
        distance=42.5,
    ))
    assert tid > 0  # nosec B101


def test_supplier_email_format_is_checked(core, db):
    with pytest.raises(core.ValidationError, match="email"):
        db.add_supplier(core.Supplier(name="Marine Parts", email="not-an-email"))  # nosec B101
    sid = db.add_supplier(core.Supplier(name="Marine Parts", email="sales@example.tt"))
    assert sid > 0  # nosec B101


def test_inventory_fields_are_checked(core, db):
    with pytest.raises(core.ValidationError, match="Stock"):
        db.add_item("Filter", "F-1", "Filters", -2, 1, 12.0)  # nosec B101
    with pytest.raises(core.ValidationError, match="Unit cost"):
        db.add_item("Filter", "F-1", "Filters", 2, 1, -5.0)  # nosec B101
    iid = db.add_item("Filter", "F-1", "Filters", 2, 1, 12.0)
    assert iid > 0  # nosec B101


def test_fuel_log_requires_positive_gallons(core, db):
    vid = db.add_vessel(core.Vessel(name="Fuel Boat"))
    with pytest.raises(core.ValidationError, match="Gallons"):
        db.add_fuel_log(core.FuelLog(vessel_id=vid, gallons=0, cost_per_gallon=20))  # nosec B101
    fid = db.add_fuel_log(core.FuelLog(vessel_id=vid, gallons=12.5, cost_per_gallon=20))
    assert fid > 0  # nosec B101


def test_summary_cache_invalidates_after_cursor_write(core, db):
    calls = []

    def producer():
        calls.append(1)
        return len(db.get_items())

    assert db.get_summary("item_total", producer) == 0  # nosec B101
    assert db.get_summary("item_total", producer) == 0  # nosec B101
    assert len(calls) == 1  # nosec B101

    db.add_item("Impeller", "IMP-1", "Cooling System", 3, 1, 45.0)
    assert db.get_summary("item_total", producer) == 1  # nosec B101
    assert len(calls) == 2  # nosec B101
    assert any(r["title"] == "Impeller" for r in db.search_records("IMP-1"))  # nosec B101
