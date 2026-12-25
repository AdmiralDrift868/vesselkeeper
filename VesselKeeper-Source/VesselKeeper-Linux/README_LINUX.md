# VesselKeeper for Linux

This folder contains the Linux source for VesselKeeper. The GTK4/libadwaita UI
is the recommended version; the legacy GTK3 UI is kept as a fallback.

## Files

- `vessel_keeper_gtk4.py` - modern GTK4/libadwaita UI
- `vessel_keeper.py` - legacy GTK3 UI
- `vessel_keeper_core.py` - database, auth, encryption and logging backend
- `jurisdictions/` - Trinidad & Tobago / CARICOM rulesets
- `run_gtk4.sh`, `run_gtk3.sh` - launchers
- `Makefile` - compile/run/clean targets

## Dependencies (Debian/Ubuntu)

```bash
sudo apt update
sudo apt install \
  python3 python3-gi python3-gi-cairo \
  gir1.2-gtk-4.0 gir1.2-adw-1 \
  gir1.2-gtk-3.0 \
  python3-cryptography
```

If your distro does not package `cryptography`:

```bash
python3 -m pip install --user cryptography
```

## Run

```bash
./run_gtk4.sh
```

Legacy GTK3 UI:

```bash
./run_gtk3.sh
```

Or with make:

```bash
make run-gtk4
make run-gtk3
make compile
```

## Backend tests

The test suite isolates config/data directories and never touches real user data.

```bash
make test
```

With the dedicated tooling venv created during setup:

```bash
make test PYTEST="$HOME/.local/venvs/vesselkeeper-tools/bin/python -m pytest"
```

## Static checks

`ruff.toml` and `mypy.ini` live at the repository root. Run all checks from this
folder with the tooling venv:

```bash
make check TOOLS_PYTHON="$HOME/.local/venvs/vesselkeeper-tools/bin/python"
```

This runs Ruff, Bandit, and mypy against both the Linux and Windows folders.
mypy is run separately for each folder because both contain a top-level
`jurisdictions` package.

## Schema v14 efficiency layer

Schema v14 adds composite indexes, `db_version`, `summary_cache`, FTS5 search
(with a non-FTS fallback), a background `jobs` queue, an offline `outbox`, an
`audit_chain` integrity table, `attachments` metadata, and `rule_packs`.
Existing v13 databases migrate automatically with a pre-migration emergency
backup.

## Data entry validation and GTK4 wiring

- Core `add_*` / `update_*` methods enforce required fields, length limits,
  numeric ranges, date/datetime formats, cross-field order (e.g. trip arrival
  after departure), supplier email format, and case-insensitive duplicate
  vessel names.
- GTK4 save dialogs show validation errors inline in the form (highlighted
  field plus an error banner) without changing the existing layout.
- Dashboard cards use `summary_cache` (invalidated on every DB write), and the
  sidebar search button opens a global search dialog backed by `search_index`.

## Data locations

- Config: `~/.config/vessel_keeper/config.json`
- Data/DB/backups/logs: `~/.local/share/vessel_keeper/`
- App key: `~/.config/vessel_keeper/.vk_appkey`

Portable/testing overrides:

```bash
export VESSEL_KEEPER_CONFIG_DIR=/path/to/config
export VESSEL_KEEPER_DATA_DIR=/path/to/data
```

## Notes

- Fresh installs prompt for admin account registration; existing installs open the login portal.
- Config, exports, backups and diagnostics are encrypted at rest. Keep the app key if you need to restore encrypted files on another machine.
- The live SQLite database is protected by file permissions but is not SQLCipher-encrypted.
- `crew_list_2026-12-06.csv` in the parent folder is sample/test data and is not required by the application.
