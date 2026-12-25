#!/usr/bin/env python3
"""VesselKeeper core (DB, models, validation, config) - no GTK dependency."""
import contextlib
import contextvars
import csv
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Any

RotatingFileHandler: Any
try:
    from logging.handlers import RotatingFileHandler
except Exception:  # noqa: BLE001 - intentional application-boundary catch
    RotatingFileHandler = None
fcntl: Any
try:
    import fcntl
except ImportError:
    fcntl = None
msvcrt: Any
try:
    import msvcrt
except ImportError:
    msvcrt = None

# The jurisdiction rulesets live next to this script. Ensure imports work when
# the application is launched from another working directory or via a symlink.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    from jurisdictions import (
        DEFAULT_JURISDICTION,
        get_registry,
        imo_number_valid,
    )
    JURISDICTIONS_AVAILABLE = True
except Exception as _jurisdiction_error:  # noqa: BLE001 - defensive fallback; pragma: no cover
    DEFAULT_JURISDICTION = "tt"
    JURISDICTIONS_AVAILABLE = False
    _JURISDICTION_IMPORT_ERROR = _jurisdiction_error

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "vessel_keeper")
DATA_DIR = os.path.join(os.path.expanduser("~"), ".local", "share", "vessel_keeper")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
DATABASE_FILE = os.path.join(DATA_DIR, "vessel_keeper.db")
REPORTS_DIR = os.path.join(DATA_DIR, "reports")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
RECEIPTS_DIR = os.path.join(DATA_DIR, "receipts")
LOG_DIR = os.path.join(DATA_DIR, "logs")
MAX_SCHEMA_VERSION = 14
PIN_ITERATIONS = 120000

# Product identity. Override the build string at package time
# (VESSEL_KEEPER_BUILD) so support can identify an installed copy.
APP_NAME = "Vessel Keeper"
APP_SLUG = "vessel-keeper"
APP_ID = "com.vesselkeeper.VesselKeeper"
APP_VERSION = "1.0.0"
APP_BUILD = os.environ.get("VESSEL_KEEPER_BUILD", "windows11-exe")
APP_VENDOR = os.environ.get("VESSEL_KEEPER_VENDOR", "Vessel Keeper")
APP_WEBSITE = os.environ.get("VESSEL_KEEPER_WEBSITE", "")
APP_SUPPORT_EMAIL = os.environ.get("VESSEL_KEEPER_SUPPORT", "")
APP_COPYRIGHT = "Copyright © 2026 Vessel Keeper"
APP_LICENSE = "MIT"
APP_CONFIG_ENV = "VESSEL_KEEPER_CONFIG_DIR"
APP_DATA_ENV = "VESSEL_KEEPER_DATA_DIR"


