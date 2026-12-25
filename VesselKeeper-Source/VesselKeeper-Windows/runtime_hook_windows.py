"""PyInstaller runtime hook for Windows GTK/PyGObject builds.

Runs before the application imports gi. Points GObject introspection, GTK and
GdkPixbuf at the DLLs/typelibs bundled next to (or inside) the exe.
"""
import contextlib
import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))

    def _prepend_env(name, value):
        current = os.environ.get(name, "")
        os.environ[name] = value + (os.pathsep + current if current else "")

    # GObject introspection typelibs (*.typelib) are bundled in girepository-1.0.
    _prepend_env("GI_TYPELIB_PATH", str(base / "girepository-1.0"))

    # Native DLLs are bundled beside the exe (one-folder build).
    _prepend_env("PATH", str(base))
    if hasattr(os, "add_dll_directory"):
        with contextlib.suppress(Exception):
            os.add_dll_directory(str(base))

    # GLib settings schemas and GdkPixbuf loaders.
    schema_dir = base / "share" / "glib-2.0" / "schemas"
    if schema_dir.is_dir():
        os.environ["GSETTINGS_SCHEMA_DIR"] = str(schema_dir)
        _prepend_env("XDG_DATA_DIRS", str(base / "share"))

    pixbuf_cache = (
        base / "lib" / "gdk-pixbuf-2.0" / "2.10.0" / "loaders.cache"
    )
    if pixbuf_cache.exists():
        os.environ["GDK_PIXBUF_MODULE_FILE"] = str(pixbuf_cache)

    sys.path.insert(0, str(base))
