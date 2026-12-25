# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build spec for the Windows 11 GTK4/libadwaita build."""
import glob
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

APP_NAME = "VesselKeeper"
ENTRY = "vessel_keeper_gtk4.py"
DEBUG = os.environ.get("VK_DEBUG_CONSOLE", "0") == "1"
MSYS_UCRT = os.environ.get("MSYS2_UCRT64", r"C:\msys64\ucrt64")
BIN_DIR = os.path.join(MSYS_UCRT, "bin")
TYPELIB_DIR = os.path.join(MSYS_UCRT, "lib", "girepository-1.0")
SCHEMA_DIR = os.path.join(MSYS_UCRT, "share", "glib-2.0", "schemas")
PIXBUF_DIR = os.path.join(MSYS_UCRT, "lib", "gdk-pixbuf-2.0")
ICON_DIR = os.path.join(MSYS_UCRT, "share", "icons", "Adwaita")


def _tree(src, dest_root):
    """Bundle a directory tree into the PyInstaller one-folder payload."""
    out = []
    if not os.path.isdir(src):
        return out
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        dest = dest_root if rel == "." else os.path.join(dest_root, rel)
        for name in files:
            out.append((os.path.join(root, name), dest))
    return out


datas = [("jurisdictions", "jurisdictions")]
try:
    datas += collect_data_files("gi")
except Exception:
    pass
datas += _tree(TYPELIB_DIR, "girepository-1.0")
datas += _tree(SCHEMA_DIR, os.path.join("share", "glib-2.0", "schemas"))
datas += _tree(PIXBUF_DIR, os.path.join("lib", "gdk-pixbuf-2.0"))
datas += _tree(ICON_DIR, os.path.join("share", "icons", "Adwaita"))

# Bundle the MSYS2 UCRT64 runtime DLLs. PyInstaller supplies python3xx.dll
# itself, so skip duplicate Python DLLs.
binaries = []
if os.path.isdir(BIN_DIR):
    for dll in glob.glob(os.path.join(BIN_DIR, "*.dll")):
        lower = os.path.basename(dll).lower()
        if lower.startswith("python3") or lower.startswith("libpython3"):
            continue
        binaries.append((dll, "."))

hiddenimports = [
    "gi",
    "gi.repository",
    "gi.repository.Gtk",
    "gi.repository.Adw",
    "gi.repository.Gio",
    "gi.repository.GLib",
    "gi.repository.Gdk",
    "gi.repository.Pango",
    "gi.repository.GObject",
    "cairo",
    "vessel_keeper_core",
    "jurisdictions",
    "jurisdictions.base",
    "jurisdictions.caricom",
    "jurisdictions.caricom_data",
    "jurisdictions.international",
    "jurisdictions.registry",
    "cryptography",
    "cryptography.fernet",
    "cryptography.hazmat.primitives.kdf.pbkdf2",
]
try:
    hiddenimports += collect_submodules("jurisdictions")
except Exception:
    pass
try:
    hiddenimports += collect_submodules("cryptography")
except Exception:
    pass

icon = "app.ico" if os.path.exists("app.ico") else None

a = Analysis(
    [ENTRY],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    runtime_hooks=["runtime_hook_windows.py"],
    excludes=["tkinter", "matplotlib", "numpy", "pandas"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=DEBUG,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