def _product_dir(env_key, windows_folder, unix_parts):
    override = os.environ.get(env_key)
    if override:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(override)))
    if os.name == "nt":
        base = (os.environ.get(windows_folder)
                or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"))
        return os.path.join(base, "VesselKeeper")
    return os.path.join(os.path.expanduser("~"), *unix_parts)


# Resolve user directories per platform. Explicit environment overrides keep
# portable installs and the test-suite isolated from a real profile.
CONFIG_DIR = _product_dir(APP_CONFIG_ENV, "APPDATA", (".config", "vessel_keeper"))
DATA_DIR = _product_dir(APP_DATA_ENV, "LOCALAPPDATA",
                        (".local", "share", "vessel_keeper"))
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
DATABASE_FILE = os.path.join(DATA_DIR, "vessel_keeper.db")
REPORTS_DIR = os.path.join(DATA_DIR, "reports")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
RECEIPTS_DIR = os.path.join(DATA_DIR, "receipts")
LOG_DIR = os.path.join(DATA_DIR, "logs")

# Default jurisdiction for every installation. Trinidad and Tobago is the base
# preset; users can switch to any CARICOM nation in Preferences. All values are
# advisory and can be overridden.
DEFAULT_COUNTRY_CODE = "TT"
DEFAULT_LOCALE = "en_TT"
DEFAULT_TIMEZONE = "America/Port_of_Spain"
DEFAULT_DATE_FORMAT = "DD/MM/YYYY"
DEFAULT_CURRENCY = "TTD"
DEFAULT_TAX_REGIME = "VAT"
DEFAULT_TAX_RATE = 12.5

CURRENCY_SYMBOLS = {
    "USD": "$", "TTD": "TT$", "BBD": "Bds$", "JMD": "J$", "XCD": "EC$",
    "BZD": "BZ$", "GYD": "G$", "HTG": "G", "SRD": "SRD ", "BSD": "B$",
    "BMD": "BD$", "KYD": "CI$", "EUR": "€", "GBP": "£", "CAD": "CA$",
    "AUD": "A$", "JPY": "¥",
}
DATE_FORMAT_PATTERNS = {
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
    "DD-MM-YYYY": "%d-%m-%Y",
    "YYYY/MM/DD": "%Y/%m/%d",
    "DD.MM.YYYY": "%d.%m.%Y",
}
_format_state = {"currency": DEFAULT_CURRENCY, "date_format": DEFAULT_DATE_FORMAT}


def set_format_state(currency=None, date_format=None):
    """Update the process-wide display formatting used by tables and dialogs."""
    if currency:
        _format_state["currency"] = str(currency).strip().upper() or DEFAULT_CURRENCY
    if date_format in DATE_FORMAT_PATTERNS:
        _format_state["date_format"] = date_format


def currency_symbol(currency=None):
    code = str(currency or _format_state["currency"]).strip().upper()
    return CURRENCY_SYMBOLS.get(code, (code + " ") if code else "")


def format_money(value, currency=None):
    """Format a number using the active currency symbol and thousands grouping."""
    try:
        amount = float(value or 0.0)
    except (TypeError, ValueError):
        amount = 0.0
    symbol = currency_symbol(currency)
    text = "{}{}".format(symbol, f"{abs(amount):,.2f}")
    return ("-" + text) if amount < 0 else text


def format_date(value):
    """Display an internal ISO date using the active jurisdiction format."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = datetime.datetime.strptime(text[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return text
    pattern = DATE_FORMAT_PATTERNS.get(_format_state["date_format"], "%d/%m/%Y")
    return parsed.strftime(pattern)


def format_datetime(value):
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.datetime.strptime(text, fmt)
            break
        except (ValueError, TypeError):
            continue
    if parsed is None:
        return format_date(text) if len(text) >= 10 else text
    return "{} {}".format(format_date(parsed.date().isoformat()), parsed.strftime("%H:%M"))


def date_input_hint():
    return _format_state["date_format"]


def tax_preset_label(ruleset, rate=None, name=None):
    """Human-readable tax preset label; avoids implying a zero-rate tax."""
    name = str(name or getattr(ruleset, "tax_name", "Tax") or "Tax")
    try:
        value = float(rate if rate is not None
                      else getattr(ruleset, "tax_rate", 0.0) or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if value > 0:
        return f"{name} {value:.2f}%"
    return "no consumption tax preset"


def parse_date_input(value):
    """Parse a user-entered date into ISO, accepting ISO and local formats."""
    text = str(value or "").strip()
    if not text:
        return ""
    patterns = [
        "%Y-%m-%d",
        DATE_FORMAT_PATTERNS.get(_format_state["date_format"], "%d/%m/%Y"),
        "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d",
    ]
    seen = set()
    for pattern in patterns:
        if pattern in seen:
            continue
        seen.add(pattern)
        try:
            return datetime.datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise ValueError(text)


def _load_jurisdiction_registry(allow_custom=True):
    """Return a registry, or None when the ruleset package is unavailable."""
    if not JURISDICTIONS_AVAILABLE:
        return None
    try:
        return get_registry(allow_custom=allow_custom)
    except Exception as e:  # noqa: BLE001 - defensive fallback; pragma: no cover
        logger.warning("Could not load jurisdiction rulesets: %s", e)
        return None

EXPORT_QUERIES = {
    'vessels': "SELECT * FROM vessels ORDER BY name",
    'inventory': "SELECT * FROM inventory_items ORDER BY name",
    'tasks': "SELECT mt.*,v.name vessel_name FROM maintenance_tasks mt LEFT JOIN vessels v ON mt.vessel_id=v.id ORDER BY mt.next_due",
    'trips': "SELECT tl.*,v.name vessel_name FROM trip_logs tl LEFT JOIN vessels v ON tl.vessel_id=v.id ORDER BY tl.departure DESC",
    'suppliers': "SELECT * FROM suppliers ORDER BY name",
    'stock_transactions': "SELECT st.*,ii.name item_name FROM stock_transactions st JOIN inventory_items ii ON st.item_id=ii.id ORDER BY st.created_at DESC",
    'expenses': "SELECT e.*,v.name vessel_name FROM expenses e LEFT JOIN vessels v ON e.vessel_id=v.id ORDER BY e.expense_date DESC",
    'budgets': "SELECT b.*,v.name vessel_name FROM budgets b LEFT JOIN vessels v ON b.vessel_id=v.id ORDER BY b.fiscal_year DESC,b.category",
    'fuel_logs': "SELECT fl.*,v.name vessel_name,tl.destination trip_destination FROM fuel_logs fl LEFT JOIN vessels v ON fl.vessel_id=v.id LEFT JOIN trip_logs tl ON fl.trip_id=tl.id ORDER BY fl.created_at DESC",
    'audit_log': "SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT 1000",
    'crew': "SELECT * FROM crew_members ORDER BY last_name,first_name",
    'certifications': "SELECT c.*,cm.first_name||' '||cm.last_name crew_member FROM certifications c LEFT JOIN crew_members cm ON c.crew_member_id=cm.id ORDER BY cm.last_name,cm.first_name,c.expiry_date",
    'training': "SELECT t.*,cm.first_name||' '||cm.last_name crew_member FROM training_records t LEFT JOIN crew_members cm ON t.crew_member_id=cm.id ORDER BY cm.last_name,cm.first_name,t.date_completed DESC",
    'watch_schedules': "SELECT ws.*,cm.first_name||' '||cm.last_name crew_member,v.name vessel_name FROM watch_schedules ws LEFT JOIN crew_members cm ON ws.crew_member_id=cm.id LEFT JOIN vessels v ON ws.vessel_id=v.id ORDER BY ws.date,ws.start_time",
    'task_templates': "SELECT * FROM task_templates ORDER BY name",
    'task_parts': "SELECT tp.*,mt.work_order,mt.task_name,ii.name part_name FROM task_parts tp LEFT JOIN maintenance_tasks mt ON tp.task_id=mt.id LEFT JOIN inventory_items ii ON tp.item_id=ii.id ORDER BY mt.work_order",
}

request_id = contextvars.ContextVar('request_id', default='system')
current_user_name = contextvars.ContextVar('current_user_name', default='system')

# Set when the user has asked the application to exit. Background threads and
# the exception handlers stop writing to stdout/stderr once this is set: a
# daemon thread that logs while Python is finalizing can deadlock or abort the
# interpreter ("_enter_buffered_busy: could not acquire lock for BufferedWriter").
_EXITING = threading.Event()


APP_FILE_MAGIC = b"VKENC1\\n"

def _secure_path_permissions(path: str, mode: int = 0o600):
    with contextlib.suppress(Exception):
        os.chmod(path, mode)


def _secure_dir_permissions(path: str, mode: int = 0o700):
    with contextlib.suppress(Exception):
        Path(path).mkdir(parents=True, exist_ok=True)
        os.chmod(path, mode)


_SENSITIVE_KEYS = {"password", "password_hash", "pin", "pin_hash", "secret", "token", "api_key"}



_APP_FERNET = None

def _get_app_key_path():
    return os.path.join(CONFIG_DIR, ".vk_appkey")


def _load_or_create_app_key() -> bytes:
    _secure_dir_permissions(CONFIG_DIR, 0o700)
    key_path = _get_app_key_path()
    if os.path.exists(key_path):
        with open(key_path, 'rb') as f:
            key = f.read().strip()
        if key:
            _secure_path_permissions(key_path, 0o600)
            return key
    # Fernet key (urlsafe base64 32-byte key)
    from cryptography.fernet import Fernet
    key = Fernet.generate_key()
    tmp = key_path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(key)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, key_path)
    finally:
        with contextlib.suppress(Exception):
            if os.path.exists(tmp): os.remove(tmp)
    _secure_path_permissions(key_path, 0o600)
    return key


def _get_fernet():
    global _APP_FERNET
    if _APP_FERNET is None:
        from cryptography.fernet import Fernet
        _APP_FERNET = Fernet(_load_or_create_app_key())
    return _APP_FERNET


def encrypt_bytes(data: bytes) -> bytes:
    return APP_FILE_MAGIC + _get_fernet().encrypt(data)


def decrypt_bytes(data: bytes) -> bytes:
    if not data.startswith(APP_FILE_MAGIC):
        return data
    return _get_fernet().decrypt(data[len(APP_FILE_MAGIC):])


def secure_write_bytes(path: str, data: bytes, encrypt: bool = True, mode: int = 0o600):
    p = Path(path)
    parent = str(p.parent)
    if parent:
        _secure_dir_permissions(parent, 0o700)
    tmp = str(p) + ".tmp"
    payload = encrypt_bytes(data) if encrypt else data
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(p))
        _secure_path_permissions(str(p), mode)
    finally:
        with contextlib.suppress(Exception):
            if os.path.exists(tmp):
                os.remove(tmp)


def secure_read_bytes(path: str, decrypt: bool = True) -> bytes:
    with open(path, 'rb') as f:
        data = f.read()
    if decrypt:
        return decrypt_bytes(data)
    return data


def secure_temp_path(prefix='vk_', suffix='.tmp'):
    d = os.path.join(DATA_DIR, '.tmp')
    _secure_dir_permissions(d, 0o700)
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=d)
    os.close(fd)
    _secure_path_permissions(path, 0o600)
    return path

def redact_sensitive(value):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if str(k).lower() in _SENSITIVE_KEYS:
                out[k] = "***REDACTED***"
            else:
                out[k] = redact_sensitive(v)
        return out
    if isinstance(value, list):
        return [redact_sensitive(v) for v in value]
    return value


class StructuredLogger:
    def __init__(self):
        self.logger = logging.getLogger("vessel_keeper")
        self.logger.setLevel(logging.INFO)
        handlers = []
        try:
            _secure_dir_permissions(LOG_DIR, 0o700)
            log_path = os.path.join(LOG_DIR, "vessel_keeper.log")
            if RotatingFileHandler is not None:
                handlers.append(RotatingFileHandler(log_path,
                                                    maxBytes=5 * 1024 * 1024,
                                                    backupCount=5,
                                                    encoding='utf-8'))
            else:
                handlers.append(logging.FileHandler(log_path, encoding='utf-8'))
            with contextlib.suppress(Exception):
                _secure_path_permissions(log_path, 0o600)
        except OSError as e:
            # Never prevent the application from starting just because the log
            # directory or file is not writable.
            print(f"Warning: could not open log file: {e}", file=sys.stderr)
        handlers.append(logging.StreamHandler(sys.stdout))
        formatter = logging.Formatter('%(asctime)s | %(name)-20s | %(levelname)-8s | %(threadName)-15s | %(message)s')
        for h in handlers:
            h.setFormatter(formatter)
        if not logging.getLogger().handlers:
            logging.basicConfig(level=logging.INFO, handlers=handlers)
        root = logging.getLogger()
        for h in handlers:
            if not any(type(x) == type(h) and getattr(x, 'baseFilename', None) == getattr(h, 'baseFilename', None) for x in root.handlers):
                root.addHandler(h)

    def _log(self, level, msg, *args, exc_info=None, **ctx):
        # Never log from a background thread once shutdown has begun.
        if _EXITING.is_set():
            return
        try:
            if args:
                msg = msg % args
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            msg = str(msg)
        safe_ctx = redact_sensitive(ctx) if ctx else {}
        getattr(self.logger, level)("%s | request_id=%s%s", msg, request_id.get(), self._fmt(safe_ctx), exc_info=exc_info)

    def info(self, msg, *args, **ctx):
        self._log("info", msg, *args, **ctx)

    def error(self, msg, *args, **ctx):
        self._log("error", msg, *args, **ctx)

    def warning(self, msg, *args, **ctx):
        self._log("warning", msg, *args, **ctx)

    def debug(self, msg, *args, **ctx):
        self._log("debug", msg, *args, **ctx)

    def critical(self, msg, *args, **ctx):
        self._log("critical", msg, *args, **ctx)

    def exception(self, msg, *args, **ctx):
        self._log("error", msg, *args, exc_info=True, **ctx)

    def _fmt(self, ctx):
        if not ctx:
            return ""
        return " | " + " | ".join(f"{k}={v}" for k, v in ctx.items())


def install_exception_hooks():
    def _hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logger.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
    sys.excepthook = _hook
    with contextlib.suppress(Exception):
        def _thread_hook(args):
            logger.critical("Unhandled thread exception in %s", getattr(args.thread, 'name', 'thread'),
                            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        threading.excepthook = _thread_hook


logger = StructuredLogger()
install_exception_hooks()
_secure_dir_permissions(CONFIG_DIR, 0o700)
_secure_dir_permissions(DATA_DIR, 0o700)
_secure_dir_permissions(LOG_DIR, 0o700)
_secure_dir_permissions(BACKUP_DIR, 0o700)

# =============================================================================
# DATACLASSES, VALIDATION, SECURITY HELPERS
# =============================================================================
@dataclass
class Vessel:
    id: int | None = None
    name: str = ""
    vessel_type: str = ""
    engine_make: str = ""
    engine_model: str = ""
    current_location: str = ""
    engine_hours: float = 0.0
    last_hours_update: str = ""
    # Jurisdiction / registration details
    flag_state: str = ""
    port_of_registry: str = ""
    official_number: str = ""
    imo_number: str = ""
    registration_expiry: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), name=d.get('name', ''), vessel_type=d.get('vessel_type', ''),
                   engine_make=d.get('engine_make', ''), engine_model=d.get('engine_model', ''),
                   current_location=d.get('current_location', ''),
                   engine_hours=d.get('engine_hours', 0.0) or 0.0,
                   last_hours_update=d.get('last_hours_update', ''),
                   flag_state=d.get('flag_state', '') or '',
                   port_of_registry=d.get('port_of_registry', '') or '',
                   official_number=d.get('official_number', '') or '',
                   imo_number=d.get('imo_number', '') or '',
                   registration_expiry=d.get('registration_expiry', '') or '',
                   created_at=d.get('created_at', ''))


@dataclass
class MaintenanceTask:
    id: int | None = None
    vessel_id: int = 0
    vessel_name: str = ""
    system: str = ""
    task_name: str = ""
    description: str = ""
    next_due: str = ""
    status: str = "pending"
    priority: str = "medium"
    completed_at: str = ""
    completed_by: str = ""
    interval_days: int | None = None
    interval_hours: float | None = None
    is_recurring: bool = False
    work_order: str = ""
    completed_notes: str = ""
    cost: float = 0.0
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), vessel_id=d.get('vessel_id', 0), vessel_name=d.get('vessel_name', ''),
                   system=d.get('system', ''), task_name=d.get('task_name', ''),
                   description=d.get('description', ''), next_due=d.get('next_due', ''),
                   status=d.get('status', 'pending'), priority=d.get('priority', 'medium'),
                   completed_at=d.get('completed_at', ''), completed_by=d.get('completed_by', ''),
                   interval_days=d.get('interval_days'), interval_hours=d.get('interval_hours'),
                   is_recurring=bool(d.get('is_recurring', 0)), work_order=d.get('work_order', ''),
                   completed_notes=d.get('completed_notes', ''), cost=d.get('cost', 0.0) or 0.0,
                   created_at=d.get('created_at', ''))


@dataclass
class TripLog:
    id: int | None = None
    vessel_id: int = 0
    vessel_name: str = ""
    departure: str = ""
    arrival: str = ""
    destination: str = ""
    distance: float = 0.0
    fuel_used: float = 0.0
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), vessel_id=d.get('vessel_id', 0), vessel_name=d.get('vessel_name', ''),
                   departure=d.get('departure', ''), arrival=d.get('arrival', ''),
                   destination=d.get('destination', ''), distance=d.get('distance', 0.0) or 0.0,
                   fuel_used=d.get('fuel_used', 0.0) or 0.0, created_at=d.get('created_at', ''))


@dataclass
class Supplier:
    id: int | None = None
    name: str = ""
    contact: str = ""
    phone: str = ""
    email: str = ""
    preferred: bool = False
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), name=d.get('name', ''), contact=d.get('contact', ''),
                   phone=d.get('phone', ''), email=d.get('email', ''),
                   preferred=bool(d.get('preferred', 0)), created_at=d.get('created_at', ''))


@dataclass
class Expense:
    id: int | None = None
    vessel_id: int = 0
    vessel_name: str = ""
    trip_id: int | None = None
    category: str = ""
    amount: float = 0.0
    currency: str = DEFAULT_CURRENCY
    expense_date: str = ""
    description: str = ""
    vendor: str = ""
    receipt_path: str = ""
    tax_deductible: bool = False
    tax_category: str = ""
    gst_rate: float = 0.0
    gst_amount: float = 0.0
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), vessel_id=d.get('vessel_id', 0) or 0, vessel_name=d.get('vessel_name', ''),
                   trip_id=d.get('trip_id'), category=d.get('category', ''), amount=d.get('amount', 0.0) or 0.0,
                   currency=d.get('currency', DEFAULT_CURRENCY) or DEFAULT_CURRENCY, expense_date=d.get('expense_date', ''),
                   description=d.get('description', ''), vendor=d.get('vendor', ''),
                   receipt_path=d.get('receipt_path', ''), tax_deductible=bool(d.get('tax_deductible', 0)),
                   tax_category=d.get('tax_category', ''), gst_rate=d.get('gst_rate', 0.0) or 0.0,
                   gst_amount=d.get('gst_amount', 0.0) or 0.0, created_at=d.get('created_at', ''))


@dataclass
class Budget:
    id: int | None = None
    vessel_id: int = 0
    vessel_name: str = ""
    fiscal_year: int = 0
    category: str = ""
    budget_amount: float = 0.0
    spent_amount: float = 0.0
    notes: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), vessel_id=d.get('vessel_id', 0) or 0, vessel_name=d.get('vessel_name', ''),
                   fiscal_year=d.get('fiscal_year', 0) or 0, category=d.get('category', ''),
                   budget_amount=d.get('budget_amount', 0.0) or 0.0,
                   spent_amount=d.get('spent_amount', 0.0) or 0.0,
                   notes=d.get('notes', ''), created_at=d.get('created_at', ''))


@dataclass
class FuelLog:
    id: int | None = None
    trip_id: int | None = None
    vessel_id: int = 0
    vessel_name: str = ""
    gallons: float = 0.0
    cost_per_gallon: float = 0.0
    total_cost: float = 0.0
    fuel_type: str = ""
    vendor: str = ""
    location: str = ""
    engine_hours: float = 0.0
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), trip_id=d.get('trip_id'), vessel_id=d.get('vessel_id', 0) or 0,
                   vessel_name=d.get('vessel_name', ''), gallons=d.get('gallons', 0.0) or 0.0,
                   cost_per_gallon=d.get('cost_per_gallon', 0.0) or 0.0,
                   total_cost=d.get('total_cost', 0.0) or 0.0,
                   fuel_type=d.get('fuel_type', ''), vendor=d.get('vendor', ''),
                   location=d.get('location', ''), engine_hours=d.get('engine_hours', 0.0) or 0.0,
                   created_at=d.get('created_at', ''))


@dataclass
class CrewMember:
    id: int | None = None
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    phone: str = ""
    emergency_contact: str = ""
    emergency_phone: str = ""
    role: str = ""
    date_joined: str = ""
    date_left: str = ""
    status: str = "active"
    notes: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), first_name=d.get('first_name', ''), last_name=d.get('last_name', ''),
                   email=d.get('email', ''), phone=d.get('phone', ''),
                   emergency_contact=d.get('emergency_contact', ''), emergency_phone=d.get('emergency_phone', ''),
                   role=d.get('role', ''), date_joined=d.get('date_joined', ''),
                   date_left=d.get('date_left', ''), status=d.get('status', 'active'),
                   notes=d.get('notes', ''), created_at=d.get('created_at', ''))


@dataclass
class Certification:
    id: int | None = None
    crew_member_id: int = 0
    name: str = ""
    issuing_body: str = ""
    cert_number: str = ""
    category: str = ""
    issue_date: str = ""
    expiry_date: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), crew_member_id=d.get('crew_member_id', 0) or 0, name=d.get('name', ''),
                   issuing_body=d.get('issuing_body', ''), cert_number=d.get('cert_number', ''),
                   category=d.get('category', ''), issue_date=d.get('issue_date', ''),
                   expiry_date=d.get('expiry_date', ''), created_at=d.get('created_at', ''))


@dataclass
class TrainingRecord:
    id: int | None = None
    crew_member_id: int = 0
    course_name: str = ""
    provider: str = ""
    date_completed: str = ""
    expiry_date: str = ""
    cost: float = 0.0
    notes: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), crew_member_id=d.get('crew_member_id', 0) or 0,
                   course_name=d.get('course_name', ''), provider=d.get('provider', ''),
                   date_completed=d.get('date_completed', ''), expiry_date=d.get('expiry_date', ''),
                   cost=d.get('cost', 0.0) or 0.0, notes=d.get('notes', ''),
                   created_at=d.get('created_at', ''))


@dataclass
class WatchSchedule:
    id: int | None = None
    crew_member_id: int = 0
    vessel_id: int = 0
    date: str = ""
    start_time: str = ""
    end_time: str = ""
    role_on_watch: str = ""
    notes: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), crew_member_id=d.get('crew_member_id', 0) or 0,
                   vessel_id=d.get('vessel_id', 0) or 0, date=d.get('date', ''),
                   start_time=d.get('start_time', ''), end_time=d.get('end_time', ''),
                   role_on_watch=d.get('role_on_watch', ''), notes=d.get('notes', ''),
                   created_at=d.get('created_at', ''))


@dataclass
class TaskPart:
    id: int | None = None
    task_id: int = 0
    item_id: int = 0
    quantity_used: int = 1
    cost_per_unit: float = 0.0
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), task_id=d.get('task_id', 0) or 0, item_id=d.get('item_id', 0) or 0,
                   quantity_used=d.get('quantity_used', 1) or 1, cost_per_unit=d.get('cost_per_unit', 0.0) or 0.0,
                   created_at=d.get('created_at', ''))


@dataclass
class TaskTemplate:
    id: int | None = None
    name: str = ""
    system: str = ""
    description: str = ""
    priority: str = "medium"
    interval_days: int | None = None
    interval_hours: float | None = None
    default_vessel_type: str = ""
    created_at: str = ""

    @classmethod
    def from_dict(cls, d):
        return cls(id=d.get('id'), name=d.get('name', ''), system=d.get('system', ''),
                   description=d.get('description', ''), priority=d.get('priority', 'medium'),
                   interval_days=d.get('interval_days'), interval_hours=d.get('interval_hours'),
                   default_vessel_type=d.get('default_vessel_type', ''), created_at=d.get('created_at', ''))


class DatabaseError(Exception):
    pass


class ValidationError(Exception):
    pass


class ResourceError(Exception):
    pass


class SecurityError(Exception):
    pass


def hash_pin(pin: str) -> str:
    """PBKDF2-HMAC-SHA256 PIN hash. Format: pbkdf2_sha256$iterations$salt$digest."""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERATIONS)
    return f"pbkdf2_sha256${PIN_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    if not stored:
        return False
    try:
        algo, iterations, salt_hex, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


class DataValidator:
    @staticmethod
    def required(val, field):
        stripped = (val or "").strip()
        if not stripped:
            raise ValidationError(f"{field} cannot be empty")
        return stripped

    @staticmethod
    def maxlen(val, field, mx=255):
        if len(val or "") > mx:
            raise ValidationError(f"{field} too long (max {mx})")
        return val

    @staticmethod
    def to_float(val, field, default=0.0):
        if val is None or (isinstance(val, str) and not val.strip()):
            return default
        try:
            return float(val)
        except (TypeError, ValueError):
            raise ValidationError(f"{field} must be a number")

    @staticmethod
    def to_int(val, field, default=0):
        if val is None or (isinstance(val, str) and not val.strip()):
            return default
        try:
            return int(float(val))
        except (TypeError, ValueError):
            raise ValidationError(f"{field} must be a whole number")

    @staticmethod
    def date_optional(val, field):
        s = (val or "").strip()
        if not s:
            return s
        try:
            return parse_date_input(s)
        except ValueError:
            raise ValidationError(f"{field} must be a valid date (for example {date_input_hint()} or YYYY-MM-DD)")

    @staticmethod
    def time_optional(val, field):
        s = (val or "").strip()
        if not s:
            return s
        for pattern in ("%H:%M", "%H:%M:%S"):
            try:
                return datetime.datetime.strptime(s, pattern).strftime("%H:%M")
            except ValueError:
                continue
        raise ValidationError(f"{field} must be in HH:MM format")

    @staticmethod
    def validate_vessel(v):
        DataValidator.required(v.name, "Vessel name")
        DataValidator.maxlen(v.name, "Vessel name")
        DataValidator.maxlen(v.vessel_type, "Vessel type", 100)
        DataValidator.maxlen(v.engine_make, "Engine make", 100)
        DataValidator.maxlen(v.engine_model, "Engine model", 100)
        DataValidator.maxlen(v.flag_state, "Flag state", 100)
        DataValidator.maxlen(v.port_of_registry, "Port of registry", 120)
        DataValidator.maxlen(v.official_number, "Official number", 60)
        DataValidator.maxlen(v.imo_number, "IMO number", 20)
        if (v.engine_hours or 0) < 0:
            raise ValidationError("Engine hours cannot be negative")
        v.registration_expiry = DataValidator.date_optional(
            v.registration_expiry, "Registration expiry")
        imo = (v.imo_number or "").strip()
        if imo:
            v.imo_number = imo
            if not imo.isdigit() or len(imo) != 7:
                raise ValidationError("IMO number must be exactly 7 digits")
            if JURISDICTIONS_AVAILABLE and not imo_number_valid(imo):
                raise ValidationError(
                    "IMO number fails the check-digit test (verify the seventh digit)")

    @staticmethod
    def validate_task(t):
        if t.vessel_id <= 0:
            raise ValidationError("Select a vessel")
        DataValidator.required(t.task_name, "Task name")
        DataValidator.maxlen(t.task_name, "Task name")
        if t.status not in ('pending', 'in_progress', 'completed', 'overdue'):
            raise ValidationError(f"Invalid status: {t.status}")
        if t.priority not in ('low', 'medium', 'high', 'critical'):
            raise ValidationError(f"Invalid priority: {t.priority}")
        if t.interval_days is not None and t.interval_days <= 0:
            raise ValidationError("Interval (days) must be positive")
        if t.interval_hours is not None and t.interval_hours <= 0:
            raise ValidationError("Interval (hours) must be positive")
        if (t.cost or 0) < 0:
            raise ValidationError("Cost cannot be negative")
        t.next_due = DataValidator.date_optional(t.next_due, "Due date")

    @staticmethod
    def validate_stock(cur, mini):
        if cur < 0:
            raise ValidationError("Stock cannot be negative")
        if mini < 0:
            raise ValidationError("Minimum stock cannot be negative")

    @staticmethod
    def validate_item_name(n):
        s = (n or "").strip()
        if not s:
            raise ValidationError("Item name cannot be empty")
        return s

    @staticmethod
    def validate_supplier(s):
        DataValidator.required(s.name, "Supplier name")
        DataValidator.maxlen(s.name, "Supplier name")
        DataValidator.maxlen(s.contact, "Contact", 100)
        DataValidator.maxlen(s.phone, "Phone", 50)
        DataValidator.maxlen(s.email, "Email", 150)
        email = (s.email or "").strip()
        if email and "@" not in email:
            raise ValidationError("Supplier email must contain @")

    @staticmethod
    def validate_crew_member(c):
        DataValidator.required(c.first_name, "First name")
        DataValidator.maxlen(c.first_name, "First name", 100)
        DataValidator.required(c.last_name, "Last name")
        DataValidator.maxlen(c.last_name, "Last name", 100)
        DataValidator.required(c.role, "Role")
        DataValidator.maxlen(c.role, "Role", 100)
        if c.status not in ('active', 'inactive', 'terminated'):
            raise ValidationError("Invalid crew status")
        c.date_joined = DataValidator.date_optional(c.date_joined, "Date joined")
        c.date_left = DataValidator.date_optional(c.date_left, "Date left")
        if c.date_joined and c.date_left and c.date_left < c.date_joined:
            raise ValidationError("Date left cannot be before date joined")

    @staticmethod
    def validate_certification(c):
        DataValidator.required(c.name, "Certification name")
        DataValidator.maxlen(c.name, "Certification name")
        if c.crew_member_id <= 0:
            raise ValidationError("Select a crew member")
        c.issue_date = DataValidator.date_optional(c.issue_date, "Issue date")
        c.expiry_date = DataValidator.date_optional(c.expiry_date, "Expiry date")
        if c.issue_date and c.expiry_date and c.expiry_date < c.issue_date:
            raise ValidationError("Expiry date cannot be before issue date")

    @staticmethod
    def validate_training(t):
        DataValidator.required(t.course_name, "Course name")
        DataValidator.maxlen(t.course_name, "Course name")
        if t.crew_member_id <= 0:
            raise ValidationError("Select a crew member")
        if (t.cost or 0) < 0:
            raise ValidationError("Cost cannot be negative")
        t.date_completed = DataValidator.date_optional(t.date_completed, "Date completed")
        t.expiry_date = DataValidator.date_optional(t.expiry_date, "Expiry date")
        if t.date_completed and t.expiry_date and t.expiry_date < t.date_completed:
            raise ValidationError("Expiry date cannot be before completion date")

    @staticmethod
    def validate_watch_schedule(w):
        if w.crew_member_id <= 0:
            raise ValidationError("Select a crew member")
        DataValidator.required(w.date, "Date")
        w.date = DataValidator.date_optional(w.date, "Date")
        DataValidator.required(w.start_time, "Start time")
        DataValidator.required(w.end_time, "End time")
        w.start_time = DataValidator.time_optional(w.start_time, "Start time")
        w.end_time = DataValidator.time_optional(w.end_time, "End time")

    @staticmethod
    def validate_task_part(tp):
        if tp.task_id <= 0:
            raise ValidationError("Select a task")
        if tp.item_id <= 0:
            raise ValidationError("Select an inventory item")
        tp.quantity_used = DataValidator.to_int(tp.quantity_used, "Quantity", 1)
        if tp.quantity_used < 1:
            raise ValidationError("Quantity must be at least 1")
        tp.cost_per_unit = DataValidator.to_float(tp.cost_per_unit or 0.0, "Cost per unit")
        if tp.cost_per_unit < 0:
            raise ValidationError("Cost per unit cannot be negative")

    @staticmethod
    def validate_template(t):
        DataValidator.required(t.name, "Template name")
        DataValidator.maxlen(t.name, "Template name")
        if t.interval_days is not None and t.interval_days <= 0:
            raise ValidationError("Interval (days) must be positive")
        if t.interval_hours is not None and t.interval_hours <= 0:
            raise ValidationError("Interval (hours) must be positive")

    @staticmethod
    def datetime_optional(val, field):
        s = (val or "").strip()
        if not s:
            return s
        for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(s, pattern).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                continue
        raise ValidationError(f"{field} must be a valid date/time (YYYY-MM-DD HH:MM)")

    @staticmethod
    def validate_item_fields(name, pn, cat, stock, minstock, cost):
        name = DataValidator.required(name, "Item name")
        DataValidator.maxlen(name, "Item name")
        DataValidator.maxlen(pn, "Part number", 80)
        DataValidator.maxlen(cat, "Category", 100)
        stock = DataValidator.to_int(stock, "Stock")
        minstock = DataValidator.to_int(minstock, "Minimum stock")
        DataValidator.validate_stock(stock, minstock)
        cost = DataValidator.to_float(cost, "Unit cost")
        if cost < 0:
            raise ValidationError("Unit cost cannot be negative")
        return name, (pn or "").strip(), (cat or "").strip(), stock, minstock, cost

    @staticmethod
    def validate_trip(t):
        if t.vessel_id <= 0:
            raise ValidationError("Select a vessel")
        DataValidator.required(t.destination, "Destination")
        DataValidator.maxlen(t.destination, "Destination")
        t.departure = DataValidator.datetime_optional(t.departure, "Departure")
        t.arrival = DataValidator.datetime_optional(t.arrival, "Arrival")
        if t.departure and t.arrival and t.arrival < t.departure:
            raise ValidationError("Arrival cannot be before departure")
        t.distance = DataValidator.to_float(t.distance, "Distance")
        t.fuel_used = DataValidator.to_float(t.fuel_used, "Fuel used")
        if t.distance < 0 or t.fuel_used < 0:
            raise ValidationError("Distance and fuel used cannot be negative")

    @staticmethod
    def validate_fuel_log(fl):
        if fl.vessel_id <= 0:
            raise ValidationError("Select a vessel")
        fl.gallons = DataValidator.to_float(fl.gallons, "Gallons")
        if fl.gallons <= 0:
            raise ValidationError("Gallons must be positive")
        fl.cost_per_gallon = DataValidator.to_float(fl.cost_per_gallon, "Cost per gallon")
        fl.total_cost = DataValidator.to_float(fl.total_cost, "Total cost")
        if fl.cost_per_gallon < 0 or fl.total_cost < 0:
            raise ValidationError("Fuel costs cannot be negative")
        fl.engine_hours = DataValidator.to_float(fl.engine_hours, "Engine hours")
        if fl.engine_hours < 0:
            raise ValidationError("Engine hours cannot be negative")

# =============================================================================
# CONFIGURATION
# =============================================================================
class AppConfig:
    def __init__(self):
        self.window_x = 100
        self.window_y = 100
        self.window_width = 1200
        self.window_height = 800
        self.due_soon_days = 7
        self.backup_retention_days = 30
        self.auto_backup = True
        self.backup_interval_hours = 24
        # Security / compliance
        self.require_pin = False
        self.pin_hash = ""
        self.session_timeout_minutes = 30
        self.audit_retention_days = 365
        self.data_retention_days = 730
        self.prune_old_data = False
        # Financial / company
        self.company_name = ""
        # Caribbean-friendly defaults: Trinidad and Tobago, TTD, en_TT and VAT.
        # Every value is a preset and can be changed in Preferences.
        self.country = DEFAULT_COUNTRY_CODE
        self.locale = DEFAULT_LOCALE
        self.timezone = DEFAULT_TIMEZONE
        self.date_format = DEFAULT_DATE_FORMAT
        self.currency = DEFAULT_CURRENCY
        self.tax_regime = DEFAULT_TAX_REGIME
        self.tax_rate = DEFAULT_TAX_RATE
        self.gst_rate = DEFAULT_TAX_RATE
        self.fiscal_year_start = "01-01"
        self.jurisdiction_preset = DEFAULT_JURISDICTION
        self.jurisdiction_ruleset_id = DEFAULT_JURISDICTION
        self.jurisdiction_ruleset_version = "1.0.0"
        self.jurisdiction_ruleset_updated_at = ""
        self.allow_custom_rulesets = True
        self.show_guardrails = True
        self.verify_tax_rate = True

    def items(self):
        return ((k, getattr(self, k)) for k in dir(self) if not k.startswith('_') and not callable(getattr(self, k)))


class ConfigManager:
    def __init__(self, cf=CONFIG_FILE):
        self.config_file = cf
        self._config = AppConfig()
        self._lock = threading.RLock()
        self._loaded_keys = set()
        self._load_config()
        self._ensure_jurisdiction_defaults()

    def _load_config(self):
        try:
            raw = secure_read_bytes(self.config_file, decrypt=True)
            uc = json.loads(raw.decode('utf-8'))
        except FileNotFoundError:
            return
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            # Legacy plaintext fallback
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    uc = json.load(f)
            except (json.JSONDecodeError, OSError) as e2:
                logger.warning("Config load failed: %s", e2)
                return
        if not isinstance(uc, dict):
            logger.warning("Config file does not contain an object; ignoring it")
            return
        defaults = AppConfig()
        self._loaded_keys = set(uc.keys())
        with self._lock:
            for k, v in uc.items():
                if not hasattr(defaults, k):
                    continue
                try:
                    v = self._coerce(getattr(defaults, k), v, k)
                except (TypeError, ValueError) as e:
                    logger.warning("Ignoring invalid config value for %s (%r): %s", k, v, e)
                    continue
                setattr(self._config, k, v)

    def _ensure_jurisdiction_defaults(self):
        """Apply the active (or default) ruleset to keys the user has not set.

        This makes the Caribbean guard rails the default for every install,
        while explicit user preferences always win.
        """
        registry = _load_jurisdiction_registry(
            allow_custom=bool(getattr(self._config, "allow_custom_rulesets", True)))
        if registry is None:
            return
        requested = getattr(self._config, "jurisdiction_preset", "") or DEFAULT_JURISDICTION
        ruleset = registry.get(requested) or registry.default()
        if ruleset is None:
            return
        defaults = ruleset.get_defaults()
        with self._lock:
            for key, value in defaults.items():
                if key in self._loaded_keys:
                    continue
                if hasattr(self._config, key):
                    setattr(self._config, key, value)
            # Keep the legacy gst_rate field and the new tax_rate field aligned.
            if "gst_rate" in self._loaded_keys:
                try:
                    self._config.tax_rate = float(self._config.gst_rate)
                except (TypeError, ValueError):
                    self._config.tax_rate = 0.0
            elif "tax_rate" in self._loaded_keys:
                try:
                    self._config.gst_rate = float(self._config.tax_rate)
                except (TypeError, ValueError):
                    self._config.gst_rate = 0.0
            else:
                self._config.gst_rate = float(defaults.get("tax_rate", 0.0))
            if "currency" not in self._loaded_keys:
                self._config.currency = ruleset.currency
            if "locale" not in self._loaded_keys:
                self._config.locale = ruleset.locale
            if "date_format" not in self._loaded_keys:
                self._config.date_format = ruleset.date_format
            if "country" not in self._loaded_keys:
                self._config.country = ruleset.country_code
            if "timezone" not in self._loaded_keys:
                self._config.timezone = ruleset.timezone
            self._config.jurisdiction_ruleset_id = ruleset.id
            self._config.jurisdiction_ruleset_version = ruleset.ruleset_version
            self._config.jurisdiction_ruleset_updated_at = ruleset.updated_at

    @staticmethod
    def _coerce(default, value, key=""):
        """Keep hand-edited or older config files from breaking startup."""
        if isinstance(default, bool):
            if isinstance(value, bool):
                return value
            text = str(value).strip().lower()
            if text in ("1", "true", "yes", "on"):
                return True
            if text in ("0", "false", "no", "off", ""):
                return False
            raise ValueError("expected a boolean")
        if isinstance(default, int):
            n = int(value)
            if n < 0 and key not in ("window_x", "window_y"):
                raise ValueError("expected a non-negative integer")
            return n
        if isinstance(default, float):
            n = float(value)
            if n < 0:
                raise ValueError("expected a non-negative number")
            return n
        if isinstance(default, str):
            if value is None:
                return ""
            return str(value)
        return value

    def get(self, k, d=None):
        with self._lock:
            return getattr(self._config, k, d)

    def set(self, k, v):
        with self._lock:
            if not hasattr(self._config, k):
                logger.warning("Unknown config key ignored: %s", k)
                return False
            setattr(self._config, k, v)
            return True

    def save(self):
        try:
            _secure_dir_permissions(os.path.dirname(os.path.abspath(self.config_file)) or CONFIG_DIR, 0o700)
            data = json.dumps(dict(self._config.items()), indent=2).encode('utf-8')
            secure_write_bytes(self.config_file, data, encrypt=True, mode=0o600)
        except Exception as e:
            logger.error("Config save failed: %s", e)
            raise

def _sqlite_has_fts5() -> bool:
    """Return True when the linked SQLite build includes the FTS5 extension."""
    try:
        with sqlite3.connect(":memory:") as conn:
            options = [str(row[0]) for row in conn.execute("PRAGMA compile_options")]
        return any("ENABLE_FTS5" in option for option in options)
    except sqlite3.Error:
        return False


def _search_trigger_sql(table: str, entity_type: str, title_expr: str, body_expr: str) -> str:
    """Build sync triggers for a search-backed table (static call-site names)."""
    template = """
CREATE TRIGGER IF NOT EXISTS trg_search___TABLE___ai AFTER INSERT ON __TABLE__ BEGIN
    INSERT INTO search_index(entity_type, entity_id, title, body)
    VALUES ('__ENTITY__', new.id, __TITLE__, __BODY__);
END;
CREATE TRIGGER IF NOT EXISTS trg_search___TABLE___ad AFTER DELETE ON __TABLE__ BEGIN
    DELETE FROM search_index WHERE entity_type='__ENTITY__' AND entity_id=old.id;
END;
CREATE TRIGGER IF NOT EXISTS trg_search___TABLE___au AFTER UPDATE ON __TABLE__ BEGIN
    DELETE FROM search_index WHERE entity_type='__ENTITY__' AND entity_id=old.id;
    INSERT INTO search_index(entity_type, entity_id, title, body)
    VALUES ('__ENTITY__', new.id, __TITLE__, __BODY__);
END;
"""
    return (
        template.replace("__TABLE__", table)
        .replace("__ENTITY__", entity_type)
        .replace("__TITLE__", title_expr)
        .replace("__BODY__", body_expr)
    )


def _schema_v14_sql() -> str:
    """Schema v14: efficiency indexes, caches, queues, and integrity helpers."""
    sql = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    checksum TEXT,
    app_build TEXT,
    description TEXT
);
CREATE TABLE IF NOT EXISTS db_version (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    version INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO db_version(id, version) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS summary_cache (
    cache_key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    source_version INTEGER NOT NULL,
    computed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER DEFAULT 0,
    params_encrypted BLOB,
    result_ref TEXT,
    error_redacted TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    op_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    payload_encrypted BLOB,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_error_redacted TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_outbox_pending ON outbox(status, next_attempt_at);
CREATE TABLE IF NOT EXISTS audit_chain (
    audit_id INTEGER PRIMARY KEY REFERENCES audit_log(id),
    seq INTEGER NOT NULL UNIQUE,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    device_id TEXT,
    verified_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_chain_seq ON audit_chain(seq);
CREATE INDEX IF NOT EXISTS idx_audit_chain_hash ON audit_chain(entry_hash);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    original_name TEXT,
    mime_type TEXT,
    size_bytes INTEGER,
    sha256 TEXT,
    encrypted_path TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_attachments_entity ON attachments(entity_type, entity_id);
CREATE TABLE IF NOT EXISTS rule_packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    jurisdiction TEXT NOT NULL,
    version TEXT NOT NULL,
    effective_from TEXT,
    effective_to TEXT,
    manifest_sha256 TEXT NOT NULL,
    signature TEXT,
    active INTEGER NOT NULL DEFAULT 0,
    installed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(jurisdiction, version)
);
CREATE INDEX IF NOT EXISTS idx_rulepacks_active ON rule_packs(jurisdiction, active, effective_from);
CREATE INDEX IF NOT EXISTS idx_mt_vessel_due ON maintenance_tasks(vessel_id, next_due, status);
CREATE INDEX IF NOT EXISTS idx_mt_priority ON maintenance_tasks(priority, status);
CREATE INDEX IF NOT EXISTS idx_ii_category ON inventory_items(category);
CREATE INDEX IF NOT EXISTS idx_ii_part_number ON inventory_items(part_number COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_exp_category_date ON expenses(category, expense_date);
CREATE INDEX IF NOT EXISTS idx_exp_vendor ON expenses(vendor);
CREATE INDEX IF NOT EXISTS idx_cert_expiry_crew ON certifications(expiry_date, crew_member_id);
CREATE INDEX IF NOT EXISTS idx_train_expiry ON training_records(expiry_date);
CREATE INDEX IF NOT EXISTS idx_watch_date_vessel ON watch_schedules(date, vessel_id);
CREATE INDEX IF NOT EXISTS idx_st_created ON stock_transactions(created_at);
CREATE INDEX IF NOT EXISTS idx_fuel_created ON fuel_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_user_action ON audit_log(user, action, timestamp);
CREATE INDEX IF NOT EXISTS idx_users_active_role ON users(active, role);
INSERT OR IGNORE INTO app_settings(key, value) VALUES
    ('last_vacuum_at', ''),
    ('last_integrity_check_at', ''),
    ('last_backup_at', ''),
    ('last_backup_sha256', ''),
    ('db_uuid', ''),
    ('device_id', ''),
    ('maintenance_due_lookahead_days', '30'),
    ('cert_expiry_lookahead_days', '60'),
    ('export_page_size', '500'),
    ('cache_ttl_seconds', '300'),
    ('time_source_offset_seconds', '0'),
    ('last_rulepack_version', '');
"""
    if _sqlite_has_fts5():
        sql += """
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    entity_type UNINDEXED,
    entity_id UNINDEXED,
    title,
    body,
    tokenize='unicode61'
);
"""
    else:
        sql += """
CREATE TABLE IF NOT EXISTS search_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    title TEXT,
    body TEXT
);
CREATE INDEX IF NOT EXISTS idx_search_entity ON search_index(entity_type, entity_id);
"""
    sql += _search_trigger_sql(
        "vessels", "vessel", "new.name",
        "coalesce(new.vessel_type,'') || ' ' || coalesce(new.current_location,'')",
    )
    sql += _search_trigger_sql(
        "inventory_items", "inventory", "new.name",
        "coalesce(new.part_number,'') || ' ' || coalesce(new.category,'')",
    )
    sql += _search_trigger_sql(
        "maintenance_tasks", "task", "new.task_name",
        "coalesce(new.system,'') || ' ' || coalesce(new.description,'')",
    )
    sql += _search_trigger_sql(
        "trip_logs", "trip", "'Trip ' || new.id",
        "coalesce(new.destination,'') || ' ' || coalesce(new.departure,'') || ' ' || coalesce(new.arrival,'')",
    )
    sql += _search_trigger_sql(
        "expenses", "expense", "coalesce(new.description,'Expense ' || new.id)",
        "coalesce(new.vendor,'') || ' ' || coalesce(new.category,'')",
    )
    sql += _search_trigger_sql(
        "crew_members", "crew", "new.first_name || ' ' || new.last_name",
        "coalesce(new.role,'') || ' ' || coalesce(new.email,'')",
    )
    sql += """
INSERT INTO search_index(entity_type, entity_id, title, body)
SELECT 'vessel', id, name, coalesce(vessel_type,'') || ' ' || coalesce(current_location,'') FROM vessels;
INSERT INTO search_index(entity_type, entity_id, title, body)
SELECT 'inventory', id, name, coalesce(part_number,'') || ' ' || coalesce(category,'') FROM inventory_items;
INSERT INTO search_index(entity_type, entity_id, title, body)
SELECT 'task', id, task_name, coalesce(system,'') || ' ' || coalesce(description,'') FROM maintenance_tasks;
INSERT INTO search_index(entity_type, entity_id, title, body)
SELECT 'trip', id, 'Trip ' || id, coalesce(destination,'') || ' ' || coalesce(departure,'') || ' ' || coalesce(arrival,'') FROM trip_logs;
INSERT INTO search_index(entity_type, entity_id, title, body)
SELECT 'expense', id, coalesce(description,'Expense ' || id), coalesce(vendor,'') || ' ' || coalesce(category,'') FROM expenses;
INSERT INTO search_index(entity_type, entity_id, title, body)
SELECT 'crew', id, first_name || ' ' || last_name, coalesce(role,'') || ' ' || coalesce(email,'') FROM crew_members;
UPDATE app_settings SET value='14' WHERE key='schema_version';
"""
    for version in range(1, 15):
        sql += (
            f"INSERT OR IGNORE INTO schema_migrations(version, description) "
            f"VALUES({version}, 'schema v{version}');\n"
        )
    return sql


# =============================================================================
# DATABASE
# =============================================================================
class DatabaseConnectionPool:
    def __init__(self, db_path, max_connections=3, timeout=30.0):
        self.db_path = db_path
        self.max_connections = max_connections
        self.timeout = timeout
        self._connections = Queue(max_connections)
        self._in_use = set()
        self._lock = threading.RLock()
        self._closed = False
        for _ in range(max_connections):
            self._connections.put(self._create_connection())

    def _create_connection(self):
        try:
            conn = sqlite3.connect(self.db_path, timeout=5, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA cell_size_check=ON")
            conn.execute("PRAGMA cache_size=-64000")
            conn.execute("PRAGMA temp_store=MEMORY")
            with contextlib.suppress(Exception):
                _secure_path_permissions(self.db_path, 0o600)
            return conn
        except sqlite3.Error as e:
            raise DatabaseError(f"DB connection failed: {e}") from e

    def _health_check(self, conn):
        try:
            conn.execute("SELECT 1")
            return True
        except sqlite3.Error:
            return False

    @contextmanager
    def get_connection(self):
        if self._closed:
            raise DatabaseError("Pool closed")
        conn = None
        try:
            conn = self._acquire()
            yield conn
            conn.commit()
        except sqlite3.Error as e:
            if conn:
                conn.rollback()
            raise DatabaseError(f"DB error: {e}") from e
        except Exception:
            if conn:
                conn.rollback()
            raise
        finally:
            if conn:
                self._release(conn)

    def _acquire(self):
        deadline = time.monotonic() + self.timeout
        delay = 0.05
        failures = 0
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                conn = self._connections.get(timeout=min(delay, rem))
            except Empty:
                delay = min(delay * 1.5, 1.0)
                continue
            if self._health_check(conn):
                with self._lock:
                    if not self._closed:
                        self._in_use.add(id(conn))
                        return conn
                conn.close()
                break
            conn.close()
            failures += 1
            time.sleep(min(0.05 * failures, 0.5))
        raise DatabaseError(f"Timeout after {self.timeout:.0f}s waiting for a database connection")

    def _release(self, conn):
        try:
            with self._lock:
                self._in_use.discard(id(conn))
            if not self._closed and self._health_check(conn):
                try:
                    self._connections.put_nowait(conn)
                except Full:
                    conn.close()
            else:
                conn.close()
                if not self._closed:
                    try:
                        self._connections.put_nowait(self._create_connection())
                    except (Full, sqlite3.Error, DatabaseError):
                        pass
        except (Full, sqlite3.Error):
            with contextlib.suppress(Exception):
                conn.close()

    def close_all(self):
        # Never block the caller while closing: waiting for the WAL checkpoint
        # or a busy lock here used to freeze the UI for 5 seconds per pooled
        # connection (15s with the default pool) whenever another reader was
        # active. A PASSIVE checkpoint does not wait and a zero busy timeout
        # makes close() return immediately.
        with self._lock:
            if self._closed:
                return
            self._closed = True
            conns = []
            while not self._connections.empty():
                try:
                    conns.append(self._connections.get_nowait())
                except Empty:
                    break
        for c in conns:
            with contextlib.suppress(Exception):
                c.execute("PRAGMA busy_timeout=0")
            with contextlib.suppress(Exception):
                c.execute("PRAGMA wal_checkpoint(PASSIVE)")
            with contextlib.suppress(Exception):
                c.close()
        with self._lock:
            self._in_use.clear()


class DatabaseMetrics:
    def __init__(self):
        self._lock = threading.RLock()
        self._q = 0
        self._e = 0
        self._t = 0.0
        self._slow = 1.0

    def record_success(self, d):
        with self._lock:
            self._q += 1
            self._t += d
        if d > self._slow:
            logger.warning("Slow query: %.3fs", d)

    def record_error(self, d):
        with self._lock:
            self._e += 1
            self._t += d


class ThreadSafeDatabase:
    def __init__(self, db_path: str = DATABASE_FILE):
        self.db_path = db_path
        try:
            os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        except OSError as e:
            raise DatabaseError(f"Cannot create database directory: {e}") from e
        self.connection_pool = DatabaseConnectionPool(db_path, max_connections=3)
        self._qlock = threading.RLock()
        self._metrics = DatabaseMetrics()
        self._vcache: dict[int, str] = {}
        self._vlock = threading.RLock()
        self._chain_lock = threading.RLock()
        self._ensure()

    # ---- backups / recovery ----
    @staticmethod
    def _validate_backup_path(path: str) -> str:
        p = Path(path).resolve()
        allowed = Path(BACKUP_DIR).resolve()
        try:
            p.relative_to(allowed)
        except ValueError:
            raise ValidationError(f"Backup path must be under {allowed}")
        if "'" in str(p):
            raise ValidationError("Invalid characters in backup path")
        return str(p)

    def _remove_sidecars(self):
        for suffix in ("-wal", "-shm"):
            p = self.db_path + suffix
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass

    def _ensure(self):
        logger.info("DB integrity check")
        if not self._verify():
            if os.path.exists(self.db_path) and os.stat(self.db_path).st_size > 0:
                logger.warning("Database file failed header/size verification; attempting recovery")
                self._quarantine_db()
                if self._restore_backup():
                    logger.info("Database restored from a verified backup")
                else:
                    logger.warning("No usable backup found; creating a new database")
                    self._init_new()
            else:
                self._init_new()
            # A restored backup may predate the current schema, so always bring
            # the recovered database up to date before using it.
            self._migrate()
            self.prune_old_data()
            return
        if not self._integrity_check()["healthy"]:
            self._handle_corruption()
        self._migrate()
        self.prune_old_data()

    def _verify(self):
        if not os.path.exists(self.db_path):
            return False
        try:
            if os.stat(self.db_path).st_size == 0:
                return False
            with open(self.db_path, 'rb') as f:
                return f.read(16).startswith(b'SQLite format 3')
        except OSError:
            return False

    def _integrity_check(self):
        r = {"healthy": False, "errors": []}
        try:
            with self.connection_pool.get_connection() as conn:
                q = conn.execute("PRAGMA quick_check").fetchone()
                if q[0] != "ok":
                    r["errors"].append(f"Check failed: {q[0]}")
                    full = conn.execute("PRAGMA integrity_check").fetchall()
                    r["errors"].extend(row[0] for row in full if row[0] != "ok")
                    return r
                fk = conn.execute("PRAGMA foreign_key_check").fetchall()
                if fk:
                    r["errors"].extend(f"FK violation: {row[0]}/{row[1]}" for row in fk)
                r["healthy"] = len(r["errors"]) == 0
        except sqlite3.Error as e:
            r["errors"].append(str(e))
        return r

    def _quarantine_db(self):
        try:
            d = Path(BACKUP_DIR) / "emergency"
            d.mkdir(parents=True, exist_ok=True)
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S%f")
            dest = d / (f"unverified_{ts}.db")
            shutil.copy2(self.db_path, str(dest))
            logger.warning("Quarantined unverified database at %s", dest)
        except Exception as e:
            logger.exception("Quarantine failed: %s", e)

    def _handle_corruption(self):
        logger.error("Database integrity check failed; attempting automatic recovery")
        bp = self._create_emergency_backup("corruption")
        try:
            with self.connection_pool.get_connection() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            logger.warning("VACUUM after corruption failed: %s", e)
        if self._restore_backup():
            return
        if bp and self._restore_specific(bp):
            return
        self._init_new()

    def _create_emergency_backup(self, reason: str):
        try:
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S%f")
            d = Path(BACKUP_DIR) / "emergency"
            d.mkdir(parents=True, exist_ok=True)
            bp = d / (f"emergency_{reason}_{ts}.db")
            bp_str = self._validate_backup_path(str(bp))
            with self.connection_pool.get_connection() as conn:
                conn.execute("VACUUM INTO ?", (bp_str,))
            with sqlite3.connect(bp_str) as v:
                if v.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    Path(bp_str).unlink(missing_ok=True)
                    return None
            return bp_str
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            logger.warning("Emergency backup failed: %s", e)
            return None

    def _migrate(self):
        bp = None
        try:
            with self.connection_pool.get_connection() as conn:
                cv = conn.execute("PRAGMA user_version").fetchone()[0]
                if cv > MAX_SCHEMA_VERSION:
                    logger.warning("Database schema v%d is newer than this build (v%d)", cv, MAX_SCHEMA_VERSION)
                needed = [(v, sql) for v, sql in sorted(self._migrations().items()) if v > cv]
            if not needed:
                return
            try:
                bp = self._create_emergency_backup("pre_migration")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                logger.warning("Pre-migration backup skipped: %s", e)
                bp = None
            with self.connection_pool.get_connection() as conn:
                conn.execute("PRAGMA foreign_keys=OFF")
                try:
                    for v, sql in needed:
                        self._exec_migration(conn, sql)
                        conn.commit()
                        conn.execute(f"PRAGMA user_version={v}")
                        conn.commit()
                finally:
                    conn.execute("PRAGMA foreign_keys=ON")
            logger.info("Database migrated through schema version %d", needed[-1][0])
        except Exception as e:
            logger.exception("Migration failed: %s", e)
            if bp and self._restore_specific(bp):
                logger.warning("Restored pre-migration backup after failure")
            raise

    @staticmethod
    def _split_sql(sql: str):
        stmts = []
        cur = []
        in_quote = False
        block_depth = 0
        i = 0
        while i < len(sql):
            ch = sql[i]
            if ch == "'":
                if in_quote and i + 1 < len(sql) and sql[i + 1] == "'":
                    cur.append("''")
                    i += 2
                    continue
                in_quote = not in_quote
                cur.append(ch)
                i += 1
                continue
            if not in_quote and ch.isalpha():
                j = i
                while j < len(sql) and sql[j].isalpha():
                    j += 1
                word = sql[i:j].upper()
                if word == "BEGIN":
                    block_depth += 1
                elif word == "END":
                    block_depth = max(0, block_depth - 1)
                cur.append(sql[i:j])
                i = j
                continue
            if ch == ';' and not in_quote and block_depth == 0:
                stmt = ''.join(cur).strip()
                if stmt:
                    stmts.append(stmt)
                cur = []
            else:
                cur.append(ch)
            i += 1
        tail = ''.join(cur).strip()
        if tail:
            stmts.append(tail)
        return stmts

    @classmethod
    def _exec_migration(cls, conn, sql: str):
        for stmt in cls._split_sql(sql):
            if not stmt:
                continue
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError as e:
                # Makes re-running a partially applied migration safe.
                if "duplicate column name" in str(e).lower():
                    logger.warning("Migration statement skipped (column exists): %s", e)
                    continue
                raise

    def _migrations(self):
        return {
            1: """
CREATE TABLE IF NOT EXISTS vessels (id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL UNIQUE,vessel_type TEXT,engine_make TEXT,engine_model TEXT,current_location TEXT,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS suppliers (id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,contact TEXT,phone TEXT,email TEXT,preferred INTEGER DEFAULT 0,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS inventory_items (id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,part_number TEXT,category TEXT,current_stock INTEGER DEFAULT 0,minimum_stock INTEGER DEFAULT 0,unit_cost REAL,supplier_id INTEGER,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,FOREIGN KEY(supplier_id) REFERENCES suppliers(id));
CREATE TABLE IF NOT EXISTS maintenance_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT,vessel_id INTEGER NOT NULL,system TEXT,task_name TEXT NOT NULL,description TEXT,next_due TEXT,status TEXT DEFAULT 'pending',priority TEXT DEFAULT 'medium',created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,FOREIGN KEY(vessel_id) REFERENCES vessels(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS trip_logs (id INTEGER PRIMARY KEY AUTOINCREMENT,vessel_id INTEGER NOT NULL,departure TEXT,arrival TEXT,destination TEXT,distance REAL,fuel_used REAL,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,FOREIGN KEY(vessel_id) REFERENCES vessels(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS stock_transactions (id INTEGER PRIMARY KEY AUTOINCREMENT,item_id INTEGER NOT NULL,quantity INTEGER,transaction_type TEXT,notes TEXT,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,FOREIGN KEY(item_id) REFERENCES inventory_items(id) ON DELETE CASCADE);
""",
            2: """
CREATE INDEX IF NOT EXISTS idx_mt_vessel ON maintenance_tasks(vessel_id);
CREATE INDEX IF NOT EXISTS idx_mt_status ON maintenance_tasks(status);
CREATE INDEX IF NOT EXISTS idx_ii_supplier ON inventory_items(supplier_id);
CREATE INDEX IF NOT EXISTS idx_tl_vessel ON trip_logs(vessel_id);
CREATE INDEX IF NOT EXISTS idx_st_item ON stock_transactions(item_id);
""",
            3: """
ALTER TABLE maintenance_tasks ADD COLUMN completed_at TEXT;
ALTER TABLE maintenance_tasks ADD COLUMN completed_by TEXT;
""",
            4: """
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vessel_id INTEGER REFERENCES vessels(id) ON DELETE SET NULL,
    trip_id INTEGER REFERENCES trip_logs(id) ON DELETE SET NULL,
    category TEXT NOT NULL,
    amount REAL NOT NULL,
    currency TEXT DEFAULT 'TTD',
    expense_date TEXT NOT NULL,
    description TEXT,
    vendor TEXT,
    receipt_path TEXT,
    tax_deductible INTEGER DEFAULT 0,
    tax_category TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vessel_id INTEGER REFERENCES vessels(id) ON DELETE CASCADE,
    fiscal_year INTEGER NOT NULL,
    category TEXT NOT NULL,
    budget_amount REAL NOT NULL,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(vessel_id, fiscal_year, category)
);
CREATE TABLE IF NOT EXISTS fuel_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id INTEGER REFERENCES trip_logs(id) ON DELETE SET NULL,
    vessel_id INTEGER NOT NULL REFERENCES vessels(id) ON DELETE CASCADE,
    gallons REAL NOT NULL,
    cost_per_gallon REAL,
    total_cost REAL,
    fuel_type TEXT,
    vendor TEXT,
    location TEXT,
    engine_hours REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
""",
            5: """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    user TEXT DEFAULT 'system',
    action TEXT NOT NULL,
    entity_type TEXT,
    entity_id INTEGER,
    old_values TEXT,
    new_values TEXT,
    session_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log(timestamp);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_expenses_vessel ON expenses(vessel_id);
CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(expense_date);
CREATE INDEX IF NOT EXISTS idx_fuel_logs_vessel ON fuel_logs(vessel_id);
CREATE INDEX IF NOT EXISTS idx_budgets_vessel ON budgets(vessel_id);
""",
            6: """
ALTER TABLE expenses ADD COLUMN gst_rate REAL DEFAULT 0.0;
ALTER TABLE expenses ADD COLUMN gst_amount REAL DEFAULT 0.0;
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO app_settings(key, value) VALUES
    ('schema_version', '6'),
    ('company_name', ''),
    ('currency', 'TTD'),
    ('fiscal_year_start', '01-01'),
    ('gst_rate', '12.5'),
    ('audit_retention_days', '365'),
    ('session_timeout_minutes', '30'),
    ('require_pin', 'false'),
    ('pin_hash', ''),
    ('data_retention_days', '730');
""",
            7: """
CREATE TABLE IF NOT EXISTS crew_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    email TEXT,
    phone TEXT,
    emergency_contact TEXT,
    emergency_phone TEXT,
    role TEXT NOT NULL,
    date_joined TEXT,
    date_left TEXT,
    status TEXT DEFAULT 'active',
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS certifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    crew_member_id INTEGER NOT NULL REFERENCES crew_members(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    issuing_body TEXT,
    cert_number TEXT,
    category TEXT,
    issue_date TEXT,
    expiry_date TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS training_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    crew_member_id INTEGER NOT NULL REFERENCES crew_members(id) ON DELETE CASCADE,
    course_name TEXT NOT NULL,
    provider TEXT,
    date_completed TEXT,
    expiry_date TEXT,
    cost REAL DEFAULT 0.0,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS watch_schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    crew_member_id INTEGER NOT NULL REFERENCES crew_members(id) ON DELETE CASCADE,
    vessel_id INTEGER REFERENCES vessels(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    role_on_watch TEXT,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_cert_crew ON certifications(crew_member_id);
CREATE INDEX IF NOT EXISTS idx_cert_expiry ON certifications(expiry_date);
CREATE INDEX IF NOT EXISTS idx_train_crew ON training_records(crew_member_id);
CREATE INDEX IF NOT EXISTS idx_watch_crew ON watch_schedules(crew_member_id);
CREATE INDEX IF NOT EXISTS idx_watch_date ON watch_schedules(date);
""",
            8: """
ALTER TABLE maintenance_tasks ADD COLUMN interval_days INTEGER;
ALTER TABLE maintenance_tasks ADD COLUMN interval_hours REAL;
ALTER TABLE maintenance_tasks ADD COLUMN is_recurring INTEGER DEFAULT 0;
ALTER TABLE maintenance_tasks ADD COLUMN work_order TEXT;
ALTER TABLE maintenance_tasks ADD COLUMN completed_notes TEXT;
ALTER TABLE maintenance_tasks ADD COLUMN cost REAL DEFAULT 0.0;
ALTER TABLE vessels ADD COLUMN engine_hours REAL DEFAULT 0.0;
ALTER TABLE vessels ADD COLUMN last_hours_update TEXT;
CREATE TABLE IF NOT EXISTS task_parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES maintenance_tasks(id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES inventory_items(id) ON DELETE RESTRICT,
    quantity_used INTEGER NOT NULL DEFAULT 1,
    cost_per_unit REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS task_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    system TEXT,
    description TEXT,
    priority TEXT DEFAULT 'medium',
    interval_days INTEGER,
    interval_hours REAL,
    default_vessel_type TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_taskparts_task ON task_parts(task_id);
UPDATE app_settings SET value='8' WHERE key='schema_version';
""",
            9: """
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('prune_old_data', 'false');
UPDATE app_settings SET value='9' WHERE key='schema_version';
""",
            10: """
ALTER TABLE vessels ADD COLUMN flag_state TEXT;
ALTER TABLE vessels ADD COLUMN port_of_registry TEXT;
ALTER TABLE vessels ADD COLUMN official_number TEXT;
ALTER TABLE vessels ADD COLUMN imo_number TEXT;
ALTER TABLE vessels ADD COLUMN registration_expiry TEXT;
CREATE INDEX IF NOT EXISTS idx_vessels_imo ON vessels(imo_number);
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('jurisdiction', 'tt');
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('country', 'TT');
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('locale', 'en_TT');
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('timezone', 'America/Port_of_Spain');
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('date_format', 'DD/MM/YYYY');
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('tax_regime', 'VAT');
INSERT OR IGNORE INTO app_settings(key, value) VALUES ('tax_rate', '12.5');
UPDATE app_settings SET value='10' WHERE key='schema_version';
""",
            11: """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT,
    role TEXT NOT NULL DEFAULT 'user',
    password_hash TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
UPDATE app_settings SET value='11' WHERE key='schema_version';
""",
            12: """
CREATE TABLE IF NOT EXISTS part_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO part_categories(name) VALUES ('General');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Engine');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Fuel System');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Electrical');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Plumbing');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Hull & Deck');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Safety');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Navigation');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Steering');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Cooling System');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Exhaust');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Filters');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Lubricants');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Belts & Hoses');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Fasteners');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Paint & Coatings');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Tools');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Electronics');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Anchoring & Mooring');
INSERT OR IGNORE INTO part_categories(name) VALUES ('Cleaning Supplies');
UPDATE app_settings SET value='12' WHERE key='schema_version';
""",
            13: """
INSERT OR IGNORE INTO task_templates(name,system,description,priority,interval_days,interval_hours,default_vessel_type) VALUES
('Engine Oil Change','Engine','Drain and replace engine oil; check for contamination and leaks.','high',NULL,100.0,''),
('Engine Oil Filter Replacement','Engine','Replace engine oil filter during oil service; verify seal and check for leaks after start.','high',NULL,100.0,''),
('Fuel Filter / Water Separator Service','Fuel System','Inspect/replace fuel filter elements and drain water separator bowl; check for water or debris.','high',90,NULL,''),
('Fuel System Inspection','Fuel System','Inspect fuel lines, clamps, tank vents, and connections for leaks, chafing, or corrosion.','high',180,NULL,''),
('Engine Coolant Check/Service','Cooling System','Check coolant level/condition; inspect hoses and clamps; service or replace coolant per engine manual.','medium',180,NULL,''),
('Raw Water Impeller Inspection','Cooling System','Inspect raw-water pump impeller for cracks, set, or missing vanes; replace if worn.','high',365,NULL,''),
('Belt and Hose Inspection','Engine','Inspect belts for cracks/tension/wear and hoses for softness, bulging, leaks, or chafing.','medium',90,NULL,''),
('Gearbox/Transmission Oil Change','Propulsion','Check/replace gearbox or transmission oil; inspect for metal particles and leaks.','medium',NULL,200.0,''),
('Propeller and Shaft Inspection','Propulsion','Inspect propeller, shaft, cotter pin, cutlass bearing play, and zincs/anodes; remove fouling.','medium',180,NULL,''),
('Anode (Zinc) Inspection/Replacement','Hull & Deck','Inspect sacrificial anodes and replace when 50% depleted; check bonding connections.','medium',90,NULL,''),
('Battery Inspection and Test','Electrical','Inspect battery terminals/cables for corrosion, secure mounts, electrolyte (if applicable), and load-test.','medium',60,NULL,''),
('Electrical Connections Check','Electrical','Inspect electrical panel, breakers, wiring, and connections for corrosion, heat damage, or looseness.','medium',180,NULL,''),
('Bilge Pump Test','Plumbing','Test bilge pump(s), float switches, alarms, and discharge hoses for proper operation.','high',30,NULL,''),
('Fire Extinguisher Inspection','Safety','Inspect fire extinguishers for charge, seal, damage, expiry/service date; confirm mounting/access.','critical',30,NULL,''),
('Life Jackets / PFD Inspection','Safety','Inspect life jackets/PFDs for condition, buoyancy, straps, lights/whistles, and correct quantity.','high',90,NULL,''),
('Flares and Visual Distress Signals Check','Safety','Check expiry dates and condition of flares/visual distress signals; replace expired items.','critical',180,NULL,''),
('EPIRB/PLB Test and Registration Check','Safety','Test EPIRB/PLB per manufacturer instructions; confirm registration details and battery/service dates.','high',90,NULL,''),
('First Aid Kit Inspection','Safety','Inspect first aid kit contents; replace expired or used items and restock essentials.','medium',90,NULL,''),
('Navigation Lights Test','Navigation','Test all navigation lights and switches; replace failed bulbs/fixtures and clean lenses.','high',30,NULL,''),
('VHF Radio Check','Navigation','Test VHF radio transmit/receive, antenna connection, and DSC/MMSI settings where applicable.','medium',60,NULL,''),
('Hull and Deck Inspection','Hull & Deck','Inspect hull, deck fittings, rails, hatches, and seacocks for damage, leaks, or corrosion.','medium',180,NULL,''),
('Through-Hull/Seacock Operation Check','Hull & Deck','Exercise and inspect through-hulls/seacocks for free movement, leaks, and hose clamp condition.','high',180,NULL,''),
('Anchor and Mooring Gear Inspection','Anchoring & Mooring','Inspect anchor, chain/rode, shackles, windlass, cleats, and mooring lines for wear or damage.','medium',90,NULL,''),
('Engine Room/Compartment Cleaning','General','Clean engine compartment/bilge area; check for new leaks, loose fasteners, or chafing.','low',30,NULL,''),
('General Safety Equipment Audit','Safety','Verify presence and condition of safety gear (horn, throwable device, tools, flashlight, fire blanket) per local requirements.','high',180,NULL,'');
UPDATE app_settings SET value='13' WHERE key='schema_version';
""",
            14: _schema_v14_sql(),
        }

    def _init_new(self):
        self.connection_pool.close_all()
        self._remove_sidecars()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)
        self.connection_pool = DatabaseConnectionPool(self.db_path, max_connections=3)
        with self.connection_pool.get_connection() as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            try:
                for v, sql in sorted(self._migrations().items()):
                    self._exec_migration(conn, sql)
                    conn.commit()
                    conn.execute(f"PRAGMA user_version={v}")
                    conn.commit()
            finally:
                conn.execute("PRAGMA foreign_keys=ON")
        with self._vlock:
            self._vcache.clear()
        _secure_path_permissions(self.db_path, 0o600)
        for suffix in ("-wal", "-shm"):
            sp = self.db_path + suffix
            if os.path.exists(sp):
                _secure_path_permissions(sp, 0o600)
        logger.info("Initialized new database at %s", self.db_path)

    def _backup_candidates(self):
        root = Path(BACKUP_DIR)
        normal = [p for p in root.glob("*.db") if p.is_file()]
        emergency_dir = root / "emergency"
        emergency = [p for p in emergency_dir.glob("*.db") if p.is_file()] if emergency_dir.exists() else []
        key = lambda p: p.stat().st_mtime
        return sorted(normal + emergency, key=key, reverse=True)

    def _restore_backup(self):
        try:
            for candidate in self._backup_candidates():
                if candidate.name.startswith("unverified_"):
                    continue
                if self._restore_specific(str(candidate)):
                    logger.warning("Restored database from backup %s", candidate)
                    return True
        except Exception as e:
            logger.exception("Backup restore failed: %s", e)
        return False

    def _materialize_backup_for_restore(self, p: str):
        "Return (sqlite_path, is_temp). Decrypts app-encrypted backups to a secure temp file."
        with open(p, 'rb') as f:
            head = f.read(len(APP_FILE_MAGIC))
        if head == APP_FILE_MAGIC:
            data = decrypt_bytes(secure_read_bytes(p, decrypt=False))
            tmp = secure_temp_path(prefix='vk_restore_', suffix='.db')
            with open(tmp, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            _secure_path_permissions(tmp, 0o600)
            return tmp, True
        return p, False

    def _restore_specific(self, p: str) -> bool:
        src = p
        tmp = None
        try:
            src, is_temp = self._materialize_backup_for_restore(p)
            if is_temp:
                tmp = src
            with sqlite3.connect(src) as t:
                if t.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    logger.warning("Refusing to restore unhealthy backup %s", p)
                    return False
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            logger.warning("Backup %s is unreadable: %s", p, e)
            if tmp and os.path.exists(tmp):
                with contextlib.suppress(Exception):
                    os.remove(tmp)
            return False
        try:
            self.connection_pool.close_all()
            self._remove_sidecars()
            shutil.copy2(src, self.db_path)
            _secure_path_permissions(self.db_path, 0o600)
            for suffix in ("-wal", "-shm"):
                sp = self.db_path + suffix
                if os.path.exists(sp):
                    _secure_path_permissions(sp, 0o600)
            self.connection_pool = DatabaseConnectionPool(self.db_path, max_connections=3)
            with self._vlock:
                self._vcache.clear()
            return True
        except Exception as e:
            logger.exception("Restore from %s failed: %s", p, e)
            return False
        finally:
            if tmp and os.path.exists(tmp):
                with contextlib.suppress(Exception):
                    os.remove(tmp)

    def restore_from_backup(self, path: str) -> bool:
        """Restore the database from a user-selected backup file.

        The source is integrity-checked before replacement. This is a
        high-risk operation: callers should create an emergency backup first and
        audit the action.
        """
        if not path:
            raise ValidationError("No backup file selected")
        src = Path(path).expanduser()
        if not src.exists() or not src.is_file():
            raise ValidationError(f"Backup file not found: {src}")
        # Allow restores from outside BACKUP_DIR (user-selected files), but
        # require a normal SQLite backup extension to reduce accidental picks.
        if src.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
            raise ValidationError("Backup file must be a .db, .sqlite, or .sqlite3 file")
        src_str = str(src.resolve())
        with contextlib.suppress(Exception):
            self.audit("restore_requested", "database", None,
                       new_values={"source": src_str})
        ok = self._restore_specific(src_str)
        if ok:
            # Bring restored DB up to current schema before use.
            self._migrate()
            with contextlib.suppress(Exception):
                self.audit("restore_completed", "database", None,
                           new_values={"source": src_str})
        return ok

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Cursor]:
        st = time.time()
        with self._qlock, self.connection_pool.get_connection() as conn:
            c = conn.cursor()
            try:
                yield c
                if c.rowcount >= 0:
                    self._bump_version(conn)
                self._metrics.record_success(time.time() - st)
            except sqlite3.Error as e:
                self._metrics.record_error(time.time() - st)
                raise DatabaseError(f"DB error: {e}") from e
            except Exception:
                self._metrics.record_error(time.time() - st)
                raise

    def q(self, query: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self.cursor() as c:
            c.execute(query, params)
            return [dict(r) for r in c.fetchall()]

    def _bump_version(self, conn):
        """Increment the write version on the active connection (no nested pool checkout)."""
        with contextlib.suppress(DatabaseError, sqlite3.Error):
            conn.execute(
                "UPDATE db_version SET version=version+1, "
                "updated_at=CURRENT_TIMESTAMP WHERE id=1"
            )

    def u(self, query: str, params: tuple = ()) -> int:
        with self.cursor() as c:
            c.execute(query, params)
            return c.rowcount

    def ins(self, query: str, params: tuple = ()) -> int:
        with self.cursor() as c:
            c.execute(query, params)
            return c.lastrowid or 0

    def current_db_version(self) -> int:
        rows = self.q("SELECT version FROM db_version WHERE id=1")
        return int(rows[0]["version"] or 0) if rows else 0

    def get_summary(self, key: str, producer: Any) -> Any:
        """Return a cached aggregate, recomputing only after a DB write or TTL."""
        version = self.current_db_version()
        ttl = 300
        with contextlib.suppress(ValueError, TypeError):
            ttl = max(0, int(self.get_setting("cache_ttl_seconds", "300")))
        rows = self.q(
            "SELECT payload, source_version, computed_at FROM summary_cache WHERE cache_key=?",
            (key,),
        )
        if rows:
            row = rows[0]
            if int(row["source_version"] or 0) == version:
                try:
                    age = (
                        datetime.datetime.now()
                        - datetime.datetime.fromisoformat(str(row["computed_at"]))
                    ).total_seconds()
                except (TypeError, ValueError):
                    age = ttl + 1
                if ttl <= 0 or age <= ttl:
                    with contextlib.suppress(json.JSONDecodeError, TypeError):
                        return json.loads(row["payload"])
        value = producer()
        payload = json.dumps(value, default=str)
        with contextlib.suppress(DatabaseError, sqlite3.Error):
            with self._qlock, self.connection_pool.get_connection() as conn:
                conn.execute(
                    "INSERT INTO summary_cache(cache_key,payload,source_version,computed_at) "
                    "VALUES(?,?,?,CURRENT_TIMESTAMP) "
                    "ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload, "
                    "source_version=excluded.source_version, computed_at=CURRENT_TIMESTAMP",
                    (key, payload, version),
                )
        return value

    def search_records(self, term: str, limit: int = 50) -> list[dict[str, Any]]:
        """Search across indexed entities using FTS5 when available."""
        tokens = [tok for tok in re.split(r"[^0-9A-Za-z]+", term or "") if tok]
        if not tokens:
            return []
        bounded = max(1, min(int(limit), 200))
        if _sqlite_has_fts5():
            match = " ".join(f'"{tok}"*' for tok in tokens)
            return self.q(
                "SELECT entity_type, entity_id, title, body FROM search_index "
                "WHERE search_index MATCH ? ORDER BY bm25(search_index) LIMIT ?",
                (match, bounded),
            )
        clauses = []
        params: list[Any] = []
        for tok in tokens:
            pattern = f"%{tok}%"
            clauses.append("(title LIKE ? OR body LIKE ?)")
            params.extend([pattern, pattern])
        params.append(bounded)
        template = (
            "SELECT entity_type, entity_id, title, body FROM search_index "
            "WHERE __CLAUSES__ LIMIT ?"
        )
        sql = template.replace("__CLAUSES__", " AND ".join(clauses))
        return self.q(sql, tuple(params))

    def _append_audit_chain(self, audit_id: int) -> None:
        device_id = self.get_setting("device_id", "") or APP_BUILD
        with self._chain_lock, self._qlock:
            with self.connection_pool.get_connection() as conn:
                prev = conn.execute(
                    "SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                prev_hash = str(prev[0]) if prev else "0" * 64
                seq_row = conn.execute(
                    "SELECT COALESCE(MAX(seq),0)+1 FROM audit_chain"
                ).fetchone()
                seq = int(seq_row[0] or 1)
                row = conn.execute(
                    "SELECT timestamp,user,action,entity_type,entity_id,"
                    "old_values,new_values,session_id FROM audit_log WHERE id=?",
                    (audit_id,),
                ).fetchone()
                canonical = json.dumps(
                    {"seq": seq, "prev_hash": prev_hash, **dict(row)},
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
                entry_hash = hashlib.sha256(canonical).hexdigest()
                conn.execute(
                    "INSERT INTO audit_chain(audit_id,seq,prev_hash,entry_hash,device_id) "
                    "VALUES(?,?,?,?,?)",
                    (audit_id, seq, prev_hash, entry_hash, device_id),
                )

    def verify_audit_chain(self) -> bool:
        """Recompute the audit hash chain; False means tampering or data loss."""
        rows = self.q(
            "SELECT audit_id,seq,prev_hash,entry_hash FROM audit_chain ORDER BY seq"
        )
        prev_hash = "0" * 64
        for row in rows:
            if str(row["prev_hash"]) != prev_hash:
                return False
            audit = self.q(
                "SELECT timestamp,user,action,entity_type,entity_id,"
                "old_values,new_values,session_id FROM audit_log WHERE id=?",
                (row["audit_id"],),
            )
            if not audit:
                return False
            canonical = json.dumps(
                {
                    "seq": row["seq"],
                    "prev_hash": prev_hash,
                    **audit[0],
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
            if hashlib.sha256(canonical).hexdigest() != row["entry_hash"]:
                return False
            prev_hash = str(row["entry_hash"])
        return True

    # ---- Vessels ----
    def get_vessels(self) -> list[dict[str, Any]]:
        with self._vlock:
            r = self.q("SELECT * FROM vessels ORDER BY name")
            self._vcache = {row['id']: row['name'] for row in r}
        return r

    def get_vessel(self, vid):
        r = self.q("SELECT * FROM vessels WHERE id=?", (vid,))
        return r[0] if r else None

    def add_vessel(self, v):
        DataValidator.validate_vessel(v)
        if self.q("SELECT id FROM vessels WHERE lower(name)=lower(?)", (v.name.strip(),)):
            raise ValidationError("A vessel with this name already exists")
        hours = DataValidator.to_float(v.engine_hours, "Engine hours")
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rid = self.ins("""INSERT INTO vessels(name,vessel_type,engine_make,engine_model,current_location,
            engine_hours,last_hours_update,flag_state,port_of_registry,official_number,imo_number,
            registration_expiry) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (v.name.strip(), v.vessel_type.strip(), v.engine_make.strip(), v.engine_model.strip(),
                        v.current_location.strip(), hours, now, (v.flag_state or "").strip(),
                        (v.port_of_registry or "").strip(), (v.official_number or "").strip(),
                        (v.imo_number or "").strip(), (v.registration_expiry or "").strip()))
        with self._vlock:
            self._vcache[rid] = v.name.strip()
        self.audit("create", "vessel", rid, new_values=v.__dict__)
        return rid

    def update_vessel(self, v):
        DataValidator.validate_vessel(v)
        if self.q("SELECT id FROM vessels WHERE lower(name)=lower(?) AND id!=?", (v.name.strip(), v.id)):
            raise ValidationError("A vessel with this name already exists")
        old = self.get_vessel(v.id)
        hours = DataValidator.to_float(v.engine_hours, "Engine hours")
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        stamp = now
        if old and abs((old.get('engine_hours') or 0.0) - hours) < 1e-9:
            stamp = old.get('last_hours_update') or now
        rc = self.u("""UPDATE vessels SET name=?,vessel_type=?,engine_make=?,engine_model=?,
            current_location=?,engine_hours=?,last_hours_update=?,flag_state=?,port_of_registry=?,
            official_number=?,imo_number=?,registration_expiry=? WHERE id=?""",
                    (v.name.strip(), v.vessel_type.strip(), v.engine_make.strip(), v.engine_model.strip(),
                     v.current_location.strip(), hours, stamp, (v.flag_state or "").strip(),
                     (v.port_of_registry or "").strip(), (v.official_number or "").strip(),
                     (v.imo_number or "").strip(), (v.registration_expiry or "").strip(), v.id))
        with self._vlock:
            self._vcache[v.id] = v.name.strip()
        if rc:
            self.audit("update", "vessel", v.id, old_values=old, new_values=v.__dict__)
        return rc

    def delete_vessel(self, vid):
        old = self.get_vessel(vid)
        rc = self.u("DELETE FROM vessels WHERE id=?", (vid,))
        with self._vlock:
            self._vcache.pop(vid, None)
        if rc:
            self.audit("delete", "vessel", vid, old_values=old)
        return rc

    def vessel_count(self):
        r = self.q("SELECT COUNT(*) c FROM vessels")
        return r[0]['c'] if r else 0

    # ---- Maintenance ----
    def get_tasks_with_vessels(self):
        with self._vlock:
            if not self._vcache:
                self.get_vessels()
        tasks = self.q("SELECT * FROM maintenance_tasks ORDER BY next_due")
        with self._vlock:
            for t in tasks:
                t['vessel_name'] = self._vcache.get(t['vessel_id'], 'Unknown')
        return tasks

    def get_task(self, tid):
        rows = self.q("""SELECT mt.*, v.name vessel_name
                           FROM maintenance_tasks mt
                           LEFT JOIN vessels v ON mt.vessel_id=v.id
                           WHERE mt.id=?""", (tid,))
        return rows[0] if rows else None

    def add_task(self, t):
        DataValidator.validate_task(t)
        wo = (t.work_order or "").strip() or self.next_work_order()
        rid = self.ins("""INSERT INTO maintenance_tasks(vessel_id,system,task_name,description,next_due,status,priority,
            interval_days,interval_hours,is_recurring,work_order,cost) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (t.vessel_id, t.system.strip(), t.task_name.strip(), t.description.strip(), t.next_due.strip(),
                        t.status, t.priority, t.interval_days, t.interval_hours, int(t.is_recurring), wo, t.cost))
        self.audit("create", "task", rid, new_values=t.__dict__)
        return rid

    def update_task(self, t):
        if t.status == 'overdue' and t.next_due and t.next_due >= datetime.date.today().isoformat():
            t.status = 'pending'
        DataValidator.validate_task(t)
        old = self.get_task(t.id)
        rc = self.u("""UPDATE maintenance_tasks SET vessel_id=?,system=?,task_name=?,description=?,next_due=?,status=?,priority=?,
            interval_days=?,interval_hours=?,is_recurring=?,work_order=?,cost=? WHERE id=?""",
                    (t.vessel_id, t.system.strip(), t.task_name.strip(), t.description.strip(), t.next_due.strip(),
                     t.status, t.priority, t.interval_days, t.interval_hours, int(t.is_recurring), t.work_order, t.cost, t.id))
        if rc:
            self.audit("update", "task", t.id, old_values=old, new_values=t.__dict__)
        return rc

    def delete_task(self, tid):
        old = self.get_task(tid)
        rc = self.u("DELETE FROM maintenance_tasks WHERE id=?", (tid,))
        if rc:
            self.audit("delete", "task", tid, old_values=old)
        return rc

    def task_counts(self, due_soon_days=7):
        self.check_overdue_tasks()
        r = self.q("SELECT status,COUNT(*) c FROM maintenance_tasks GROUP BY status")
        counts = {row['status']: row['c'] for row in r}
        due = self.q("SELECT COUNT(*) c FROM maintenance_tasks WHERE status='pending' AND next_due IS NOT NULL AND next_due<=date('now', ?)",
                     (f'+{int(due_soon_days)} days',))
        return {'total': sum(counts.values()), 'pending': counts.get('pending', 0),
                'in_progress': counts.get('in_progress', 0), 'completed': counts.get('completed', 0),
                'overdue': counts.get('overdue', 0), 'due_soon': due[0]['c'] if due else 0}

    # ---- Inventory ----
    def get_items(self):
        return self.q("SELECT * FROM inventory_items ORDER BY name")

    def get_item(self, iid):
        r = self.q("SELECT * FROM inventory_items WHERE id=?", (iid,))
        return r[0] if r else None

    def get_part_categories(self):
        rows = self.q("SELECT name FROM part_categories ORDER BY name COLLATE NOCASE")
        return [r['name'] for r in rows]

    def ensure_part_category(self, name: str):
        name = (name or "").strip()
        if not name:
            return None
        self.u("INSERT OR IGNORE INTO part_categories(name) VALUES(?)", (name,))
        return name

    def add_item(self, name, pn, cat, stock, minstock, cost, supplier_id=None):
        name, pn, cat, stock, minstock, cost = DataValidator.validate_item_fields(
            name, pn, cat, stock, minstock, cost)
        self.ensure_part_category(cat)
        with self.cursor() as c:
            c.execute("INSERT INTO inventory_items(name,part_number,category,current_stock,minimum_stock,unit_cost,supplier_id) VALUES(?,?,?,?,?,?,?)",
                      (name, (pn or "").strip(), cat, stock, minstock, cost, supplier_id or None))
            rid = c.lastrowid
            if stock:
                c.execute("INSERT INTO stock_transactions(item_id,quantity,transaction_type,notes) VALUES(?,?,'add','Initial stock')",
                          (rid, stock))
        self.audit("create", "inventory_item", rid,
                   new_values={"name": name, "part_number": pn, "category": cat, "stock": stock,
                               "minstock": minstock, "cost": cost, "supplier_id": supplier_id})
        return rid

    def update_item(self, iid, name, pn, cat, stock, minstock, cost, supplier_id=None):
        old = self.get_item(iid)
        name, pn, cat, stock, minstock, cost = DataValidator.validate_item_fields(
            name, pn, cat, stock, minstock, cost)
        self.ensure_part_category(cat)
        with self.cursor() as c:
            c.execute("UPDATE inventory_items SET name=?,part_number=?,category=?,current_stock=?,minimum_stock=?,unit_cost=?,supplier_id=? WHERE id=?",
                      (name, pn, cat, stock, minstock, cost, supplier_id or None, iid))
            rc = c.rowcount
            if rc and old is not None and (old.get('current_stock') or 0) != stock:
                delta = stock - (old.get('current_stock') or 0)
                c.execute("INSERT INTO stock_transactions(item_id,quantity,transaction_type,notes) VALUES(?,?,?,?)",
                          (iid, abs(delta), "add" if delta > 0 else "remove", "Manual stock edit"))
        if rc:
            self.audit("update", "inventory_item", iid, old_values=old,
                       new_values={"name": name, "part_number": pn, "category": cat, "stock": stock,
                                   "minstock": minstock, "cost": cost, "supplier_id": supplier_id})
        return rc

    def delete_item(self, iid):
        old = self.get_item(iid)
        rc = self.u("DELETE FROM inventory_items WHERE id=?", (iid,))
        if rc:
            self.audit("delete", "inventory_item", iid, old_values=old)
        return rc

    def adjust_stock(self, iid, delta, notes=""):
        with self.cursor() as c:
            row = c.execute("SELECT * FROM inventory_items WHERE id=?", (iid,)).fetchone()
            if not row:
                raise ValidationError("Item not found")
            item = dict(row)
            new_stock = (item.get('current_stock') or 0) + delta
            if new_stock < 0:
                raise ValidationError(f"Insufficient stock (have {item.get('current_stock') or 0}, need {-delta})")
            c.execute("UPDATE inventory_items SET current_stock=? WHERE id=?", (new_stock, iid))
            tx_type = "add" if delta > 0 else "remove"
            c.execute("INSERT INTO stock_transactions(item_id,quantity,transaction_type,notes) VALUES(?,?,?,?)",
                      (iid, abs(delta), tx_type, (notes or "").strip()))
        self.audit("stock_adjust", "inventory_item", iid,
                   new_values={"current_stock": new_stock, "delta": delta, "notes": notes})
        return new_stock

    def inventory_summary(self):
        items = self.get_items()
        low = [i for i in items if i['current_stock'] <= i['minimum_stock']]
        return {'total': len(items), 'low_count': len(low), 'low_items': low,
                'total_value': sum(i['current_stock'] * (i['unit_cost'] or 0) for i in items)}

    # ---- Trip Logs ----
    def get_trips(self):
        trips = self.q("SELECT * FROM trip_logs ORDER BY departure DESC")
        with self._vlock:
            if not self._vcache:
                self.get_vessels()
            for t in trips:
                t['vessel_name'] = self._vcache.get(t['vessel_id'], 'Unknown')
        return trips

    def add_trip(self, t):
        DataValidator.validate_trip(t)
        rid = self.ins("INSERT INTO trip_logs(vessel_id,departure,arrival,destination,distance,fuel_used) VALUES(?,?,?,?,?,?)",
                       (t.vessel_id, t.departure.strip(), t.arrival.strip(), t.destination.strip(), t.distance, t.fuel_used))
        self.audit("create", "trip", rid, new_values=t.__dict__)
        return rid

    def update_trip(self, t):
        DataValidator.validate_trip(t)
        old_rows = self.q("SELECT * FROM trip_logs WHERE id=?", (t.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE trip_logs SET vessel_id=?,departure=?,arrival=?,destination=?,distance=?,fuel_used=? WHERE id=?",
                    (t.vessel_id, t.departure.strip(), t.arrival.strip(), t.destination.strip(), t.distance, t.fuel_used, t.id))
        if rc:
            self.audit("update", "trip", t.id, old_values=old, new_values=t.__dict__)
        return rc

    def delete_trip(self, tid):
        old_rows = self.q("SELECT * FROM trip_logs WHERE id=?", (tid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM trip_logs WHERE id=?", (tid,))
        if rc:
            self.audit("delete", "trip", tid, old_values=old)
        return rc

    # ---- Suppliers ----
    def get_suppliers(self):
        return self.q("SELECT * FROM suppliers ORDER BY name")

    def add_supplier(self, s):
        DataValidator.validate_supplier(s)
        rid = self.ins("INSERT INTO suppliers(name,contact,phone,email,preferred) VALUES(?,?,?,?,?)",
                       (s.name.strip(), s.contact.strip(), s.phone.strip(), s.email.strip(), 1 if s.preferred else 0))
        self.audit("create", "supplier", rid, new_values=s.__dict__)
        return rid

    def update_supplier(self, s):
        DataValidator.validate_supplier(s)
        old_rows = self.q("SELECT * FROM suppliers WHERE id=?", (s.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE suppliers SET name=?,contact=?,phone=?,email=?,preferred=? WHERE id=?",
                    (s.name.strip(), s.contact.strip(), s.phone.strip(), s.email.strip(), 1 if s.preferred else 0, s.id))
        if rc:
            self.audit("update", "supplier", s.id, old_values=old, new_values=s.__dict__)
        return rc

    def delete_supplier(self, sid):
        old_rows = self.q("SELECT * FROM suppliers WHERE id=?", (sid,))
        old = old_rows[0] if old_rows else None
        with self.cursor() as c:
            c.execute("UPDATE inventory_items SET supplier_id=NULL WHERE supplier_id=?", (sid,))
            c.execute("DELETE FROM suppliers WHERE id=?", (sid,))
            rc = c.rowcount
        if rc:
            self.audit("delete", "supplier", sid, old_values=old)
        return rc

    # ---- Stock Transactions ----
    def get_transactions(self, iid=None):
        if iid:
            return self.q("SELECT st.*,ii.name item_name FROM stock_transactions st JOIN inventory_items ii ON st.item_id=ii.id WHERE st.item_id=? ORDER BY st.created_at DESC", (iid,))
        return self.q("SELECT st.*,ii.name item_name FROM stock_transactions st JOIN inventory_items ii ON st.item_id=ii.id ORDER BY st.created_at DESC")

    def delete_stock_transaction(self, tid):
        with self.cursor() as c:
            row = c.execute("SELECT * FROM stock_transactions WHERE id=?", (tid,)).fetchone()
            if not row:
                return 0
            tx = dict(row)
            item = c.execute("SELECT current_stock FROM inventory_items WHERE id=?", (tx['item_id'],)).fetchone()
            if item is not None:
                qty = tx.get('quantity') or 0
                delta = -qty if tx.get('transaction_type') == 'add' else qty
                new_stock = max(0, (item['current_stock'] or 0) + delta)
                c.execute("UPDATE inventory_items SET current_stock=? WHERE id=?", (new_stock, tx['item_id']))
        self.audit("delete", "stock_transaction", tid, old_values=tx)
        return 1

    # ---- Backup ----
    def create_backup(self, path: str) -> bool:
        vpath = None
        tmp_plain = None
        try:
            vpath = self._validate_backup_path(path)
            parent = os.path.dirname(vpath)
            if parent:
                _secure_dir_permissions(parent, 0o700)
            # VACUUM INTO requires a plain SQLite file; create in secure temp then encrypt at rest.
            tmp_plain = secure_temp_path(prefix='vk_backup_', suffix='.db')
            with self.connection_pool.get_connection() as conn:
                conn.execute("VACUUM INTO ?", (tmp_plain,))
            with sqlite3.connect(tmp_plain) as v:
                if v.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise DatabaseError("Backup integrity check failed")
            raw = secure_read_bytes(tmp_plain, decrypt=False)
            secure_write_bytes(vpath, raw, encrypt=True, mode=0o600)
            return True
        except (sqlite3.Error, OSError, ValidationError, DatabaseError) as e:
            logger.warning("Backup to %s failed: %s", path, e)
            if vpath and os.path.exists(vpath):
                try:
                    os.remove(vpath)
                except OSError:
                    pass
            return False
        finally:
            if tmp_plain and os.path.exists(tmp_plain):
                with contextlib.suppress(Exception):
                    os.remove(tmp_plain)

    # ---- Audit Log ----
    def audit(self, action: str, entity_type: str | None = None, entity_id: int | None = None,
              old_values: dict | None = None, new_values: dict | None = None, session_id: str | None = None,
              user: str | None = None):
        try:
            safe_old = redact_sensitive(old_values) if isinstance(old_values, dict) else old_values
            safe_new = redact_sensitive(new_values) if isinstance(new_values, dict) else new_values
            rid = self.ins("""INSERT INTO audit_log(user,action,entity_type,entity_id,old_values,new_values,session_id)
                        VALUES(?,?,?,?,?,?,?)""",
                           (user or current_user_name.get() or "system",
                            action, entity_type, entity_id,
                            json.dumps(safe_old, default=str) if safe_old else None,
                            json.dumps(safe_new, default=str) if safe_new else None,
                            session_id or request_id.get()))
            if rid:
                self._append_audit_chain(rid)
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            logger.warning("Audit write failed: %s", e)

    def get_audit_log(self, limit: int = 200):
        return self.q("SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT ?", (limit,))

    # ---- Users / Accounts ----
    def list_users(self):
        return self.q("SELECT id,username,display_name,role,active,created_at,last_login_at FROM users ORDER BY role DESC, username")

    def get_user(self, user_id: int):
        rows = self.q("SELECT id,username,display_name,role,active,created_at,last_login_at FROM users WHERE id=?", (user_id,))
        return rows[0] if rows else None

    def get_user_by_username(self, username: str):
        rows = self.q("SELECT * FROM users WHERE lower(username)=lower(?)", ((username or "").strip(),))
        return rows[0] if rows else None

    def authenticate_user(self, username: str, password: str):
        user = self.get_user_by_username(username)
        if not user or not user.get('active'):
            return None
        stored = user.get('password_hash') or ""
        if stored == "":
            # First-login / unset password: allow only empty password and force reset.
            if password == "":  # nosec B105
                return user
            return None
        if verify_pin(password, stored):
            with contextlib.suppress(Exception):
                self.u("UPDATE users SET last_login_at=datetime('now') WHERE id=?", (user['id'],))
            return user
        return None

    def create_user(self, username: str, display_name: str, role: str, password: str, active: bool = True):
        username = DataValidator.required(username, "Username")
        DataValidator.maxlen(username, "Username", 60)
        if not username.replace("_", "").replace("-", "").replace(".", "").isalnum():
            raise ValidationError("Username may contain letters, numbers, dot, underscore, or hyphen")
        role = (role or "user").strip().lower()
        if role not in ("admin", "user"):
            raise ValidationError("Role must be admin or user")
        if not password or len(password) < 4:
            raise ValidationError("Password must be at least 4 characters")
        existing = self.get_user_by_username(username)
        if existing:
            raise ValidationError("Username already exists")
        uid = self.ins("""INSERT INTO users(username,display_name,role,password_hash,active)
                          VALUES(?,?,?,?,?)""",
                       (username, (display_name or "").strip(), role, hash_pin(password), 1 if active else 0))
        self.audit("create", "user", uid, new_values={"username": username, "role": role, "active": bool(active)})
        return uid

    def update_user(self, user_id: int, display_name: str, role: str, active: bool, new_password: str | None = None):
        user = self.get_user(user_id)
        if not user:
            raise ValidationError("User not found")
        role = (role or "user").strip().lower()
        if role not in ("admin", "user"):
            raise ValidationError("Role must be admin or user")
        if user['role'] == 'admin' and role != 'admin':
            admins = self.q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id<>?", (user_id,))
            if not admins or admins[0]['c'] == 0:
                raise ValidationError("Cannot remove or demote the last active admin account")
        if user['role'] == 'admin' and not active:
            admins = self.q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id<>?", (user_id,))
            if not admins or admins[0]['c'] == 0:
                raise ValidationError("Cannot disable the last active admin account")
        if new_password:
            if len(new_password) < 4:
                raise ValidationError("Password must be at least 4 characters")
            self.u("UPDATE users SET display_name=?,role=?,active=?,password_hash=? WHERE id=?",
                   ((display_name or "").strip(), role, 1 if active else 0, hash_pin(new_password), user_id))
        else:
            self.u("UPDATE users SET display_name=?,role=?,active=? WHERE id=?",
                   ((display_name or "").strip(), role, 1 if active else 0, user_id))
        self.audit("update", "user", user_id,
                   new_values={"username": user['username'], "role": role, "active": bool(active),
                               "password_changed": bool(new_password)})
        return True

    def delete_user(self, user_id: int):
        user = self.get_user(user_id)
        if not user:
            return 0
        if user['role'] == 'admin':
            admins = self.q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id<>?", (user_id,))
            if not admins or admins[0]['c'] == 0:
                raise ValidationError("Cannot delete the last active admin account")
        rc = self.u("DELETE FROM users WHERE id=?", (user_id,))
        if rc:
            self.audit("delete", "user", user_id, old_values={"username": user['username'], "role": user['role']})
        return rc

    def set_user_password(self, user_id: int, new_password: str):
        if not new_password or len(new_password) < 4:
            raise ValidationError("Password must be at least 4 characters")
        rc = self.u("UPDATE users SET password_hash=? WHERE id=?", (hash_pin(new_password), user_id))
        if rc:
            self.audit("password_change", "user", user_id)
        return rc

    # ---- Expenses ----
    def get_expenses(self, vessel_id: int | None = None, category: str | None = None, year: int | None = None):
        sql = "SELECT e.*,v.name vessel_name FROM expenses e LEFT JOIN vessels v ON e.vessel_id=v.id WHERE 1=1"
        params: list[Any] = []
        if vessel_id:
            sql += " AND e.vessel_id=?"
            params.append(vessel_id)
        if category:
            sql += " AND e.category=?"
            params.append(category)
        if year:
            sql += " AND strftime('%Y',e.expense_date)=?"
            params.append(str(year))
        sql += " ORDER BY e.expense_date DESC"
        return self.q(sql, tuple(params))

    def _validate_expense(self, e: Expense):
        if not e.category:
            raise ValidationError("Expense category is required")
        e.amount = DataValidator.to_float(e.amount, "Amount")
        if e.amount <= 0:
            raise ValidationError("Amount must be positive")
        if not e.expense_date:
            raise ValidationError("Expense date is required")
        e.expense_date = DataValidator.date_optional(e.expense_date, "Expense date")
        e.gst_rate = DataValidator.to_float(e.gst_rate, "Tax rate")
        if e.gst_rate < 0 or e.gst_rate > 100:
            raise ValidationError("Tax rate must be between 0 and 100")
        e.currency = (e.currency or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
        e.gst_amount = round(e.amount * e.gst_rate / 100.0, 2) if e.gst_rate else 0.0
        if len(e.currency) != 3 or not e.currency.isalpha():
            raise ValidationError("Currency must be a three-letter ISO code (for example TTD)")
        if e.trip_id is not None and (not isinstance(e.trip_id, int) or e.trip_id <= 0):
            e.trip_id = None

    def add_expense(self, e: Expense) -> int:
        self._validate_expense(e)
        eid = self.ins("""INSERT INTO expenses(vessel_id,trip_id,category,amount,currency,expense_date,description,vendor,receipt_path,tax_deductible,tax_category,gst_rate,gst_amount)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (e.vessel_id if e.vessel_id > 0 else None,
                         e.trip_id, e.category, e.amount, e.currency,
                         e.expense_date, e.description, e.vendor,
                         e.receipt_path, 1 if e.tax_deductible else 0,
                         e.tax_category, e.gst_rate, e.gst_amount))
        self.audit("create", "expense", eid,
                   new_values={"amount": e.amount, "category": e.category, "gst_amount": e.gst_amount})
        return eid

    def update_expense(self, e: Expense) -> int:
        self._validate_expense(e)
        old = self.get_expense(e.id)
        rc = self.u("""UPDATE expenses SET vessel_id=?,trip_id=?,category=?,amount=?,currency=?,expense_date=?,description=?,vendor=?,receipt_path=?,tax_deductible=?,tax_category=?,gst_rate=?,gst_amount=? WHERE id=?""",
                    (e.vessel_id if e.vessel_id > 0 else None, e.trip_id, e.category, e.amount,
                     e.currency, e.expense_date, e.description, e.vendor, e.receipt_path,
                     1 if e.tax_deductible else 0, e.tax_category, e.gst_rate, e.gst_amount, e.id))
        if rc:
            self.audit("update", "expense", e.id, old_values=old,
                       new_values={"amount": e.amount, "category": e.category, "gst_amount": e.gst_amount})
        return rc

    def delete_expense(self, eid: int) -> int:
        old = self.get_expense(eid)
        rc = self.u("DELETE FROM expenses WHERE id=?", (eid,))
        if rc:
            self.audit("delete", "expense", eid, old_values=old)
        return rc

    def get_expense(self, eid: int | None):
        r = self.q("SELECT e.*,v.name vessel_name FROM expenses e LEFT JOIN vessels v ON e.vessel_id=v.id WHERE e.id=?", (eid,))
        return r[0] if r else None

    def expense_summary(self, vessel_id: int | None = None, year: int | None = None):
        sql = "SELECT category,SUM(amount) total,COUNT(*) count,SUM(tax_deductible) deductible_count FROM expenses WHERE 1=1"
        params: list[Any] = []
        if vessel_id:
            sql += " AND vessel_id=?"
            params.append(vessel_id)
        if year:
            sql += " AND strftime('%Y',expense_date)=?"
            params.append(str(year))
        sql += " GROUP BY category ORDER BY total DESC"
        rows = self.q(sql, tuple(params))
        total = sum(r['total'] for r in rows) if rows else 0.0
        cur_sql = "SELECT DISTINCT currency FROM expenses WHERE 1=1"
        cur_params: list[Any] = []
        if vessel_id:
            cur_sql += " AND vessel_id=?"
            cur_params.append(vessel_id)
        if year:
            cur_sql += " AND strftime('%Y',expense_date)=?"
            cur_params.append(str(year))
        currencies = [r['currency'] for r in self.q(cur_sql, tuple(cur_params))
                      if r.get('currency')]
        mixed = len(set(currencies)) > 1
        return {"by_category": rows, "total": total,
                "count": sum(r['count'] for r in rows) if rows else 0,
                "currencies": sorted(set(currencies)),
                "mixed_currency": mixed}

    # ---- Budgets ----
    def get_budgets(self, vessel_id: int | None = None, year: int | None = None):
        sql = """SELECT b.*,v.name vessel_name,
                 COALESCE((SELECT SUM(e.amount) FROM expenses e WHERE e.vessel_id=b.vessel_id
                           AND e.category=b.category AND strftime('%Y',e.expense_date)=CAST(b.fiscal_year AS TEXT)),0) spent_amount
                 FROM budgets b LEFT JOIN vessels v ON b.vessel_id=v.id WHERE 1=1"""
        params: list[Any] = []
        if vessel_id:
            sql += " AND b.vessel_id=?"
            params.append(vessel_id)
        if year:
            sql += " AND b.fiscal_year=?"
            params.append(year)
        sql += " ORDER BY b.fiscal_year DESC,b.category"
        return self.q(sql, tuple(params))

    def _validate_budget(self, b: Budget):
        if b.vessel_id <= 0:
            raise ValidationError("Select a vessel")
        if not b.category:
            raise ValidationError("Budget category is required")
        b.budget_amount = DataValidator.to_float(b.budget_amount, "Budget amount")
        if b.budget_amount < 0:
            raise ValidationError("Budget amount cannot be negative")
        if not b.fiscal_year:
            b.fiscal_year = datetime.datetime.now().year
        try:
            b.fiscal_year = int(b.fiscal_year)
        except (TypeError, ValueError):
            raise ValidationError("Fiscal year must be a whole number")
        if not (1900 <= b.fiscal_year <= 2200):
            raise ValidationError("Fiscal year must be between 1900 and 2200")

    def add_budget(self, b: Budget) -> int:
        self._validate_budget(b)
        bid = self.ins("INSERT INTO budgets(vessel_id,fiscal_year,category,budget_amount,notes) VALUES(?,?,?,?,?)",
                       (b.vessel_id, b.fiscal_year, b.category, b.budget_amount, b.notes))
        self.audit("create", "budget", bid, new_values={"amount": b.budget_amount, "category": b.category,
                                                        "fiscal_year": b.fiscal_year})
        return bid

    def update_budget(self, b: Budget) -> int:
        self._validate_budget(b)
        old_rows = self.q("SELECT * FROM budgets WHERE id=?", (b.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE budgets SET vessel_id=?,fiscal_year=?,category=?,budget_amount=?,notes=? WHERE id=?",
                    (b.vessel_id, b.fiscal_year, b.category, b.budget_amount, b.notes, b.id))
        if rc:
            self.audit("update", "budget", b.id, old_values=old,
                       new_values={"amount": b.budget_amount, "category": b.category})
        return rc

    def delete_budget(self, bid: int) -> int:
        old_rows = self.q("SELECT * FROM budgets WHERE id=?", (bid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM budgets WHERE id=?", (bid,))
        if rc:
            self.audit("delete", "budget", bid, old_values=old)
        return rc

    # ---- Fuel Logs ----
    def get_fuel_logs(self, vessel_id: int | None = None):
        sql = """SELECT fl.*,v.name vessel_name,tl.destination trip_destination
                 FROM fuel_logs fl LEFT JOIN vessels v ON fl.vessel_id=v.id
                 LEFT JOIN trip_logs tl ON fl.trip_id=tl.id WHERE 1=1"""
        params: list[Any] = []
        if vessel_id:
            sql += " AND fl.vessel_id=?"
            params.append(vessel_id)
        sql += " ORDER BY fl.created_at DESC"
        return self.q(sql, tuple(params))

    def add_fuel_log(self, fl: FuelLog) -> int:
        DataValidator.validate_fuel_log(fl)
        total = fl.total_cost or (fl.gallons * (fl.cost_per_gallon or 0.0))
        fid = self.ins("""INSERT INTO fuel_logs(trip_id,vessel_id,gallons,cost_per_gallon,total_cost,fuel_type,vendor,location,engine_hours)
                          VALUES(?,?,?,?,?,?,?,?,?)""",
                       (fl.trip_id, fl.vessel_id, fl.gallons, fl.cost_per_gallon, total,
                        fl.fuel_type, fl.vendor, fl.location, fl.engine_hours))
        self.audit("create", "fuel_log", fid, new_values={"gallons": fl.gallons, "total_cost": total})
        return fid

    def update_fuel_log(self, fl: FuelLog) -> int:
        DataValidator.validate_fuel_log(fl)
        total = fl.total_cost or (fl.gallons * (fl.cost_per_gallon or 0.0))
        old_rows = self.q("SELECT * FROM fuel_logs WHERE id=?", (fl.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("""UPDATE fuel_logs SET trip_id=?,vessel_id=?,gallons=?,cost_per_gallon=?,total_cost=?,fuel_type=?,vendor=?,location=?,engine_hours=? WHERE id=?""",
                    (fl.trip_id, fl.vessel_id, fl.gallons, fl.cost_per_gallon, total,
                     fl.fuel_type, fl.vendor, fl.location, fl.engine_hours, fl.id))
        if rc:
            self.audit("update", "fuel_log", fl.id, old_values=old,
                       new_values={"gallons": fl.gallons, "total_cost": total})
        return rc

    def delete_fuel_log(self, fid: int) -> int:
        old_rows = self.q("SELECT * FROM fuel_logs WHERE id=?", (fid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM fuel_logs WHERE id=?", (fid,))
        if rc:
            self.audit("delete", "fuel_log", fid, old_values=old)
        return rc

    def fuel_efficiency(self, vessel_id: int | None = None):
        sql = """SELECT fl.vessel_id,v.name vessel_name,
                 SUM(fl.gallons) total_gallons,SUM(fl.total_cost) total_fuel_cost
                 FROM fuel_logs fl LEFT JOIN vessels v ON fl.vessel_id=v.id"""
        params: list[Any] = []
        if vessel_id:
            sql += " WHERE fl.vessel_id=?"
            params.append(vessel_id)
        sql += " GROUP BY fl.vessel_id"
        rows = self.q(sql, tuple(params))
        # Distance is counted once per trip even when several fuel logs reference it.
        dsql = """SELECT t.vessel_id,SUM(tl.distance) total_distance
                  FROM (SELECT DISTINCT fl2.vessel_id,fl2.trip_id FROM fuel_logs fl2 WHERE fl2.trip_id IS NOT NULL) t
                  JOIN trip_logs tl ON tl.id=t.trip_id"""
        dparams = []
        if vessel_id:
            dsql += " WHERE t.vessel_id=?"
            dparams.append(vessel_id)
        dsql += " GROUP BY t.vessel_id"
        distances = {r['vessel_id']: (r['total_distance'] or 0) for r in self.q(dsql, tuple(dparams))}
        for r in rows:
            dist = distances.get(r['vessel_id'], 0)
            gallons = r.get('total_gallons') or 0
            r['total_distance'] = dist
            r['nmpg'] = (dist / gallons) if gallons else 0
        rows.sort(key=lambda r: r.get('nmpg', 0), reverse=True)
        return rows

    # ---- Financial Reports ----
    def financial_summary(self, year: int | None = None):
        y = year or datetime.datetime.now().year
        expenses = self.expense_summary(year=y)
        budgets = self.get_budgets(year=y)
        fuel = self.fuel_efficiency()
        total_budget = sum(b['budget_amount'] for b in budgets) if budgets else 0
        total_spent = sum(b['spent_amount'] for b in budgets) if budgets else 0
        return {
            "year": y,
            "total_expenses": expenses['total'],
            "expense_count": expenses['count'],
            "by_category": expenses['by_category'],
            "total_budget": total_budget,
            "total_budget_spent": total_spent,
            "budget_utilization_pct": (total_spent / total_budget * 100) if total_budget > 0 else 0,
            "fuel_summary": fuel,
            "total_fuel_cost": sum(f['total_fuel_cost'] or 0 for f in fuel),
        }

    # ---- App Settings ----
    def get_setting(self, key: str, default: str = "") -> str:
        r = self.q("SELECT value FROM app_settings WHERE key=?", (key,))
        return r[0]['value'] if r else default

    def set_setting(self, key: str, value: str):
        self.u("INSERT OR REPLACE INTO app_settings(key,value,updated_at) VALUES(?,?,datetime('now'))", (key, value))

    @staticmethod
    def _retention_days(value, default):
        try:
            d = int(str(value).strip())
            return d if d > 0 else default
        except (TypeError, ValueError):
            return default

    def prune_old_data(self):
        """Optionally prune old operational records.

        Audit records are never auto-deleted because they are part of the
        accountability trail. Financial/trip/fuel pruning is disabled by default
        and should only be enabled after confirming legal/tax retention duties.
        """
        enabled = str(self.get_setting("prune_old_data", "false")).strip().lower()
        if enabled not in ("1", "true", "yes", "on"):
            return
        data_days = self._retention_days(self.get_setting("data_retention_days", "730"), 730)
        pruned = {}
        prune_statements = (
            ("expenses", "DELETE FROM expenses WHERE created_at < datetime('now', ?)"),
            ("trip_logs", "DELETE FROM trip_logs WHERE created_at < datetime('now', ?)"),
            ("fuel_logs", "DELETE FROM fuel_logs WHERE created_at < datetime('now', ?)"),
        )
        for table, sql in prune_statements:
            try:
                removed = self.u(sql, (f"-{data_days} days",))
                if removed:
                    pruned[table] = removed
                    logger.warning("Pruned %d rows from %s older than %d days", removed, table, data_days)
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                logger.warning("Prune of %s failed: %s", table, e)
        if pruned:
            with contextlib.suppress(Exception):
                self.audit("prune_old_data", "database", None,
                           new_values={"retention_days": data_days, "rows_removed": pruned,
                                       "audit_log_pruned": False})

    # ---- Data Export / Erasure ----
    def export_all_user_data(self) -> dict[str, Any]:
        settings = self.q("SELECT * FROM app_settings")
        redacted = []
        for row in settings:
            item = dict(row)
            if str(item.get("key", "")) == "pin_hash" and item.get("value"):
                item["value"] = "[REDACTED]"
            redacted.append(item)
        return {
            "exported_at": datetime.datetime.now().isoformat(),
            "export_type": "vessel_keeper_full_data_export",
            "legal_notice": (
                "Informational export only. Not legal advice and not a statutory filing. "
                "Verify record-keeping, tax, maritime and privacy obligations with the "
                "relevant authority for Trinidad and Tobago or the applicable jurisdiction."
            ),
            "vessels": self.q("SELECT * FROM vessels"),
            "expenses": self.q("SELECT * FROM expenses"),
            "trips": self.q("SELECT * FROM trip_logs"),
            "inventory": self.q("SELECT * FROM inventory_items"),
            "tasks": self.q("SELECT * FROM maintenance_tasks"),
            "suppliers": self.q("SELECT * FROM suppliers"),
            "fuel_logs": self.q("SELECT * FROM fuel_logs"),
            "budgets": self.q("SELECT * FROM budgets"),
            "stock_transactions": self.q("SELECT * FROM stock_transactions"),
            "crew_members": self.q("SELECT * FROM crew_members"),
            "certifications": self.q("SELECT * FROM certifications"),
            "training_records": self.q("SELECT * FROM training_records"),
            "watch_schedules": self.q("SELECT * FROM watch_schedules"),
            "task_templates": self.q("SELECT * FROM task_templates"),
            "task_parts": self.q("SELECT * FROM task_parts"),
            "audit_log": self.q("SELECT * FROM audit_log"),
            "settings": redacted,
        }

    def delete_all_user_data(self):
        # Delete everything in one transaction so erasure cannot leave a
        # half-populated database behind if a statement fails.
        with self.cursor() as c:
            erase_statements = (
                "DELETE FROM watch_schedules",
                "DELETE FROM training_records",
                "DELETE FROM certifications",
                "DELETE FROM crew_members",
                "DELETE FROM fuel_logs",
                "DELETE FROM expenses",
                "DELETE FROM budgets",
                "DELETE FROM stock_transactions",
                "DELETE FROM task_parts",
                "DELETE FROM task_templates",
                "DELETE FROM maintenance_tasks",
                "DELETE FROM trip_logs",
                "DELETE FROM inventory_items",
                "DELETE FROM suppliers",
                "DELETE FROM vessels",
            )
            for sql in erase_statements:
                c.execute(sql)
            # Audit snapshots can contain personal data; erase them but leave a
            # final marker that this erasure occurred.
            c.execute("DELETE FROM audit_log")
        with self._vlock:
            self._vcache.clear()
        self.audit("delete_all_user_data", "all", None,
                   new_values={"note": "All user data erased after confirmation; prior audit entries removed as part of erasure."})

    # ---- Crew ----
    def get_crew_members(self):
        return self.q("SELECT * FROM crew_members ORDER BY last_name,first_name")

    def get_crew_member(self, cid):
        r = self.q("SELECT * FROM crew_members WHERE id=?", (cid,))
        return r[0] if r else None

    def add_crew_member(self, c):
        DataValidator.validate_crew_member(c)
        rid = self.ins("INSERT INTO crew_members(first_name,last_name,email,phone,emergency_contact,emergency_phone,role,date_joined,date_left,status,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (c.first_name.strip(), c.last_name.strip(), c.email.strip(), c.phone.strip(),
                        c.emergency_contact.strip(), c.emergency_phone.strip(), c.role.strip(),
                        c.date_joined.strip(), c.date_left.strip(), c.status, c.notes.strip()))
        self.audit("create", "crew_member", rid, new_values=c.__dict__)
        return rid

    def update_crew_member(self, c):
        DataValidator.validate_crew_member(c)
        old = self.get_crew_member(c.id)
        rc = self.u("UPDATE crew_members SET first_name=?,last_name=?,email=?,phone=?,emergency_contact=?,emergency_phone=?,role=?,date_joined=?,date_left=?,status=?,notes=? WHERE id=?",
                    (c.first_name.strip(), c.last_name.strip(), c.email.strip(), c.phone.strip(),
                     c.emergency_contact.strip(), c.emergency_phone.strip(), c.role.strip(),
                     c.date_joined.strip(), c.date_left.strip(), c.status, c.notes.strip(), c.id))
        if rc:
            self.audit("update", "crew_member", c.id, old_values=old, new_values=c.__dict__)
        return rc

    def delete_crew_member(self, cid):
        old = self.get_crew_member(cid)
        rc = self.u("DELETE FROM crew_members WHERE id=?", (cid,))
        if rc:
            self.audit("delete", "crew_member", cid, old_values=old)
        return rc

    def crew_counts(self):
        active = self.q("SELECT COUNT(*) c FROM crew_members WHERE status='active'")
        expiring = self.q("SELECT COUNT(*) c FROM certifications WHERE expiry_date IS NOT NULL AND expiry_date<=date('now','+30 days') AND expiry_date>=date('now')")
        expired_certs = self.q("SELECT COUNT(*) c FROM certifications WHERE expiry_date IS NOT NULL AND expiry_date<date('now')")
        return {'active': active[0]['c'] if active else 0,
                'expiring_certs': expiring[0]['c'] if expiring else 0,
                'expired_certs': expired_certs[0]['c'] if expired_certs else 0}

    # ---- Certifications ----
    def get_certifications(self, crew_id=None):
        if crew_id:
            return self.q("SELECT c.*,cm.first_name||' '||cm.last_name crew_member FROM certifications c LEFT JOIN crew_members cm ON c.crew_member_id=cm.id WHERE c.crew_member_id=? ORDER BY c.expiry_date", (crew_id,))
        return self.q("SELECT c.*,cm.first_name||' '||cm.last_name crew_member FROM certifications c LEFT JOIN crew_members cm ON c.crew_member_id=cm.id ORDER BY c.expiry_date")

    def add_certification(self, c):
        DataValidator.validate_certification(c)
        rid = self.ins("INSERT INTO certifications(crew_member_id,name,issuing_body,cert_number,category,issue_date,expiry_date) VALUES(?,?,?,?,?,?,?)",
                       (c.crew_member_id, c.name.strip(), c.issuing_body.strip(), c.cert_number.strip(),
                        c.category.strip(), c.issue_date.strip(), c.expiry_date.strip()))
        self.audit("create", "certification", rid, new_values=c.__dict__)
        return rid

    def update_certification(self, c):
        DataValidator.validate_certification(c)
        old_rows = self.q("SELECT * FROM certifications WHERE id=?", (c.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE certifications SET crew_member_id=?,name=?,issuing_body=?,cert_number=?,category=?,issue_date=?,expiry_date=? WHERE id=?",
                    (c.crew_member_id, c.name.strip(), c.issuing_body.strip(), c.cert_number.strip(),
                     c.category.strip(), c.issue_date.strip(), c.expiry_date.strip(), c.id))
        if rc:
            self.audit("update", "certification", c.id, old_values=old, new_values=c.__dict__)
        return rc

    def delete_certification(self, cid):
        old_rows = self.q("SELECT * FROM certifications WHERE id=?", (cid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM certifications WHERE id=?", (cid,))
        if rc:
            self.audit("delete", "certification", cid, old_values=old)
        return rc

    # ---- Training Records ----
    def get_training_records(self, crew_id=None):
        if crew_id:
            return self.q("SELECT t.*,cm.first_name||' '||cm.last_name crew_member FROM training_records t LEFT JOIN crew_members cm ON t.crew_member_id=cm.id WHERE t.crew_member_id=? ORDER BY t.date_completed DESC", (crew_id,))
        return self.q("SELECT t.*,cm.first_name||' '||cm.last_name crew_member FROM training_records t LEFT JOIN crew_members cm ON t.crew_member_id=cm.id ORDER BY t.date_completed DESC")

    def add_training_record(self, t):
        DataValidator.validate_training(t)
        rid = self.ins("INSERT INTO training_records(crew_member_id,course_name,provider,date_completed,expiry_date,cost,notes) VALUES(?,?,?,?,?,?,?)",
                       (t.crew_member_id, t.course_name.strip(), t.provider.strip(), t.date_completed.strip(),
                        t.expiry_date.strip(), t.cost, t.notes.strip()))
        self.audit("create", "training_record", rid, new_values=t.__dict__)
        return rid

    def update_training_record(self, t):
        DataValidator.validate_training(t)
        old_rows = self.q("SELECT * FROM training_records WHERE id=?", (t.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE training_records SET crew_member_id=?,course_name=?,provider=?,date_completed=?,expiry_date=?,cost=?,notes=? WHERE id=?",
                    (t.crew_member_id, t.course_name.strip(), t.provider.strip(), t.date_completed.strip(),
                     t.expiry_date.strip(), t.cost, t.notes.strip(), t.id))
        if rc:
            self.audit("update", "training_record", t.id, old_values=old, new_values=t.__dict__)
        return rc

    def delete_training_record(self, tid):
        old_rows = self.q("SELECT * FROM training_records WHERE id=?", (tid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM training_records WHERE id=?", (tid,))
        if rc:
            self.audit("delete", "training_record", tid, old_values=old)
        return rc

    # ---- Watch Schedules ----
    def get_watch_schedules(self, vessel_id=None, watch_date=None):
        q = "SELECT ws.*,cm.first_name||' '||cm.last_name crew_name,v.name vessel_name FROM watch_schedules ws LEFT JOIN crew_members cm ON ws.crew_member_id=cm.id LEFT JOIN vessels v ON ws.vessel_id=v.id"
        params: list[Any] = []
        where = []
        if vessel_id:
            where.append("ws.vessel_id=?")
            params.append(vessel_id)
        if watch_date:
            where.append("ws.date=?")
            params.append(watch_date)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY ws.date,ws.start_time"
        return self.q(q, tuple(params))

    def add_watch_schedule(self, w):
        DataValidator.validate_watch_schedule(w)
        rid = self.ins("INSERT INTO watch_schedules(crew_member_id,vessel_id,date,start_time,end_time,role_on_watch,notes) VALUES(?,?,?,?,?,?,?)",
                       (w.crew_member_id, w.vessel_id if w.vessel_id > 0 else None,
                        w.date.strip(), w.start_time.strip(), w.end_time.strip(),
                        w.role_on_watch.strip(), w.notes.strip()))
        self.audit("create", "watch_schedule", rid, new_values=w.__dict__)
        return rid

    def update_watch_schedule(self, w):
        DataValidator.validate_watch_schedule(w)
        old_rows = self.q("SELECT * FROM watch_schedules WHERE id=?", (w.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE watch_schedules SET crew_member_id=?,vessel_id=?,date=?,start_time=?,end_time=?,role_on_watch=?,notes=? WHERE id=?",
                    (w.crew_member_id, w.vessel_id if w.vessel_id > 0 else None,
                     w.date.strip(), w.start_time.strip(), w.end_time.strip(),
                     w.role_on_watch.strip(), w.notes.strip(), w.id))
        if rc:
            self.audit("update", "watch_schedule", w.id, old_values=old, new_values=w.__dict__)
        return rc

    def delete_watch_schedule(self, wid):
        old_rows = self.q("SELECT * FROM watch_schedules WHERE id=?", (wid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM watch_schedules WHERE id=?", (wid,))
        if rc:
            self.audit("delete", "watch_schedule", wid, old_values=old)
        return rc

    # ---- Task Parts ----
    def get_task_parts(self, task_id):
        return self.q("SELECT tp.*,ii.name part_name FROM task_parts tp LEFT JOIN inventory_items ii ON tp.item_id=ii.id WHERE tp.task_id=? ORDER BY tp.id", (task_id,))

    def add_task_part(self, tp):
        DataValidator.validate_task_part(tp)
        rid = self.ins("INSERT INTO task_parts(task_id,item_id,quantity_used,cost_per_unit) VALUES(?,?,?,?)",
                       (tp.task_id, tp.item_id, tp.quantity_used, tp.cost_per_unit))
        self.audit("create", "task_part", rid, new_values=tp.__dict__)
        return rid

    def delete_task_part(self, tpid):
        old_rows = self.q("SELECT * FROM task_parts WHERE id=?", (tpid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM task_parts WHERE id=?", (tpid,))
        if rc:
            self.audit("delete", "task_part", tpid, old_values=old)
        return rc

    # ---- Task Templates ----
    def get_task_templates(self):
        return self.q("SELECT * FROM task_templates ORDER BY name")

    def add_task_template(self, t):
        DataValidator.validate_template(t)
        rid = self.ins("INSERT INTO task_templates(name,system,description,priority,interval_days,interval_hours,default_vessel_type) VALUES(?,?,?,?,?,?,?)",
                       (t.name.strip(), t.system.strip(), t.description.strip(), t.priority, t.interval_days,
                        t.interval_hours, t.default_vessel_type.strip()))
        self.audit("create", "task_template", rid, new_values=t.__dict__)
        return rid

    def update_task_template(self, t):
        DataValidator.validate_template(t)
        old_rows = self.q("SELECT * FROM task_templates WHERE id=?", (t.id,))
        old = old_rows[0] if old_rows else None
        rc = self.u("UPDATE task_templates SET name=?,system=?,description=?,priority=?,interval_days=?,interval_hours=?,default_vessel_type=? WHERE id=?",
                    (t.name.strip(), t.system.strip(), t.description.strip(), t.priority, t.interval_days,
                     t.interval_hours, t.default_vessel_type.strip(), t.id))
        if rc:
            self.audit("update", "task_template", t.id, old_values=old, new_values=t.__dict__)
        return rc

    def delete_task_template(self, tid):
        old_rows = self.q("SELECT * FROM task_templates WHERE id=?", (tid,))
        old = old_rows[0] if old_rows else None
        rc = self.u("DELETE FROM task_templates WHERE id=?", (tid,))
        if rc:
            self.audit("delete", "task_template", tid, old_values=old)
        return rc

    # ---- Workflow ----
    def next_work_order(self):
        r = self.q("SELECT MAX(CAST(SUBSTR(work_order,4) AS INTEGER)) mx FROM maintenance_tasks WHERE work_order LIKE 'WO-%'")
        nxt = (r[0]['mx'] or 0) + 1 if r else 1
        return f"WO-{nxt:05d}"

    def complete_task(self, task_id, completed_by, completed_notes, cost):
        cost = DataValidator.to_float(cost, "Cost")
        if cost < 0:
            raise ValidationError("Cost cannot be negative")
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.cursor() as c:
            task = c.execute("SELECT * FROM maintenance_tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise ValidationError("Task not found")
            if task['status'] == 'completed':
                raise ValidationError("This task is already completed")
            c.execute("UPDATE maintenance_tasks SET status='completed',completed_at=?,completed_by=?,completed_notes=?,cost=? WHERE id=?",
                      (now, completed_by, completed_notes, cost, task_id))
            parts = c.execute("""SELECT tp.quantity_used,tp.item_id,ii.current_stock,ii.name item_name
                                 FROM task_parts tp JOIN inventory_items ii ON tp.item_id=ii.id
                                 WHERE tp.task_id=?""", (task_id,)).fetchall()
            for p in parts:
                have = p['current_stock'] or 0
                need = p['quantity_used'] or 0
                if need <= 0:
                    continue
                used = min(have, need)
                if used < need:
                    logger.warning("Part %s: needed %d, only %d in stock", p['item_name'], need, used)
                if used:
                    c.execute("UPDATE inventory_items SET current_stock=current_stock-? WHERE id=?", (used, p['item_id']))
                    c.execute("INSERT INTO stock_transactions(item_id,quantity,transaction_type,notes) VALUES(?,?,'remove',?)",
                              (p['item_id'], used, f"Used on task {task['work_order'] or ('#' + str(task_id))}"))
            if task['is_recurring'] and task['next_due'] and task['interval_days']:
                try:
                    old_due = datetime.datetime.strptime(task['next_due'], "%Y-%m-%d")
                    step = datetime.timedelta(days=int(task['interval_days']))
                    new_due_dt = old_due + step
                    today = datetime.datetime.now()
                    # Never schedule a fresh recurring task in the past.
                    guard = 0
                    while new_due_dt.date() <= today.date() and guard < 10000:
                        new_due_dt += step
                        guard += 1
                    new_due = new_due_dt.strftime("%Y-%m-%d")
                    row = c.execute("SELECT MAX(CAST(SUBSTR(work_order,4) AS INTEGER)) mx FROM maintenance_tasks WHERE work_order LIKE 'WO-%'").fetchone()
                    wo = f"WO-{(row['mx'] or 0) + 1:05d}"
                    c.execute("""INSERT INTO maintenance_tasks(vessel_id,system,task_name,description,next_due,status,priority,interval_days,interval_hours,is_recurring,work_order)
                                 VALUES(?,?,?,?,?,'pending',?,?,?,1,?)""",
                              (task['vessel_id'], task['system'], task['task_name'], task['description'],
                               new_due, task['priority'], task['interval_days'], task['interval_hours'], wo))
                except (ValueError, sqlite3.Error) as e:
                    logger.warning("Recurring task creation failed for #%s: %s", task_id, e)
        self.audit("complete_task", "maintenance_task", task_id,
                   new_values={"status": "completed", "completed_by": completed_by,
                               "completed_notes": completed_notes, "cost": cost})

    def check_overdue_tasks(self):
        count = self.u("UPDATE maintenance_tasks SET status='overdue' WHERE status='pending' AND next_due IS NOT NULL AND next_due<date('now')")
        if count:
            logger.info("Auto-overdue: %d tasks marked overdue", count)
        return count

    # ---- Export ----
    @staticmethod
    def _csv_safe(value):
        """Prevent spreadsheet formula injection in CSV exports."""
        if value is None:
            return ""
        if isinstance(value, (int, float, bool)):
            return value
        text = str(value)
        if text and text[:1] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + text
        return text

    def export_csv(self, path: str, query: str, params: tuple = (), comments: tuple = ()) -> int:
        if not str(path).lower().endswith(".csv"):
            path = str(path) + ".csv"
        p = Path(path)
        parent = p.parent
        if not parent.exists():
            raise ValidationError(f"Directory does not exist: {parent}")
        if not parent.is_dir():
            raise ValidationError(f"Not a directory: {parent}")
        rows = self.q(query, params)
        if not rows:
            return 0
        import io
        buf = io.StringIO()
        # Comment lines are prefixed so spreadsheet tools still open the
        # file, while keeping the export's provenance and disclaimer.
        for line in comments or ():
            text = " ".join(str(line).splitlines()).strip()
            if text:
                buf.write(f"# {text}\n")
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for row in rows:
            w.writerow({k: self._csv_safe(v) for k, v in row.items()})
        secure_write_bytes(path, buf.getvalue().encode('utf-8'), encrypt=True, mode=0o600)
        return len(rows)

    def close(self):
        self.connection_pool.close_all()

