# VesselKeeper

**Turn vessel operations into one connected, cost-aware command center.**

VesselKeeper is a cross-platform desktop application that helps maritime teams bring fleet operations, maintenance, inventory, crew, trips, and finances into a single secure source of truth. Replace disconnected spreadsheets and manual logs with real-time operational visibility, proactive maintenance workflows, and faster, smarter decisions.

Built for owners, operators, fleet managers, and crews, VesselKeeper delivers end-to-end lifecycle management—from vessel records and work orders to parts, suppliers, fuel, budgets, certifications, and exports. Its streamlined GTK4/libadwaita experience makes complex maritime operations easier to manage on Linux and Windows.

The repository includes the Windows packaging workflow, a legacy GTK3 interface, and Caribbean-ready presets for Trinidad & Tobago, CARICOM jurisdictions, currency formats, dates, and taxes.

![VesselKeeper icon](vesselkeeper/vesselkeeper-icon.png)

## Operational advantages

- **One connected fleet platform** — Centralize vessel, maintenance, inventory, supplier, crew, trip, and financial data.
- **Preventive maintenance intelligence** — Schedule tasks, track work orders, and stay ahead of service requirements.
- **Inventory and cost control** — Manage parts usage, suppliers, expenses, receipts, and budgets in one workflow.
- **Crew readiness at a glance** — Track certifications, training, watch schedules, and operational assignments.
- **Mission-critical visibility** — Use dashboard alerts and global search to find issues and records faster.
- **Auditable, portable records** — Export CSV data and create backups for migration, reporting, and continuity.
- **Caribbean-ready by design** — Use jurisdiction presets tailored to Trinidad & Tobago and CARICOM markets.
- **Secure by default** — Protect sensitive data with PIN authentication, role-based access, and encrypted diagnostics and exports.

## Features

- Vessel and fleet records
- Maintenance tasks, schedules, work orders, and parts usage
- Parts and inventory management
- Supplier records
- Expense tracking and receipts
- Crew records, certifications, training, and watch schedules
- Trip and fuel logs
- Budget planning and tracking
- User accounts, PIN authentication, and role-based access
- Dashboard alerts and global record search
- CSV exports, SQLite backups, restore, and encrypted diagnostics
- Caribbean jurisdiction presets, including Trinidad and Tobago and CARICOM jurisdictions
- Configurable currency, date format, and tax presets

## Platform support

| Platform | Recommended interface | Source |
| --- | --- | --- |
| Linux | GTK4/libadwaita | [`VesselKeeper-Source/VesselKeeper-Linux`](VesselKeeper-Source/VesselKeeper-Linux) |
| Windows 11 | GTK4/libadwaita packaged with PyInstaller | [`VesselKeeper-Source/VesselKeeper-Windows`](VesselKeeper-Source/VesselKeeper-Windows) |

Platform-specific instructions are available in:

- [Linux guide](VesselKeeper-Source/VesselKeeper-Linux/README_LINUX.md)
- [Windows build guide](VesselKeeper-Source/VesselKeeper-Windows/README_WINDOWS.md)

## Linux quick start

On Debian or Ubuntu, install the system packages first:

```bash
sudo apt update
sudo apt install \
  python3 python3-gi python3-gi-cairo \
  gir1.2-gtk-4.0 gir1.2-adw-1 \
  python3-cryptography
```

Then run the GTK4 interface:

```bash
cd VesselKeeper-Source/VesselKeeper-Linux
chmod +x run_gtk4.sh
./run_gtk4.sh
```

For the legacy GTK3 interface:

```bash
cd VesselKeeper-Source/VesselKeeper-Linux
sudo apt install gir1.2-gtk-3.0
chmod +x run_gtk3.sh
./run_gtk3.sh
```

The Linux Makefile also provides common commands:

```bash
cd VesselKeeper-Source/VesselKeeper-Linux
make run-gtk4
make run-gtk3
make compile
make test
```

## Windows quick start

Windows builds require MSYS2 and GTK4/libadwaita. Open PowerShell in
`VesselKeeper-Source/VesselKeeper-Windows` and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
```

Then build from Command Prompt:

```cmd
build_exe_windows.bat
```

The build creates:

- `release\VesselKeeper\VesselKeeper.exe`
- `release\VesselKeeper-Windows-1.0.0.zip`

Keep the complete `release\VesselKeeper` folder together. It is a one-folder
PyInstaller build, not a portable single-file executable.

## First run

On a fresh installation, VesselKeeper prompts for initial administrator
registration. Existing installations open the login screen.

Application data is stored separately from the source code:

**Linux**

- Config: `~/.config/vessel_keeper/config.json`
- Database, backups, exports, receipts, and logs: `~/.local/share/vessel_keeper/`
- App key: `~/.config/vessel_keeper/.vk_appkey`

**Windows**

- Config: `%APPDATA%\VesselKeeper\config.json`
- Database, backups, exports, receipts, and logs: `%LOCALAPPDATA%\VesselKeeper\`
- App key: `%APPDATA%\VesselKeeper\.vk_appkey`

The environment variables `VESSEL_KEEPER_CONFIG_DIR` and
`VESSEL_KEEPER_DATA_DIR` can override Linux and Windows data paths for testing
or portable deployments.

## Security and data storage

VesselKeeper encrypts supported configuration, exports, backups, and diagnostic
files with an application key. The application key is required to decrypt those
files on another machine.

The live application database is an SQLite file protected by operating-system
file permissions. It is not SQLCipher-encrypted. Store the database and app key
on appropriately protected volumes and use backups when migrating or upgrading
the application.

## Development

Run the Linux test suite:

```bash
cd VesselKeeper-Source/VesselKeeper-Linux
make test
```

The tests isolate configuration and data directories and should not modify real
user data.

Run syntax compilation or static checks from the source root:

```bash
cd VesselKeeper-Source/VesselKeeper-Linux
make compile

cd ..
python3 -m ruff check --output-format concise .
python3 -m bandit -r VesselKeeper-Linux VesselKeeper-Windows -f txt
python3 -m mypy VesselKeeper-Linux --no-incremental
python3 -m mypy VesselKeeper-Windows --no-incremental
```

## Repository layout

```text
VesselKeeper-Source/
├── VesselKeeper-Linux/       GTK4 and legacy GTK3 source
├── VesselKeeper-Windows/     Windows GTK4 source and PyInstaller build
├── crew_list_2026-12-06.csv  Sample/test CSV data
├── mypy.ini
└── ruff.toml
vesselkeeper/
└── Legacy standalone Linux script and installer assets
```
