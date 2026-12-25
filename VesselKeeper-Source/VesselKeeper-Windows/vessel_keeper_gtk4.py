#!/usr/bin/env python3
"""VesselKeeper - modern GTK4/libadwaita UI (Option 2 revamp)."""
import contextlib
import datetime
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from typing import Any, ClassVar

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango
from vessel_keeper_core import (
    APP_NAME,
    CONFIG_DIR,
    DATA_DIR,
    DATABASE_FILE,
    LOG_DIR,
    Budget,
    ConfigManager,
    CrewMember,
    Expense,
    FuelLog,
    MaintenanceTask,
    Supplier,
    ThreadSafeDatabase,
    TripLog,
    ValidationError,
    Vessel,
    format_date,
    format_money,
)


def format_number(v, decimals=1):
    try:
        return f"{float(v):,.{decimals}f}"
    except Exception:  # noqa: BLE001 - intentional application-boundary catch
        return str(v)

def get_db_size_str():
    try:
        size = os.path.getsize(DATABASE_FILE)
        for unit in ['B','KB','MB','GB']:
            if size < 1024:
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} TB"
    except Exception:  # noqa: BLE001 - intentional application-boundary catch
        return "unknown"




def _on_main(fn, *a):
    GLib.idle_add(fn, *a)


class RowObject(GObject.Object):
    """Generic row wrapper for Gtk.ColumnView models."""
    def __init__(self, data: dict):
        super().__init__()
        self.data = data

    def get(self, key, default=""):
        v = self.data.get(key, default)
        return "" if v is None else v


def make_column_view(columns, on_activate=None):
    """
    columns: list of (title, key, width, kind) where kind in str/int/float/money/date
    Returns (scrolled, column_view, selection_model, list_store)
    """
    store = Gio.ListStore(item_type=RowObject)
    selection = Gtk.SingleSelection(model=store)
    selection.set_autoselect(False)
    selection.set_can_unselect(True)

    cv = Gtk.ColumnView(model=selection)
    cv.add_css_class("data-table")
    cv.set_show_row_separators(True)
    cv.set_show_column_separators(False)

    for title, key, width, kind in columns:
        factory = Gtk.SignalListItemFactory()

        def _setup(factory, list_item, _kind=kind):
            lbl = Gtk.Label(xalign=0)
            lbl.set_margin_top(6)
            lbl.set_margin_bottom(6)
            lbl.set_margin_start(8)
            lbl.set_margin_end(8)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            if _kind in ('money', 'int', 'float'):
                lbl.set_xalign(1)
            list_item.set_child(lbl)

        def _bind(factory, list_item, _key=key, _kind=kind):
            lbl = list_item.get_child()
            item = list_item.get_item()
            if item is None:
                lbl.set_text("")
                return
            v = item.get(_key)
            if _kind == 'money':
                try:
                    lbl.set_text(format_money(float(v or 0)))
                except Exception:  # noqa: BLE001 - intentional application-boundary catch
                    lbl.set_text(str(v))
            elif _kind == 'date':
                lbl.set_text(format_date(str(v)) if v else "")
            elif _kind == 'float':
                try:
                    lbl.set_text(format_number(float(v or 0), 1))
                except Exception:  # noqa: BLE001 - intentional application-boundary catch
                    lbl.set_text(str(v))
            else:
                lbl.set_text(str(v) if v not in (None, "") else "")
            # low-stock hint
            if _key == 'current_stock':
                with contextlib.suppress(Exception):
                    stock = int(item.get('current_stock') or 0)
                    minv = int(item.get('minimum_stock') or 0)
                    if minv > 0 and stock <= minv:
                        lbl.add_css_class("warning")
                    else:
                        lbl.remove_css_class("warning")

        factory.connect("setup", _setup)
        factory.connect("bind", _bind)
        col = Gtk.ColumnViewColumn(title=title, factory=factory)
        col.set_resizable(True)
        if width:
            col.set_fixed_width(width)
        cv.append_column(col)

    if on_activate:
        cv.connect("activate", lambda cv, pos: on_activate(pos))

    scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scrolled.set_child(cv)
    return scrolled, cv, selection, store


def populate_store(store, rows):
    store.remove_all()
    for r in rows:
        if not isinstance(r, dict):
            with contextlib.suppress(Exception):
                r = dict(r)
        store.append(RowObject(r))


def selected_row(selection):
    item = selection.get_selected_item()
    return item.data if item else None


def show_toast(overlay, text, timeout=3):
    toast = Adw.Toast(title=text, timeout=timeout)
    overlay.add_toast(toast)


def _walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def dialog_validation_error(dlg, message):
    """Highlight the likely offending field and show inline feedback in the form."""
    stop = {"cannot", "must", "be", "a", "an", "the", "is", "not", "empty", "valid", "select", "already", "with", "this"}
    tokens = {w.strip(".,:-()?!'").lower() for w in str(message).split() if len(w.strip(".,:-()?!'")) > 2}
    tokens -= stop
    best = None
    score = 0
    for widget in _walk_widgets(dlg):
        title = ""
        with contextlib.suppress(Exception):
            title = str(widget.get_title() or "").lower()
        if not title:
            continue
        match = sum(1 for tok in tokens if tok in title)
        if match > score:
            best, score = widget, match
    if best is not None:
        with contextlib.suppress(Exception):
            best.add_css_class("error")
            best.set_tooltip_text(str(message))
            if not getattr(best, "_vk_error_bound", False):
                best.connect("changed", lambda _w, _row=best: _row.remove_css_class("error"))
                best._vk_error_bound = True
    label = getattr(dlg, "_vk_error_label", None)
    if label is None:
        label = Gtk.Label(xalign=0, wrap=True)
        label.add_css_class("error")
        label.set_margin_top(6)
        label.set_margin_bottom(6)
        label.set_margin_start(12)
        label.set_margin_end(12)
        dlg._vk_error_label = label
        for widget in _walk_widgets(dlg):
            if isinstance(widget, Adw.ToolbarView):
                with contextlib.suppress(Exception):
                    widget.add_bottom_bar(label)
                break
    label.set_text(str(message))


def error_dialog(parent, message, title="Error", dialog=None):
    if dialog is not None and isinstance(message, (ValidationError, ValueError, TypeError)):
        dialog_validation_error(dialog, message)
        return
    dlg = Adw.MessageDialog(transient_for=parent if isinstance(parent, Gtk.Window) else None,
                            heading=title, body=str(message))
    dlg.add_response("ok", "OK")
    dlg.set_default_response("ok")
    dlg.set_close_response("ok")
    dlg.present()


def confirm_dialog(parent, message, title="Confirm", ok_label="Delete", destructive=True, callback=None):
    dlg = Adw.MessageDialog(transient_for=parent if isinstance(parent, Gtk.Window) else None,
                            heading=title, body=str(message))
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("ok", ok_label)
    dlg.set_default_response("cancel")
    dlg.set_close_response("cancel")
    if destructive:
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)

    def _resp(d, resp):
        if callback:
            callback(resp == "ok")
    dlg.connect("response", _resp)
    dlg.present()



class LoginPage(Gtk.Box):
    def __init__(self, appwin, on_success):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.appwin = appwin
        self.on_success = on_success
        self.set_hexpand(True)
        self.set_vexpand(True)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="Sign in"))
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        content.set_margin_top(48)
        content.set_margin_bottom(48)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.set_halign(Gtk.Align.CENTER)
        content.set_valign(Gtk.Align.CENTER)

        status = Adw.StatusPage(title="Vessel Keeper", description="Sign in to continue.")
        status.set_icon_name("system-users-symbolic")
        content.append(status)

        clamp = Adw.Clamp(maximum_size=420)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        self.group = Adw.PreferencesGroup(title="Account")
        self.user_row = Adw.EntryRow(title="Username")
        self.pass_row = Adw.PasswordEntryRow(title="Password")
        self.group.add(self.user_row)
        self.group.add(self.pass_row)
        box.append(self.group)

        self.msg = Gtk.Label(label="")
        self.msg.add_css_class("error")
        self.msg.set_wrap(True)
        box.append(self.msg)

        btn = Gtk.Button(label="Sign In")
        btn.add_css_class("suggested-action")
        btn.add_css_class("pill")
        btn.connect("clicked", self._login)
        self.pass_row.connect("entry-activated", self._login)
        box.append(btn)

        clamp.set_child(box)
        content.append(clamp)
        toolbar.set_content(content)
        self.append(toolbar)

    def _login(self, *_):
        try:
            username = self.user_row.get_text().strip()
            password = self.pass_row.get_text()
            if not username:
                self.msg.set_text("Enter your username.")
                return
            user = self.appwin.db.authenticate_user(username, password)
            if not user:
                self.msg.set_text("Invalid username or password.")
                return
            self.appwin.current_user = user
            self.on_success()
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            self.msg.set_text(str(e))


