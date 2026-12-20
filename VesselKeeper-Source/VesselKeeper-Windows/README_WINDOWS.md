# VesselKeeper Windows 11 EXE Build

This folder contains only the files needed to build the Windows 11 GTK4 exe.

## Files

- `vessel_keeper_gtk4.py` - GTK4/libadwaita application entry point
- `vessel_keeper_core.py` - database, auth, encryption, logging backend
- `jurisdictions/` - Trinidad & Tobago / CARICOM rulesets
- `VesselKeeper_GTK4.spec` - PyInstaller configuration
- `runtime_hook_windows.py` - bundled GTK/GI runtime path setup
- `build_exe_windows.bat` - builds the exe
- `setup_windows.ps1` - installs MSYS2 + GTK prerequisites

## Build

1. Copy this folder to the Windows 11 PC.
2. In PowerShell, from this folder:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
   ```

3. In Command Prompt, from this folder:

   ```cmd
   build_exe_windows.bat
   ```

For a windowed debug build with console output:

```cmd
build_exe_windows.bat DEBUG
```

## Output

- `release\VesselKeeper\VesselKeeper.exe`
- `release\VesselKeeper-Windows-1.0.0.zip`

Keep the whole `release\VesselKeeper` folder together. This is a one-folder
PyInstaller build, not a single-file exe.

## Data locations

Normal mode:

- Config: `%APPDATA%\VesselKeeper\config.json`
- Data/DB/backups/logs: `%LOCALAPPDATA%\VesselKeeper\`
- App key: `%APPDATA%\VesselKeeper\.vk_appkey`

## Notes

- Fresh installs prompt for admin account registration; existing installs open the login portal.
- Config, exports, backups and diagnostics are encrypted at rest. Keep the app key if you need to restore encrypted files on another PC.
- The live SQLite database is protected by Windows permissions but is not SQLCipher-encrypted.
- If the exe fails with a missing GTK typelib/DLL, rerun `setup_windows.ps1` and rebuild.