class SetupPage(Gtk.Box):
    def __init__(self, appwin, on_success):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.appwin = appwin
        self.on_success = on_success

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="Initial Setup"))
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        content.set_margin_top(24)
        content.set_margin_bottom(24)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.set_halign(Gtk.Align.CENTER)

        status = Adw.StatusPage(title="Welcome to Vessel Keeper",
                                description="Fresh instance detected. Create the administrator account to continue.")
        status.set_icon_name("ship-symbolic" if False else "emblem-system-symbolic")
        content.append(status)

        clamp = Adw.Clamp(maximum_size=520)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        g1 = Adw.PreferencesGroup(title="Administrator account (required)")
        self.admin_user = Adw.EntryRow(title="Admin username")
        self.admin_user.set_text("admin")
        self.admin_name = Adw.EntryRow(title="Display name")
        self.admin_name.set_text("Administrator")
        self.admin_pass = Adw.PasswordEntryRow(title="Password")
        self.admin_pass2 = Adw.PasswordEntryRow(title="Confirm password")
        g1.add(self.admin_user)
        g1.add(self.admin_name)
        g1.add(self.admin_pass)
        g1.add(self.admin_pass2)
        box.append(g1)

        g2 = Adw.PreferencesGroup(title="Optional standard user")
        self.user_user = Adw.EntryRow(title="Username")
        self.user_name = Adw.EntryRow(title="Display name")
        self.user_pass = Adw.PasswordEntryRow(title="Password")
        self.user_pass2 = Adw.PasswordEntryRow(title="Confirm password")
        g2.add(self.user_user)
        g2.add(self.user_name)
        g2.add(self.user_pass)
        g2.add(self.user_pass2)
        box.append(g2)

        self.msg = Gtk.Label(label="")
        self.msg.add_css_class("error")
        self.msg.set_wrap(True)
        box.append(self.msg)

        btn = Gtk.Button(label="Create Accounts & Continue")
        btn.add_css_class("suggested-action")
        btn.add_css_class("pill")
        btn.connect("clicked", self._setup)
        box.append(btn)

        clamp.set_child(box)
        content.append(clamp)
        scroll.set_child(content)
        toolbar.set_content(scroll)
        self.append(toolbar)

    def _setup(self, *_):
        admin_user = self.admin_user.get_text().strip()
        admin_name = self.admin_name.get_text().strip()
        p1 = self.admin_pass.get_text()
        p2 = self.admin_pass2.get_text()
        if not admin_user:
            self.msg.set_text("Admin username is required.")
            return
        if not p1:
            self.msg.set_text("Admin password is required.")
            return
        if p1 != p2:
            self.msg.set_text("Admin passwords do not match.")
            return
        std_user = self.user_user.get_text().strip()
        su_p1 = self.user_pass.get_text()
        su_p2 = self.user_pass2.get_text()
        if std_user or su_p1 or su_p2 or self.user_name.get_text().strip():
            if not std_user:
                self.msg.set_text("Standard user username is required (or leave standard user fields blank).")
                return
            if not su_p1:
                self.msg.set_text("Standard user password is required.")
                return
            if su_p1 != su_p2:
                self.msg.set_text("Standard user passwords do not match.")
                return
        try:
            self.appwin.db.create_user(admin_user, admin_name, "admin", p1)
            if std_user:
                self.appwin.db.create_user(std_user, self.user_name.get_text().strip(), "user", su_p1)
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            self.msg.set_text(str(e))
            return
        user = self.appwin.db.get_user_by_username(admin_user)
        self.appwin.current_user = user
        self.on_success()


class BasePage(Gtk.Box):
    def __init__(self, appwin, title, subtitle=""):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.appwin = appwin
        self.title = title
        self.subtitle = subtitle
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_vexpand(True)
        self.toast_overlay.set_hexpand(True)
        self.append(self.toast_overlay)

        self.toolbar = Adw.ToolbarView()
        self.toast_overlay.set_child(self.toolbar)

        self.header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=title, subtitle=subtitle)
        self.header.set_title_widget(self.title_widget)
        self.toolbar.add_top_bar(self.header)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.content.set_margin_top(12)
        self.content.set_margin_bottom(12)
        self.content.set_margin_start(12)
        self.content.set_margin_end(12)
        self.toolbar.set_content(self.content)

    def toast(self, text, timeout=3):
        show_toast(self.toast_overlay, text, timeout)

    def refresh(self):
        pass

    def add_action_button(self, icon_name, tooltip, callback, css=None):
        btn = Gtk.Button(icon_name=icon_name)
        btn.set_tooltip_text(tooltip)
        if css:
            btn.add_css_class(css)
        btn.connect("clicked", lambda *_: callback())
        self.header.pack_end(btn)
        return btn

    def add_primary_button(self, label, callback):
        btn = Gtk.Button(label=label)
        btn.add_css_class("suggested-action")
        btn.connect("clicked", lambda *_: callback())
        self.header.pack_end(btn)
        return btn


class StatCard(Gtk.Frame):
    def __init__(self, title, value="0", icon=None, css=None):
        super().__init__()
        self.add_css_class("card")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.add_css_class("dim-label")
        self.value_lbl = Gtk.Label(label=str(value), xalign=0)
        self.value_lbl.add_css_class("title-1")
        if css:
            self.value_lbl.add_css_class(css)
        box.append(lbl)
        box.append(self.value_lbl)
        self.set_child(box)

    def set_value(self, value):
        self.value_lbl.set_text(str(value))


class DashboardPage(BasePage):
    def __init__(self, appwin):
        super().__init__(appwin, "Dashboard", "Fleet overview")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        body.set_margin_top(8)
        body.set_margin_bottom(16)
        body.set_margin_start(8)
        body.set_margin_end(8)

        # stat cards
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(6)
        flow.set_min_children_per_line(2)
        flow.set_column_spacing(12)
        flow.set_row_spacing(12)

        self.card_vessels = StatCard("Vessels")
        self.card_overdue = StatCard("Overdue Tasks", css="error")
        self.card_due = StatCard("Due Soon")
        self.card_low_stock = StatCard("Low Stock", css="warning")
        self.card_crew = StatCard("Active Crew")
        self.card_certs = StatCard("Expiring Certs", css="warning")
        for c in [self.card_vessels, self.card_overdue, self.card_due, self.card_low_stock, self.card_crew, self.card_certs]:
            flow.append(c)
        body.append(flow)

        # recent / alerts
        alerts_group = Adw.PreferencesGroup(title="Attention needed")
        self.alerts_box = Gtk.ListBox()
        self.alerts_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.alerts_box.add_css_class("boxed-list")
        alerts_group.add(self.alerts_box)
        body.append(alerts_group)

        info_group = Adw.PreferencesGroup(title="System")
        self.info_row = Adw.ActionRow(title="Database", subtitle="")
        self.info_row2 = Adw.ActionRow(title="Signed in as", subtitle="")
        info_group.add(self.info_row)
        info_group.add(self.info_row2)
        body.append(info_group)

        scroll.set_child(body)
        self.content.append(scroll)

    def _expiring_certs(self):
        lookahead = 30
        with contextlib.suppress(Exception):
            lookahead = max(1, int(self.appwin.db.get_setting("cert_expiry_lookahead_days", "30")))
        today = datetime.date.today()
        soon = today + datetime.timedelta(days=lookahead)
        certs = []
        for c in self.appwin.db.get_certifications():
            exp = c.get('expiry_date') or ''
            if exp:
                with contextlib.suppress(Exception):
                    d = datetime.date.fromisoformat(exp)
                    if today <= d <= soon:
                        certs.append(c)
        return certs

    def refresh(self):
        db = self.appwin.db
        try:
            vessels = db.get_summary("vessel_total", lambda: len(db.get_vessels()))
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            vessels = 0
        try:
            tc = db.get_summary("task_counts", db.task_counts)
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            tc = {}
        try:
            low = db.get_summary("low_stock_count", lambda: len(db.inventory_summary().get('low_items', [])))
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            low = 0
        try:
            crew = db.get_summary("active_crew_count", lambda: len(
                [c for c in db.get_crew_members() if (c.get('status') or 'active') == 'active']))
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            crew = 0
        try:
            certs = db.get_summary("expiring_certs_count", lambda: len(self._expiring_certs()))
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            certs = 0

        self.card_vessels.set_value(vessels)
        self.card_overdue.set_value(tc.get('overdue', 0))
        self.card_due.set_value(tc.get('due_soon', 0))
        self.card_low_stock.set_value(low)
        self.card_crew.set_value(crew)
        self.card_certs.set_value(certs)

        # alerts list
        while True:
            child = self.alerts_box.get_first_child()
            if child is None:
                break
            self.alerts_box.remove(child)

        alerts = []
        for t in []:
            pass
        # Overdue tasks
        try:
            all_tasks = db.get_tasks_with_vessels()
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            all_tasks = []
        for t in all_tasks:
            if t.get('status') == 'overdue':
                alerts.append(("Overdue task", "{} — {} (due {})".format(t.get('vessel_name',''), t.get('task_name',''), t.get('next_due','')), "dialog-warning-symbolic"))
        try:
            low_items = db.inventory_summary().get('low_items', [])
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            low_items = []
        for i in low_items[:10]:
            alerts.append(("Low stock", "{} (stock {} / min {})".format(i.get('name',''), i.get('current_stock',0), i.get('minimum_stock',0)), "software-update-urgent-symbolic"))
        for c in self._expiring_certs()[:10]:
            alerts.append(("Expiring certification", "{} — {} (expires {})".format(c.get('crew_member',''), c.get('name',''), c.get('expiry_date','')), "appointment-soon-symbolic"))

        if not alerts:
            row = Adw.ActionRow(title="All clear", subtitle="No urgent items right now.")
            row.add_prefix(Gtk.Image.new_from_icon_name("emblem-ok-symbolic"))
            self.alerts_box.append(row)
        else:
            for title, subtitle, icon in alerts[:20]:
                row = Adw.ActionRow(title=title, subtitle=subtitle)
                row.add_prefix(Gtk.Image.new_from_icon_name(icon))
                self.alerts_box.append(row)

        self.info_row.set_subtitle(get_db_size_str())
        u = self.appwin.current_user or {}
        self.info_row2.set_subtitle("{} ({})".format(u.get('username','-'), u.get('role','-')))


def make_entry_row(title, value=""):
    row = Adw.EntryRow(title=title)
    row.set_text(str(value or ""))
    return row


def make_combo_row(title, options, selected=None):
    model = Gtk.StringList.new([str(o) for o in options])
    row = Adw.ComboRow(title=title, model=model)
    if selected is not None and str(selected) in [str(o) for o in options]:
        idx = [str(o) for o in options].index(str(selected))
        row.set_selected(idx)
    return row


def combo_value(row):
    item = row.get_selected_item()
    return item.get_string() if item else ""



# ---- compatibility helpers ----
HAS_ADW_DIALOG = hasattr(Adw, "Dialog")

def make_dialog(title, parent, content_width=520, content_height=600):
    """Return (dialog, toolbar_view, header, save_button_slot) compatible across Adw versions."""
    if HAS_ADW_DIALOG:
        dlg = Adw.Dialog()
        if hasattr(dlg, "set_title"):
            dlg.set_title(title)
        dlg.set_content_width(content_width)
        dlg.set_content_height(content_height)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        dlg._vk_tv = tv
        dlg._vk_header = header
        return dlg
    else:
        dlg = Adw.Window(title=title, transient_for=parent if isinstance(parent, Gtk.Window) else None, modal=True)
        dlg.set_default_size(content_width, content_height)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        dlg._vk_tv = tv
        dlg._vk_header = header
        return dlg

def dialog_setup(dlg, save_label="Save", on_cancel=None):
    tv = dlg._vk_tv
    header = dlg._vk_header
    save_btn = Gtk.Button(label=save_label)
    save_btn.add_css_class("suggested-action")
    header.pack_end(save_btn)
    cancel_btn = Gtk.Button(label="Cancel")
    if on_cancel is None:
        on_cancel = lambda *_: dialog_close(dlg)
    cancel_btn.connect("clicked", on_cancel)
    header.pack_start(cancel_btn)
    tv.add_top_bar(header)
    return save_btn

def dialog_set_content(dlg, child):
    dlg._vk_tv.set_content(child)
    if HAS_ADW_DIALOG:
        dlg.set_child(dlg._vk_tv)
    else:
        dlg.set_content(dlg._vk_tv)

def dialog_present(dlg, parent):
    if HAS_ADW_DIALOG:
        dlg.present(parent)
    else:
        dlg.present()

def dialog_close(dlg):
    if HAS_ADW_DIALOG:
        dlg.close()
    else:
        dlg.close()

class VesselsPage(BasePage):
    COLS: ClassVar[Any] = [
        ("ID", "id", 60, "int"),
        ("Name", "name", 180, "str"),
        ("Type", "vessel_type", 140, "str"),
        ("Engine", "engine_make", 160, "str"),
        ("Location", "current_location", 160, "str"),
        ("Engine Hours", "engine_hours", 110, "float"),
        ("Flag", "flag_state", 140, "str"),
        ("Reg. No.", "official_number", 120, "str"),
    ]

    def __init__(self, appwin):
        super().__init__(appwin, "Vessels", "Manage your fleet")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        self.add_action_button("user-trash-symbolic", "Delete selected", self.delete_selected)
        self.add_action_button("document-edit-symbolic", "Edit selected", self.edit_selected)
        self.add_primary_button("Add Vessel", self.add_new)

        self.search = Gtk.SearchEntry(placeholder_text="Search vessels…")
        self.search.connect("search-changed", lambda *_: self.refresh())
        self.content.append(self.search)

        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)

    def refresh(self):
        try:
            rows = self.appwin.db.get_vessels()
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            self.toast(str(e)); return
        q = (self.search.get_text() or "").strip().lower()
        if q:
            rows = [r for r in rows if q in " ".join(str(r.get(k,'') or '') for k in ('name','vessel_type','engine_make','engine_model','current_location','flag_state','official_number','imo_number')).lower()]
        populate_store(self.store, rows)

    def _dialog(self, vessel=None):
        dlg = Adw.Dialog()
        dlg.set_title("Edit Vessel" if vessel else "Add Vessel")
        dlg.set_content_width(520)
        dlg.set_content_height(640)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: dlg.close())
        header.pack_start(cancel_btn)
        tv.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Vessel details")
        cfg = self.appwin.config.get() if getattr(self.appwin, 'config', None) else None
        jurisdiction = None
        try:
            from vessel_keeper_core import _load_jurisdiction_registry
            regy = _load_jurisdiction_registry(allow_custom=bool(getattr(cfg,'allow_custom_rulesets', True))) if cfg else None
            if regy and cfg:
                jurisdiction = regy.get(getattr(cfg,'jurisdiction_preset',''))
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            jurisdiction = None

        name = make_entry_row("Name *", (vessel or {}).get('name',''))
        vtype = make_entry_row("Type", (vessel or {}).get('vessel_type',''))
        make = make_entry_row("Engine make", (vessel or {}).get('engine_make',''))
        model = make_entry_row("Engine model", (vessel or {}).get('engine_model',''))
        loc = make_entry_row("Location", (vessel or {}).get('current_location',''))
        hours = make_entry_row("Engine hours", (vessel or {}).get('engine_hours', 0))
        flag_default = (vessel or {}).get('flag_state','') or (jurisdiction.name if jurisdiction and not vessel else '')
        flag = make_entry_row("Flag state", flag_default)
        port_default = (vessel or {}).get('port_of_registry','')
        port = make_entry_row("Port of registry", port_default)
        official = make_entry_row("Official number", (vessel or {}).get('official_number',''))
        imo = make_entry_row("IMO number", (vessel or {}).get('imo_number',''))
        reg = make_entry_row("Registration expiry (YYYY-MM-DD)", (vessel or {}).get('registration_expiry',''))
        for r in [name, vtype, make, model, loc, hours, flag, port, official, imo, reg]:
            g.add(r)
        if jurisdiction:
            hint = Gtk.Label(label=f"Jurisdiction preset: {jurisdiction.name}. Flag/registry prefilled for convenience (override for foreign-flagged vessels).", xalign=0)
            hint.set_wrap(True); hint.add_css_class("dim-label"); hint.set_margin_top(6)
            box.append(g)
            box.append(hint)
        else:
            box.append(g)
        box.append(g)
        scroll.set_child(box)
        tv.set_content(scroll)
        dlg.set_child(tv)

        def on_save(*_):
            try:
                v = Vessel(
                    id=(vessel or {}).get('id'),
                    name=name.get_text().strip(),
                    vessel_type=vtype.get_text().strip(),
                    engine_make=make.get_text().strip(),
                    engine_model=model.get_text().strip(),
                    current_location=loc.get_text().strip(),
                    engine_hours=float(hours.get_text().strip() or 0),
                    flag_state=flag.get_text().strip(),
                    port_of_registry=port.get_text().strip(),
                    official_number=official.get_text().strip(),
                    imo_number=imo.get_text().strip(),
                    registration_expiry=reg.get_text().strip(),
                )
                if vessel:
                    self.appwin.db.update_vessel(v)
                else:
                    self.appwin.db.add_vessel(v)
                dlg.close()
                self.refresh()
                self.toast("Vessel saved.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e, dialog=dlg)
        save_btn.connect("clicked", on_save)
        dlg.present(self.appwin)

    def add_new(self):
        self._dialog(None)

    def edit_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a vessel first.")
            return
        self._dialog(row)

    def delete_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a vessel first.")
            return
        def do_delete(ok):
            if not ok: return
            try:
                self.appwin.db.delete_vessel(row['id'])
                self.refresh()
                self.toast("Vessel deleted.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e)
        confirm_dialog(self.appwin, "Delete vessel '{}'? Related records may be affected.".format(row.get('name','')), callback=do_delete)


class InventoryPage(BasePage):
    COLS: ClassVar[Any] = [
        ("ID", "id", 60, "int"),
        ("Item", "name", 200, "str"),
        ("Part #", "part_number", 120, "str"),
        ("Category", "category", 140, "str"),
        ("Stock", "current_stock", 80, "int"),
        ("Min", "minimum_stock", 70, "int"),
        ("Unit Cost", "unit_cost", 100, "money"),
        ("Supplier", "supplier_name", 160, "str"),
    ]

    def __init__(self, appwin):
        super().__init__(appwin, "Parts & Inventory", "Track stock, categories, and suppliers")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        self.add_action_button("list-add-symbolic", "Adjust stock", self.adjust_stock)
        self.add_action_button("user-trash-symbolic", "Delete selected", self.delete_selected)
        self.add_action_button("document-edit-symbolic", "Edit selected", self.edit_selected)
        self.add_primary_button("Add Part", self.add_new)

        self.search = Gtk.SearchEntry(placeholder_text="Search parts…")
        self.search.connect("search-changed", lambda *_: self.refresh())
        self.content.append(self.search)

        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)

    def refresh(self):
        try:
            rows = self.appwin.db.get_items()
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            self.toast(str(e)); return
        q = (self.search.get_text() or "").strip().lower()
        if q:
            rows = [r for r in rows if q in " ".join(str(r.get(k,'') or '') for k in ('name','part_number','category','supplier_name')).lower()]
        populate_store(self.store, rows)

    def _dialog(self, item=None):
        dlg = Adw.Dialog()
        dlg.set_title("Edit Part" if item else "Add Part")
        dlg.set_content_width(520)
        dlg.set_content_height(620)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: dlg.close())
        header.pack_start(cancel_btn)
        tv.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)

        g = Adw.PreferencesGroup(title="Part details")
        name = make_entry_row("Item name *", (item or {}).get('name',''))
        pn = make_entry_row("Part number", (item or {}).get('part_number',''))

        # Category dropdown with premade options
        try:
            cats = self.appwin.db.get_part_categories()
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            cats = []
        cat_model = Gtk.StringList.new(cats if cats else [""])
        cat_row = Adw.ComboRow(title="Category", model=cat_model)
        cat_row.set_enable_search(True)
        current_cat = (item or {}).get('category', '') or ''
        if current_cat and cats and current_cat in cats:
            cat_row.set_selected(cats.index(current_cat))
        elif current_cat and cats:
            # add custom existing value to model front so it shows
            cat_model = Gtk.StringList.new([current_cat] + [c for c in cats if c != current_cat])
            cat_row.set_model(cat_model)
            cat_row.set_selected(0)

        # Also allow typed custom category via an entry row (for new categories)
        cat_custom = make_entry_row("New category (optional)", "")

        stock = make_entry_row("Current stock", (item or {}).get('current_stock', 0))
        minv = make_entry_row("Minimum stock", (item or {}).get('minimum_stock', 0))
        cost = make_entry_row("Unit cost", (item or {}).get('unit_cost', 0.0))

        # supplier
        try:
            suppliers = self.appwin.db.get_suppliers()
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            suppliers = []
        sup_names = ["— None —"] + [s['name'] for s in suppliers]
        sup_row = make_combo_row("Supplier", sup_names, (item or {}).get('supplier_name') or "— None —")
        sup_map = {s['name']: s['id'] for s in suppliers}

        for r in [name, pn, cat_row, cat_custom, stock, minv, cost, sup_row]:
            g.add(r)
        hint = Gtk.Label(label="Pick a premade category, or type a new one to save it for reuse.", xalign=0)
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        hint.set_margin_top(6)
        box.append(g)
        box.append(hint)
        scroll.set_child(box)
        tv.set_content(scroll)
        dlg.set_child(tv)

        def on_save(*_):
            try:
                cat = cat_custom.get_text().strip() or combo_value(cat_row)
                if cat == "":
                    cat = ""
                sup_name = combo_value(sup_row)
                supplier_id = sup_map.get(sup_name)
                vals = {
                    'name': name.get_text().strip(),
                    'pn': pn.get_text().strip(),
                    'cat': cat.strip(),
                    'stock': int(stock.get_text().strip() or 0),
                    'minstock': int(minv.get_text().strip() or 0),
                    'cost': float(cost.get_text().strip() or 0),
                    'supplier_id': supplier_id,
                }
                if item:
                    self.appwin.db.update_item(item['id'], vals['name'], vals['pn'], vals['cat'], vals['stock'], vals['minstock'], vals['cost'], vals['supplier_id'])
                else:
                    self.appwin.db.add_item(vals['name'], vals['pn'], vals['cat'], vals['stock'], vals['minstock'], vals['cost'], vals['supplier_id'])
                dlg.close()
                self.refresh()
                self.toast("Part saved.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e, dialog=dlg)
        save_btn.connect("clicked", on_save)
        dlg.present(self.appwin)

    def add_new(self):
        self._dialog(None)

    def edit_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a part first.")
            return
        self._dialog(row)

    def delete_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a part first.")
            return
        def do_delete(ok):
            if not ok: return
            try:
                self.appwin.db.delete_item(row['id'])
                self.refresh(); self.toast("Part deleted.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e)
        confirm_dialog(self.appwin, "Delete part '{}'?".format(row.get('name','')), callback=do_delete)

    def adjust_stock(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a part first.")
            return
        dlg = Adw.Dialog()
        dlg.set_title("Adjust Stock")
        dlg.set_content_width(420)
        dlg.set_content_height(300)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Apply")
        save_btn.add_css_class("suggested-action")
        header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: dlg.close())
        header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title=row.get('name',''))
        delta_row = make_entry_row("Change (+/-)", "0")
        notes_row = make_entry_row("Reason (optional)", "")
        g.add(delta_row); g.add(notes_row)
        hint = Gtk.Label(label="Use positive to add stock, negative to remove.", xalign=0)
        hint.add_css_class("dim-label")
        box.append(g); box.append(hint)
        tv.set_content(box)
        dlg.set_child(tv)

        def on_save(*_):
            try:
                delta = int(delta_row.get_text().strip() or 0)
                self.appwin.db.adjust_stock(row['id'], delta, notes_row.get_text().strip())
                dlg.close(); self.refresh(); self.toast("Stock updated.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e, dialog=dlg)
        save_btn.connect("clicked", on_save)
        dlg.present(self.appwin)


class MaintenancePage(BasePage):
    COLS: ClassVar[Any] = [
        ("ID", "id", 60, "int"),
        ("Vessel", "vessel_name", 160, "str"),
        ("System", "system", 120, "str"),
        ("Task", "task_name", 220, "str"),
        ("Due", "next_due", 110, "date"),
        ("Status", "status", 100, "str"),
        ("Priority", "priority", 90, "str"),
        ("WO", "work_order", 100, "str"),
    ]

    def __init__(self, appwin):
        super().__init__(appwin, "Maintenance", "Tasks, schedules, and work orders")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        self.add_action_button("emblem-ok-symbolic", "Mark complete", self.complete_selected)
        self.add_action_button("user-trash-symbolic", "Delete selected", self.delete_selected)
        self.add_action_button("document-edit-symbolic", "Edit selected", self.edit_selected)
        self.add_primary_button("Add Task", self.add_new)

        self.search = Gtk.SearchEntry(placeholder_text="Search tasks…")
        self.search.connect("search-changed", lambda *_: self.refresh())
        self.content.append(self.search)

        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)

    def refresh(self):
        try:
            rows = self.appwin.db.get_tasks_with_vessels()
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            self.toast(str(e)); return
        q = (self.search.get_text() or "").strip().lower()
        if q:
            rows = [r for r in rows if q in " ".join(str(r.get(k,'') or '') for k in ('vessel_name','system','task_name','status','priority','work_order')).lower()]
        populate_store(self.store, rows)

    def _dialog(self, task=None):
        dlg = Adw.Dialog()
        dlg.set_title("Edit Task" if task else "Add Task")
        dlg.set_content_width(560)
        dlg.set_content_height(700)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action")
        header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close())
        header.pack_start(cancel_btn)
        tv.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Task details")

        vessels = self.appwin.db.get_vessels()
        vnames = [v['name'] for v in vessels]
        vmap = {v['name']: v['id'] for v in vessels}
        rvmap = {v['id']: v['name'] for v in vessels}
        vessel_row = make_combo_row("Vessel *", vnames or ["— No vessels —"], rvmap.get((task or {}).get('vessel_id')))
        system = make_entry_row("System", (task or {}).get('system',''))
        name = make_entry_row("Task name *", (task or {}).get('task_name',''))
        due = make_entry_row("Next due (YYYY-MM-DD)", (task or {}).get('next_due',''))
        status = make_combo_row("Status", ["pending","in_progress","completed","overdue"], (task or {}).get('status','pending'))
        priority = make_combo_row("Priority", ["low","medium","high","critical"], (task or {}).get('priority','medium'))
        interval_days = make_entry_row("Interval days (optional)", (task or {}).get('interval_days') or "")
        interval_hours = make_entry_row("Interval hours (optional)", (task or {}).get('interval_hours') or "")
        recurring = make_combo_row("Recurring", ["No","Yes"], "Yes" if (task or {}).get('is_recurring') else "No")
        wo = make_entry_row("Work order (blank = auto)", (task or {}).get('work_order',''))
        cost = make_entry_row("Cost", (task or {}).get('cost', 0.0))

        for r in [vessel_row, system, name, due, status, priority, interval_days, interval_hours, recurring, wo, cost]:
            g.add(r)
        box.append(g)

        # Description (multiline)
        desc_group = Adw.PreferencesGroup(title="Description")
        desc_frame = Gtk.Frame()
        desc_scroll = Gtk.ScrolledWindow(min_content_height=100)
        desc_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
        desc_view.set_margin_top(8); desc_view.set_margin_bottom(8); desc_view.set_margin_start(8); desc_view.set_margin_end(8)
        desc_buf = desc_view.get_buffer()
        desc_buf.set_text((task or {}).get('description','') or '')
        desc_scroll.set_child(desc_view)
        desc_frame.set_child(desc_scroll)
        desc_group.add(desc_frame)
        box.append(desc_group)

        scroll.set_child(box)
        tv.set_content(scroll)
        dlg.set_child(tv)

        def on_save(*_):
            try:
                vn = combo_value(vessel_row)
                vid = vmap.get(vn)
                if not vid:
                    raise ValidationError("Select a vessel.")
                buf = desc_view.get_buffer()
                desc_text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
                t = MaintenanceTask(
                    id=(task or {}).get('id'),
                    vessel_id=vid,
                    system=system.get_text().strip(),
                    task_name=name.get_text().strip(),
                    description=desc_text.strip(),
                    next_due=due.get_text().strip(),
                    status=combo_value(status),
                    priority=combo_value(priority),
                    interval_days=int(interval_days.get_text().strip()) if interval_days.get_text().strip() else None,
                    interval_hours=float(interval_hours.get_text().strip()) if interval_hours.get_text().strip() else None,
                    is_recurring=1 if combo_value(recurring) == "Yes" else 0,
                    work_order=wo.get_text().strip(),
                    cost=float(cost.get_text().strip() or 0),
                )
                if task:
                    self.appwin.db.update_task(t)
                else:
                    self.appwin.db.add_task(t)
                dlg.close(); self.refresh(); self.toast("Task saved.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e, dialog=dlg)
        save_btn.connect("clicked", on_save)
        dlg.present(self.appwin)

    def add_new(self):
        if not self.appwin.db.get_vessels():
            self.toast("Add a vessel first.")
            return
        self._dialog(None)

    def edit_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a task first."); return
        self._dialog(row)

    def delete_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a task first."); return
        def do_delete(ok):
            if not ok: return
            try:
                self.appwin.db.delete_task(row['id']); self.refresh(); self.toast("Task deleted.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e)
        confirm_dialog(self.appwin, "Delete task '{}'?".format(row.get('task_name','')), callback=do_delete)

    def complete_selected(self):
        row = selected_row(self.sel)
        if not row:
            self.toast("Select a task first."); return
        dlg = Adw.Dialog(); dlg.set_title("Complete Task")
        dlg.set_content_width(420); dlg.set_content_height(320)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Complete"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title=row.get('task_name','Task'))
        who = make_entry_row("Completed by", (self.appwin.current_user or {}).get('username',''))
        notes = make_entry_row("Notes", "")
        cost = make_entry_row("Cost", row.get('cost', 0.0) or 0.0)
        for r in [who, notes, cost]: g.add(r)
        box.append(g); tv.set_content(box); dlg.set_child(tv)
        def on_save(*_):
            try:
                self.appwin.db.complete_task(row['id'], who.get_text().strip(), notes.get_text().strip(), float(cost.get_text().strip() or 0))
                dlg.close(); self.refresh(); self.toast("Task marked complete.")
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                error_dialog(self.appwin, e, dialog=dlg)
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)


class SuppliersPage(BasePage):
    COLS: ClassVar[Any] = [
        ("ID", "id", 60, "int"),
        ("Name", "name", 220, "str"),
        ("Contact", "contact", 160, "str"),
        ("Phone", "phone", 140, "str"),
        ("Email", "email", 200, "str"),
    ]
    def __init__(self, appwin):
        super().__init__(appwin, "Suppliers", "Vendors and contacts")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        self.add_action_button("user-trash-symbolic", "Delete selected", self.delete_selected)
        self.add_action_button("document-edit-symbolic", "Edit selected", self.edit_selected)
        self.add_primary_button("Add Supplier", self.add_new)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)

    def refresh(self):
        try: rows = self.appwin.db.get_suppliers()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        populate_store(self.store, rows)

    def _dialog(self, s=None):
        dlg = Adw.Dialog(); dlg.set_title("Edit Supplier" if s else "Add Supplier")
        dlg.set_content_width(460); dlg.set_content_height(420)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Supplier")
        name = make_entry_row("Name *", (s or {}).get('name',''))
        contact = make_entry_row("Contact", (s or {}).get('contact',''))
        phone = make_entry_row("Phone", (s or {}).get('phone',''))
        email = make_entry_row("Email", (s or {}).get('email',''))
        preferred = make_combo_row("Preferred", ["No","Yes"], "Yes" if (s or {}).get('preferred') else "No")
        for r in [name,contact,phone,email,preferred]: g.add(r)
        box.append(g); tv.set_content(box); dlg.set_child(tv)
        def on_save(*_):
            try:
                sup = Supplier(id=(s or {}).get('id'), name=name.get_text().strip(), contact=contact.get_text().strip(),
                               phone=phone.get_text().strip(), email=email.get_text().strip(),
                               preferred=(combo_value(preferred) == "Yes"))
                if s: self.appwin.db.update_supplier(sup)
                else: self.appwin.db.add_supplier(sup)
                dlg.close(); self.refresh(); self.toast("Supplier saved.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)

    def add_new(self): self._dialog(None)
    def edit_selected(self):
        row = selected_row(self.sel)
        if not row: self.toast("Select a supplier first."); return
        self._dialog(row)
    def delete_selected(self):
        row = selected_row(self.sel)
        if not row: self.toast("Select a supplier first."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_supplier(row['id']); self.refresh(); self.toast("Supplier deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete supplier '{}'?".format(row.get('name','')), callback=do_delete)


class ExpensesPage(BasePage):
    COLS: ClassVar[Any] = [
        ("ID","id",60,"int"), ("Date","expense_date",110,"date"), ("Vendor","vendor",160,"str"),
        ("Category","category",140,"str"), ("Description","description",220,"str"),
        ("Amount","amount",100,"money"), ("Currency","currency",80,"str"), ("Vessel","vessel_name",140,"str"),
    ]
    def __init__(self, appwin):
        super().__init__(appwin, "Expenses", "Costs and receipts")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        self.add_action_button("user-trash-symbolic", "Delete selected", self.delete_selected)
        self.add_action_button("document-edit-symbolic", "Edit selected", self.edit_selected)
        self.add_primary_button("Add Expense", self.add_new)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)

    def refresh(self):
        try: rows = self.appwin.db.get_expenses()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        populate_store(self.store, rows)

    def _dialog(self, ex=None):
        dlg = Adw.Dialog(); dlg.set_title("Edit Expense" if ex else "Add Expense")
        dlg.set_content_width(540); dlg.set_content_height(700)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Expense")
        vessels = self.appwin.db.get_vessels()
        vnames = ["— None —"] + [v['name'] for v in vessels]
        vmap = {v['name']: v['id'] for v in vessels}
        rv = {v['id']: v['name'] for v in vessels}
        cur_v = rv.get((ex or {}).get('vessel_id'), "— None —")

        cfg = self.appwin.config.get() if getattr(self.appwin, 'config', None) else None
        default_currency = getattr(cfg, 'currency', 'TTD') or 'TTD'
        default_tax_rate = getattr(cfg, 'gst_rate', 0.0) if cfg else 0.0
        tax_name = getattr(cfg, 'tax_name', '') or 'VAT'
        categories = list(dict.fromkeys((getattr(cfg, 'expense_categories', None) or []) + ["Fuel","Maintenance","Supplies","Dockage","Crew","Insurance","Registration","Equipment","Repairs","Food","Utilities","Miscellaneous"]))
        currencies = list(dict.fromkeys((getattr(cfg, 'currencies', None) or []) + ["TTD","USD","EUR","GBP","CAD","XCD","JMD","BBD","GYD","BZD","BSD","KYD","HTG","SRD","BMD"]))

        date = make_entry_row("Date (YYYY-MM-DD) *", (ex or {}).get('expense_date', datetime.date.today().isoformat()))
        vendor = make_entry_row("Vendor", (ex or {}).get('vendor',''))
        category = make_combo_row("Category *", categories, (ex or {}).get('category','Maintenance'))
        desc = make_entry_row("Description", (ex or {}).get('description',''))
        amount = make_entry_row("Amount *", (ex or {}).get('amount', 0.0))
        currency = make_combo_row("Currency", currencies, (ex or {}).get('currency', default_currency))
        vessel = make_combo_row("Vessel", vnames, cur_v)
        tax_cat = make_combo_row("Tax type (optional)", ["", tax_name, "VAT", "GCT", "Zero-rated", "Exempt", "Other"], (ex or {}).get('tax_category',''))
        gst_rate = make_entry_row(f"{tax_name} rate (%, estimate)", (ex or {}).get('gst_rate', default_tax_rate))
        tax_deductible = make_combo_row("Potentially tax-deductible (verify)", ["No","Yes"], "Yes" if (ex or {}).get('tax_deductible') else "No")

        # Trip selection
        trips = []
        try:
            trips = self.appwin.db.get_trips()
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            trips = []
        trip_names = ["— None —"]
        trip_map = {"— None —": None}
        for tr in trips:
            lbl = f"{tr.get('id')} - {tr.get('destination','?')} ({tr.get('departure','')})"
            trip_names.append(lbl)
            trip_map[lbl] = tr.get('id')
        cur_trip = "— None —"
        if (ex or {}).get('trip_id'):
            for lbl, tid in trip_map.items():
                if tid == (ex or {}).get('trip_id'):
                    cur_trip = lbl; break
        trip_row = make_combo_row("Trip (optional)", trip_names, cur_trip)

        for r in [date,vendor,category,desc,amount,currency,vessel,trip_row,tax_cat,gst_rate,tax_deductible]: g.add(r)
        box.append(g)

        note = Gtk.Label(label="Tax/deductibility values are informational estimates only. Confirm rates, exemptions, and deductibility with the relevant authority/accountant (e.g. BIR/TT Customs for Trinidad and Tobago).", xalign=0)
        note.set_wrap(True); note.add_css_class("dim-label"); note.set_margin_top(6)
        box.append(note)
        scroll.set_child(box); tv.set_content(scroll); dlg.set_child(tv)
        def on_save(*_):
            try:
                vn = combo_value(vessel)
                gst = float(gst_rate.get_text().strip() or 0)
                e = Expense(id=(ex or {}).get('id'),
                            expense_date=date.get_text().strip(),
                            vendor=vendor.get_text().strip(),
                            category=combo_value(category),
                            description=desc.get_text().strip(),
                            amount=float(amount.get_text().strip() or 0),
                            currency=combo_value(currency),
                            vessel_id=vmap.get(vn) or 0,
                            trip_id=trip_map.get(combo_value(trip_row)),
                            tax_category=combo_value(tax_cat),
                            gst_rate=gst,
                            tax_deductible=(combo_value(tax_deductible) == "Yes"))
                if ex: self.appwin.db.update_expense(e)
                else: self.appwin.db.add_expense(e)
                dlg.close(); self.refresh(); self.toast("Expense saved.")
            except Exception as err: error_dialog(self.appwin, err, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)

    def add_new(self): self._dialog(None)
    def edit_selected(self):
        row = selected_row(self.sel)
        if not row: self.toast("Select an expense first."); return
        self._dialog(row)
    def delete_selected(self):
        row = selected_row(self.sel)
        if not row: self.toast("Select an expense first."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_expense(row['id']); self.refresh(); self.toast("Expense deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete this expense?", callback=do_delete)


class UsersPage(BasePage):
    COLS: ClassVar[Any] = [("ID","id",60,"int"), ("Username","username",160,"str"), ("Display name","display_name",180,"str"), ("Role","role",100,"str"), ("Active","active",80,"int"), ("Last login","last_login_at",160,"str")]
    def __init__(self, appwin):
        super().__init__(appwin, "Users & Roles", "Admin-managed local accounts")
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        self.add_action_button("contact-new-symbolic", "Add user", self.add_new)
        self.add_action_button("dialog-password-symbolic", "Set password", self.set_password)
        self.add_action_button("user-trash-symbolic", "Delete selected", self.delete_selected)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS)
        self.content.append(scrolled)

    def refresh(self):
        if not self.appwin.is_admin():
            self.toast("Admin access required."); populate_store(self.store, []); return
        try: rows = self.appwin.db.list_users()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        populate_store(self.store, rows)

    def add_new(self):
        if not self.appwin.is_admin(): self.toast("Admin access required."); return
        dlg = Adw.Dialog(); dlg.set_title("Add User"); dlg.set_content_width(440); dlg.set_content_height(420)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Create"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="New user")
        username = make_entry_row("Username")
        display = make_entry_row("Display name")
        role = make_combo_row("Role", ["user","admin"], "user")
        pw = Adw.PasswordEntryRow(title="Password")
        pw2 = Adw.PasswordEntryRow(title="Confirm password")
        g.add(username); g.add(display); g.add(role); g.add(pw); g.add(pw2)
        box.append(g); tv.set_content(box); dlg.set_child(tv)
        def on_save(*_):
            try:
                if pw.get_text() != pw2.get_text(): raise ValidationError("Passwords do not match.")
                self.appwin.db.create_user(username.get_text().strip(), display.get_text().strip(), combo_value(role), pw.get_text())
                dlg.close(); self.refresh(); self.toast("User created.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)

    def set_password(self):
        if not self.appwin.is_admin(): self.toast("Admin access required."); return
        row = selected_row(self.sel)
        if not row: self.toast("Select a user first."); return
        dlg = Adw.Dialog(); dlg.set_title("Set Password"); dlg.set_content_width(420); dlg.set_content_height(300)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title=row.get('username',''))
        pw = Adw.PasswordEntryRow(title="New password")
        pw2 = Adw.PasswordEntryRow(title="Confirm password")
        g.add(pw); g.add(pw2); box.append(g); tv.set_content(box); dlg.set_child(tv)
        def on_save(*_):
            try:
                if pw.get_text() != pw2.get_text(): raise ValidationError("Passwords do not match.")
                self.appwin.db.set_user_password(row['id'], pw.get_text())
                dlg.close(); self.toast("Password updated.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)

    def delete_selected(self):
        if not self.appwin.is_admin(): self.toast("Admin access required."); return
        row = selected_row(self.sel)
        if not row: self.toast("Select a user first."); return
        if self.appwin.current_user and row['id'] == self.appwin.current_user.get('id'):
            self.toast("You cannot delete the currently signed-in account."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_user(row['id']); self.refresh(); self.toast("User deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete user '{}'?".format(row.get('username','')), callback=do_delete)


class CrewPage(BasePage):
    COLS: ClassVar[Any] = [("ID","id",60,"int"),("First name","first_name",140,"str"),("Last name","last_name",140,"str"),("Role","role",140,"str"),("Status","status",100,"str"),("Phone","phone",140,"str"),("Email","email",200,"str")]
    def __init__(self, appwin):
        super().__init__(appwin, "Crew", "Crew members and contact details")
        self.add_action_button("view-refresh-symbolic","Refresh",self.refresh)
        self.add_action_button("user-trash-symbolic","Delete selected",self.delete_selected)
        self.add_action_button("document-edit-symbolic","Edit selected",self.edit_selected)
        self.add_primary_button("Add Crew Member", self.add_new)
        self.search = Gtk.SearchEntry(placeholder_text="Search crew…")
        self.search.connect("search-changed", lambda *_: self.refresh())
        self.content.append(self.search)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)
    def refresh(self):
        try: rows = self.appwin.db.get_crew_members()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        q=(self.search.get_text() or '').strip().lower()
        if q:
            rows=[r for r in rows if q in " ".join(str(r.get(k,'') or '') for k in ('first_name','last_name','role','status','email','phone')).lower()]
        populate_store(self.store, rows)
    def _dialog(self, c=None):
        dlg = Adw.Dialog(); dlg.set_title("Edit Crew Member" if c else "Add Crew Member")
        dlg.set_content_width(520); dlg.set_content_height(720)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Crew details")
        first = make_entry_row("First name *", (c or {}).get('first_name',''))
        last = make_entry_row("Last name *", (c or {}).get('last_name',''))
        role = make_combo_row("Role *", ["Captain","First Mate","Engineer","Deckhand","Cook","Crew","Purser","Engine Cadet","Deck Cadet","Electrician","Bosun","Other"], (c or {}).get('role','Crew'))
        status = make_combo_row("Status", ["active","inactive","terminated"], (c or {}).get('status','active'))
        email = make_entry_row("Email", (c or {}).get('email',''))
        phone = make_entry_row("Phone", (c or {}).get('phone',''))
        emergency_contact = make_entry_row("Emergency contact", (c or {}).get('emergency_contact',''))
        emergency_phone = make_entry_row("Emergency phone", (c or {}).get('emergency_phone',''))
        date_joined = make_entry_row("Date joined (YYYY-MM-DD)", (c or {}).get('date_joined',''))
        date_left = make_entry_row("Date left (YYYY-MM-DD)", (c or {}).get('date_left',''))
        notes = make_entry_row("Notes", (c or {}).get('notes',''))
        for r in [first,last,role,status,email,phone,emergency_contact,emergency_phone,date_joined,date_left,notes]: g.add(r)
        box.append(g); scroll.set_child(box); tv.set_content(scroll); dlg.set_child(tv)
        def on_save(*_):
            try:
                cm = CrewMember(id=(c or {}).get('id'),
                    first_name=first.get_text().strip(), last_name=last.get_text().strip(),
                    role=combo_value(role), status=combo_value(status),
                    email=email.get_text().strip(), phone=phone.get_text().strip(),
                    emergency_contact=emergency_contact.get_text().strip(), emergency_phone=emergency_phone.get_text().strip(),
                    date_joined=date_joined.get_text().strip(), date_left=date_left.get_text().strip(),
                    notes=notes.get_text().strip())
                if c: self.appwin.db.update_crew_member(cm)
                else: self.appwin.db.add_crew_member(cm)
                dlg.close(); self.refresh(); self.toast("Crew member saved.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)
    def add_new(self): self._dialog(None)
    def edit_selected(self):
        row = selected_row(self.sel)
        if not row: self.toast("Select a crew member first."); return
        self._dialog(row)
    def delete_selected(self):
        row = selected_row(self.sel)
        if not row: self.toast("Select a crew member first."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_crew_member(row['id']); self.refresh(); self.toast("Crew member deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete crew member '{} {}'?".format(row.get('first_name',''), row.get('last_name','')), callback=do_delete)


class TripsPage(BasePage):
    COLS: ClassVar[Any] = [("ID","id",60,"int"),("Vessel","vessel_name",160,"str"),("Departure","departure",160,"str"),("Arrival","arrival",160,"str"),("Destination","destination",160,"str"),("Distance (nm)","distance",110,"float"),("Fuel used","fuel_used",100,"float")]
    def __init__(self, appwin):
        super().__init__(appwin, "Trip Log", "Voyages and movements")
        self.add_action_button("view-refresh-symbolic","Refresh",self.refresh)
        self.add_action_button("user-trash-symbolic","Delete selected",self.delete_selected)
        self.add_action_button("document-edit-symbolic","Edit selected",self.edit_selected)
        self.add_primary_button("Add Trip", self.add_new)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)
    def refresh(self):
        try: rows = self.appwin.db.get_trips()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        populate_store(self.store, rows)
    def _dialog(self, trip=None):
        dlg = Adw.Dialog(); dlg.set_title("Edit Trip" if trip else "Add Trip")
        dlg.set_content_width(520); dlg.set_content_height(560)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Trip details")
        vessels = self.appwin.db.get_vessels()
        vnames=[v['name'] for v in vessels]; vmap={v['name']:v['id'] for v in vessels}; rvmap={v['id']:v['name'] for v in vessels}
        vessel = make_combo_row("Vessel *", vnames or ["— No vessels —"], rvmap.get((trip or {}).get('vessel_id')))
        departure = make_entry_row("Departure (YYYY-MM-DD HH:MM)", (trip or {}).get('departure',''))
        arrival = make_entry_row("Arrival (YYYY-MM-DD HH:MM)", (trip or {}).get('arrival',''))
        destination = make_entry_row("Destination", (trip or {}).get('destination',''))
        distance = make_entry_row("Distance (nm)", (trip or {}).get('distance',0.0))
        fuel_used = make_entry_row("Fuel used", (trip or {}).get('fuel_used',0.0))
        for r in [vessel,departure,arrival,destination,distance,fuel_used]: g.add(r)
        box.append(g); scroll.set_child(box); tv.set_content(scroll); dlg.set_child(tv)
        def on_save(*_):
            try:
                vn=combo_value(vessel); vid=vmap.get(vn)
                if not vid: raise ValidationError("Select a vessel.")
                obj = TripLog(id=(trip or {}).get('id'), vessel_id=vid, departure=departure.get_text().strip(),
                              arrival=arrival.get_text().strip(), destination=destination.get_text().strip(),
                              distance=float(distance.get_text().strip() or 0), fuel_used=float(fuel_used.get_text().strip() or 0))
                if trip: self.appwin.db.update_trip(obj)
                else: self.appwin.db.add_trip(obj)
                dlg.close(); self.refresh(); self.toast("Trip saved.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)
    def add_new(self):
        if not self.appwin.db.get_vessels(): self.toast("Add a vessel first."); return
        self._dialog(None)
    def edit_selected(self):
        row=selected_row(self.sel)
        if not row: self.toast("Select a trip first."); return
        self._dialog(row)
    def delete_selected(self):
        row=selected_row(self.sel)
        if not row: self.toast("Select a trip first."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_trip(row['id']); self.refresh(); self.toast("Trip deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete this trip?", callback=do_delete)


class FuelPage(BasePage):
    COLS: ClassVar[Any] = [("ID","id",60,"int"),("Vessel","vessel_name",160,"str"),("Gallons","gallons",100,"float"),("Cost/gal","cost_per_gallon",100,"money"),("Total","total_cost",100,"money"),("Fuel type","fuel_type",120,"str"),("Vendor","vendor",140,"str"),("Location","location",140,"str")]
    def __init__(self, appwin):
        super().__init__(appwin, "Fuel Log", "Fuel purchases and usage")
        self.add_action_button("view-refresh-symbolic","Refresh",self.refresh)
        self.add_action_button("user-trash-symbolic","Delete selected",self.delete_selected)
        self.add_action_button("document-edit-symbolic","Edit selected",self.edit_selected)
        self.add_primary_button("Add Fuel Entry", self.add_new)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)
    def refresh(self):
        try: rows = self.appwin.db.get_fuel_logs()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        populate_store(self.store, rows)
    def _dialog(self, fl=None):
        dlg = Adw.Dialog(); dlg.set_title("Edit Fuel Entry" if fl else "Add Fuel Entry")
        dlg.set_content_width(520); dlg.set_content_height(640)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Fuel entry")
        vessels = self.appwin.db.get_vessels()
        vnames=[v['name'] for v in vessels]; vmap={v['name']:v['id'] for v in vessels}; rvmap={v['id']:v['name'] for v in vessels}
        vessel = make_combo_row("Vessel *", vnames or ["— No vessels —"], rvmap.get((fl or {}).get('vessel_id')))
        gallons = make_entry_row("Gallons", (fl or {}).get('gallons',0.0))
        cpg = make_entry_row("Cost per gallon", (fl or {}).get('cost_per_gallon',0.0))
        total = make_entry_row("Total cost", (fl or {}).get('total_cost',0.0))
        fuel_type = make_entry_row("Fuel type", (fl or {}).get('fuel_type',''))
        vendor = make_entry_row("Vendor", (fl or {}).get('vendor',''))
        location = make_entry_row("Location", (fl or {}).get('location',''))
        engine_hours = make_entry_row("Engine hours", (fl or {}).get('engine_hours',0.0))
        for r in [vessel,gallons,cpg,total,fuel_type,vendor,location,engine_hours]: g.add(r)
        box.append(g); scroll.set_child(box); tv.set_content(scroll); dlg.set_child(tv)
        def on_save(*_):
            try:
                vn=combo_value(vessel); vid=vmap.get(vn)
                if not vid: raise ValidationError("Select a vessel.")
                obj = FuelLog(id=(fl or {}).get('id'), vessel_id=vid,
                              gallons=float(gallons.get_text().strip() or 0),
                              cost_per_gallon=float(cpg.get_text().strip() or 0),
                              total_cost=float(total.get_text().strip() or 0),
                              fuel_type=fuel_type.get_text().strip(), vendor=vendor.get_text().strip(),
                              location=location.get_text().strip(), engine_hours=float(engine_hours.get_text().strip() or 0))
                if fl: self.appwin.db.update_fuel_log(obj)
                else: self.appwin.db.add_fuel_log(obj)
                dlg.close(); self.refresh(); self.toast("Fuel entry saved.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)
    def add_new(self):
        if not self.appwin.db.get_vessels(): self.toast("Add a vessel first."); return
        self._dialog(None)
    def edit_selected(self):
        row=selected_row(self.sel)
        if not row: self.toast("Select a fuel entry first."); return
        self._dialog(row)
    def delete_selected(self):
        row=selected_row(self.sel)
        if not row: self.toast("Select a fuel entry first."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_fuel_log(row['id']); self.refresh(); self.toast("Fuel entry deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete this fuel entry?", callback=do_delete)


class BudgetsPage(BasePage):
    COLS: ClassVar[Any] = [("ID","id",60,"int"),("Vessel","vessel_name",160,"str"),("Fiscal year","fiscal_year",100,"int"),("Category","category",140,"str"),("Budgeted","budget_amount",110,"money"),("Spent","spent_amount",110,"money")]
    def __init__(self, appwin):
        super().__init__(appwin, "Budgets", "Budget planning and tracking")
        self.add_action_button("view-refresh-symbolic","Refresh",self.refresh)
        self.add_action_button("user-trash-symbolic","Delete selected",self.delete_selected)
        self.add_action_button("document-edit-symbolic","Edit selected",self.edit_selected)
        self.add_primary_button("Add Budget", self.add_new)
        scrolled, self.cv, self.sel, self.store = make_column_view(self.COLS, on_activate=lambda pos: self.edit_selected())
        self.content.append(scrolled)
    def refresh(self):
        try: rows = self.appwin.db.get_budgets()
        except Exception as e: self.toast(str(e)); return  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        populate_store(self.store, rows)
    def _dialog(self, b=None):
        dlg = Adw.Dialog(); dlg.set_title("Edit Budget" if b else "Add Budget")
        dlg.set_content_width(500); dlg.set_content_height(520)
        tv = Adw.ToolbarView(); header = Adw.HeaderBar()
        save_btn = Gtk.Button(label="Save"); save_btn.add_css_class("suggested-action"); header.pack_end(save_btn)
        cancel_btn = Gtk.Button(label="Cancel"); cancel_btn.connect("clicked", lambda *_: dlg.close()); header.pack_start(cancel_btn)
        tv.add_top_bar(header)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(12); box.set_margin_bottom(12); box.set_margin_start(12); box.set_margin_end(12)
        g = Adw.PreferencesGroup(title="Budget")
        vessels = self.appwin.db.get_vessels()
        vnames=[v['name'] for v in vessels]; vmap={v['name']:v['id'] for v in vessels}; rvmap={v['id']:v['name'] for v in vessels}
        vessel = make_combo_row("Vessel *", vnames or ["— No vessels —"], rvmap.get((b or {}).get('vessel_id')))
        fiscal_year = make_entry_row("Fiscal year *", (b or {}).get('fiscal_year', datetime.datetime.now().year))
        category = make_combo_row("Category *", ["Fuel","Maintenance","Supplies","Dockage","Crew","Insurance","Registration","Equipment","Repairs","Food","Utilities","Miscellaneous"], (b or {}).get('category','Maintenance'))
        amount = make_entry_row("Budget amount *", (b or {}).get('budget_amount',0.0))
        notes = make_entry_row("Notes", (b or {}).get('notes',''))
        for r in [vessel,fiscal_year,category,amount,notes]: g.add(r)
        box.append(g); scroll.set_child(box); tv.set_content(scroll); dlg.set_child(tv)
        def on_save(*_):
            try:
                vn=combo_value(vessel); vid=vmap.get(vn)
                if not vid: raise ValidationError("Select a vessel.")
                obj = Budget(id=(b or {}).get('id'), vessel_id=vid,
                             fiscal_year=int(fiscal_year.get_text().strip() or datetime.datetime.now().year),
                             category=combo_value(category),
                             budget_amount=float(amount.get_text().strip() or 0),
                             notes=notes.get_text().strip())
                if b: self.appwin.db.update_budget(obj)
                else: self.appwin.db.add_budget(obj)
                dlg.close(); self.refresh(); self.toast("Budget saved.")
            except Exception as e: error_dialog(self.appwin, e, dialog=dlg)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        save_btn.connect("clicked", on_save); dlg.present(self.appwin)
    def add_new(self):
        if not self.appwin.db.get_vessels(): self.toast("Add a vessel first."); return
        self._dialog(None)
    def edit_selected(self):
        row=selected_row(self.sel)
        if not row: self.toast("Select a budget first."); return
        self._dialog(row)
    def delete_selected(self):
        row=selected_row(self.sel)
        if not row: self.toast("Select a budget first."); return
        def do_delete(ok):
            if not ok: return
            try: self.appwin.db.delete_budget(row['id']); self.refresh(); self.toast("Budget deleted.")
            except Exception as e: error_dialog(self.appwin, e)  # noqa: BLE001 - intentional UI boundary; error surfaced to user
        confirm_dialog(self.appwin, "Delete this budget?", callback=do_delete)


class SimpleListPage(BasePage):
    """Generic read-only/simple list page for less-migrated modules."""
    def __init__(self, appwin, title, subtitle, columns, loader, add_cb=None):
        super().__init__(appwin, title, subtitle)
        self.loader = loader
        self.add_action_button("view-refresh-symbolic", "Refresh", self.refresh)
        if add_cb:
            self.add_primary_button("Add", add_cb)
        scrolled, self.cv, self.sel, self.store = make_column_view(columns)
        self.content.append(scrolled)
    def refresh(self):
        try:
            rows = self.loader()
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            self.toast(str(e)); return
        populate_store(self.store, rows)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1360, 860)
        self.db = app.db
        self.current_user = None

        self.root_stack = Gtk.Stack()
        self.set_content(self.root_stack)

        # will be set after auth
        self.main_box = None
        self.pages = {}
        self.stack = None

        # decide initial screen
        try:
            has_users = len(self.db.list_users()) > 0
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            has_users = True
        if not has_users:
            self.root_stack.add_named(SetupPage(self, self._on_authed), "setup")
            self.root_stack.set_visible_child_name("setup")
        else:
            self.root_stack.add_named(LoginPage(self, self._on_authed), "login")
            self.root_stack.set_visible_child_name("login")

    def is_admin(self):
        return bool(self.current_user and self.current_user.get('role') == 'admin')

    def _on_authed(self):
        # build main UI
        if self.main_box is None:
            self._build_main_ui()
        self.root_stack.set_visible_child_name("main")
        self._show_page("dashboard")

    def _build_main_ui(self):
        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_vexpand(True); self.toast_overlay.set_hexpand(True)
        self.main_box.append(self.toast_overlay)

        split = Adw.NavigationSplitView()
        split.set_sidebar_width_fraction(0.22)
        split.set_min_sidebar_width(220)
        split.set_max_sidebar_width(320)

        # Sidebar
        sidebar_toolbar = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="Fleet management"))
        search_btn = Gtk.Button(icon_name="system-search-symbolic")
        search_btn.set_tooltip_text("Search all records")
        search_btn.connect("clicked", lambda *_: self._open_global_search())
        sidebar_header.pack_end(search_btn)
        sidebar_toolbar.add_top_bar(sidebar_header)

        self.sidebar_list = Gtk.ListBox()
        self.sidebar_list.add_css_class("navigation-sidebar")
        self.sidebar_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.sidebar_list.connect("row-selected", self._on_nav_selected)

        nav_items = [
            ("dashboard", "Dashboard", "view-grid-symbolic"),
            ("vessels", "Vessels", "directions-boat-symbolic"),
            ("maintenance", "Maintenance", "emblem-system-symbolic"),
            ("inventory", "Parts & Inventory", "package-x-generic-symbolic"),
            ("suppliers", "Suppliers", "system-users-symbolic"),
            ("expenses", "Expenses", "x-office-spreadsheet-symbolic"),
            ("crew", "Crew", "contact-new-symbolic"),
            ("trips", "Trip Log", "mark-location-symbolic"),
            ("fuel", "Fuel Log", "fuel-symbolic" if False else "media-record-symbolic"),
            ("budgets", "Budgets", "accessories-calculator-symbolic"),
            ("users", "Users & Roles", "dialog-password-symbolic"),
        ]
        self._nav_rows = {}
        for key, label, icon in nav_items:
            row = Gtk.ListBoxRow()
            row._page_key = key
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_margin_top(8); box.set_margin_bottom(8); box.set_margin_start(6); box.set_margin_end(6)
            box.append(Gtk.Image.new_from_icon_name(icon))
            box.append(Gtk.Label(label=label, xalign=0))
            row.set_child(box)
            self.sidebar_list.append(row)
            self._nav_rows[key] = row

        side_scroll = Gtk.ScrolledWindow(vexpand=True)
        side_scroll.set_child(self.sidebar_list)
        sidebar_toolbar.set_content(side_scroll)

        # user footer
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        footer.set_margin_top(8); footer.set_margin_bottom(8); footer.set_margin_start(12); footer.set_margin_end(12)
        u = self.current_user or {}
        self.user_lbl = Gtk.Label(label="Signed in: {} ({})".format(u.get('username',''), u.get('role','')), xalign=0)
        self.user_lbl.add_css_class("dim-label")
        footer.append(self.user_lbl)
        logout_btn = Gtk.Button(label="Sign out")
        logout_btn.connect("clicked", lambda *_: self._logout())
        footer.append(logout_btn)
        sidebar_toolbar.add_bottom_bar(footer)

        split.set_sidebar(Adw.NavigationPage.new(sidebar_toolbar, "Navigation"))

        # Content
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        content_toolbar = Adw.ToolbarView()
        # no separate header; each page has its own
        content_toolbar.set_content(self.stack)
        split.set_content(Adw.NavigationPage.new(content_toolbar, "Content"))

        self.toast_overlay.set_child(split)
        self.root_stack.add_named(self.main_box, "main")

        # pages
        self.pages["dashboard"] = DashboardPage(self)
        self.pages["vessels"] = VesselsPage(self)
        self.pages["maintenance"] = MaintenancePage(self)
        self.pages["inventory"] = InventoryPage(self)
        self.pages["suppliers"] = SuppliersPage(self)
        self.pages["expenses"] = ExpensesPage(self)
        self.pages["users"] = UsersPage(self)
        self.pages["crew"] = CrewPage(self)
        self.pages["trips"] = TripsPage(self)
        self.pages["fuel"] = FuelPage(self)
        self.pages["budgets"] = BudgetsPage(self)

        for key, page in self.pages.items():
            self.stack.add_named(page, key)

    def _on_nav_selected(self, listbox, row):
        if not row:
            return
        self._show_page(row._page_key)

    def _show_page(self, key):
        if key not in self.pages:
            return
        self.stack.set_visible_child_name(key)
        page = self.pages[key]
        try:
            page.refresh()
        except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
            with contextlib.suppress(Exception):
                page.toast(str(e))
        # sync sidebar selection
        row = self._nav_rows.get(key)
        if row and self.sidebar_list.get_selected_row() != row:
            self.sidebar_list.select_row(row)

    def _open_global_search(self):
        dlg = Adw.Dialog()
        dlg.set_title("Search Records")
        dlg.set_content_width(560)
        dlg.set_content_height(480)
        tv = Adw.ToolbarView()
        header = Adw.HeaderBar()
        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda *_: dlg.close())
        header.pack_end(close_btn)
        tv.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        entry = Gtk.SearchEntry(placeholder_text="Search vessels, parts, tasks, trips, expenses, crew…")
        results = Gtk.ListBox()
        results.add_css_class("boxed-list")
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_child(results)
        box.append(entry)
        box.append(scroll)
        tv.set_content(box)
        dlg.set_child(tv)

        def run_search(*_):
            while True:
                child = results.get_first_child()
                if child is None:
                    break
                results.remove(child)
            term = (entry.get_text() or "").strip()
            if not term:
                return
            try:
                rows = self.db.search_records(term, limit=50)
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                results.append(Adw.ActionRow(title="Search failed", subtitle=str(e)))
                return
            if not rows:
                results.append(Adw.ActionRow(title="No matches", subtitle="Try a different search term."))
                return
            for r in rows:
                row = Adw.ActionRow(
                    title=str(r.get('title') or '(untitled)'),
                    subtitle="{} · {}".format(str(r.get('entity_type', '')).title(), str(r.get('body') or '')[:120]),
                )
                results.append(row)

        entry.connect("search-changed", run_search)
        dialog_present(dlg, self)

    def _logout(self):
        self.current_user = None
        self.main_box = None
        self.pages = {}
        self.stack = None
        # clear root stack children and show login
        child = self.root_stack.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.root_stack.remove(child)
            child = nxt
        self.root_stack.add_named(LoginPage(self, self._on_authed), "login")
        self.root_stack.set_visible_child_name("login")


class VesselKeeperModernApp(Adw.Application):
    def __init__(self):
        try:
            flags = Gio.ApplicationFlags.FLAGS_NONE
        except Exception:  # noqa: BLE001 - intentional application-boundary catch
            flags = Gio.ApplicationFlags(0)
        super().__init__(application_id="com.vesselkeeper.app.modern",
                         flags=flags)
        self.db = None
        self.config = None
        self.win = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        # actions
        act_quit = Gio.SimpleAction.new("quit", None)
        act_quit.connect("activate", lambda *_: self.quit())
        self.add_action(act_quit)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def _load_css(self):
        with contextlib.suppress(Exception):
            display = Gdk.Display.get_default()
            if not display:
                return
            css = b"""
            .card { border-radius: 12px; }
            .data-table { font-size: 0.95em; }
            .warning { color: @warning_color; }
            .error { color: @error_color; }
            """
            provider = Gtk.CssProvider()
            provider.load_from_data(css)
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        self._load_css()
        if not self.win:
            try:
                missing = [name for name in ("NavigationSplitView","ToolbarView","ToastOverlay","MessageDialog") if not hasattr(Adw, name)]
                if missing:
                    raise RuntimeError("Your libadwaita version is missing required widgets: {}. Please install libadwaita 1.4+ (1.5+ recommended).".format(", ".join(missing)))
                self.db = ThreadSafeDatabase(DATABASE_FILE)
                self.config = ConfigManager()
                self.win = MainWindow(self)
            except Exception as e:  # noqa: BLE001 - intentional application-boundary catch
                import traceback
                traceback.print_exc()
                with contextlib.suppress(Exception):
                    log = os.path.join(LOG_DIR, "gtk4_startup_error.log")
                    with open(log, "w", encoding="utf-8") as f:
                        traceback.print_exc(file=f)
                win = Adw.ApplicationWindow(application=self, title=APP_NAME)
                win.set_content(Adw.StatusPage(title="Startup Error", description=str(e), icon_name="dialog-error-symbolic"))
                win.present()
                return
        self.win.present()


def _configure_windows_app():
    """Windows 11 taskbar grouping and per-monitor DPI awareness."""
    if os.name != "nt":
        return
    with contextlib.suppress(Exception):
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "com.vesselkeeper.app.modern")
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001 - intentional application-boundary catch
        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetProcessDPIAware()


def main():
    _configure_windows_app()
    # Ensure data dirs exist
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    try:
        if hasattr(Adw, "init"):
            Adw.init()
        app = VesselKeeperModernApp()
        return app.run(sys.argv)
    except Exception:  # noqa: BLE001 - intentional application-boundary catch
        import traceback
        traceback.print_exc()
        with contextlib.suppress(Exception):
            log = os.path.join(LOG_DIR, "gtk4_startup_error.log")
            with open(log, "w", encoding="utf-8") as f:
                traceback.print_exc(file=f)
            print(f"Startup error written to: {log}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
