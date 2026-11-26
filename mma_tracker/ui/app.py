"""Main window. Switching language rebuilds every widget from scratch."""

import datetime
import hashlib
import os
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from tkinter import font as tkfont
from tkinter import ttk

from .. import brand, export, i18n
from ..i18n import bidi, plain, t
from ..store import ValidationError, member_status
from .widgets import confirm_danger, fmt_money, label, ordered, show_error, show_info

# Base font size, table row height and headline size per text-size setting.
TEXT_SIZES = {"normal": (10, 24, 16), "large": (12, 30, 19)}


def pin_hash(pin, salt):
    return hashlib.sha256((salt + ":" + pin).encode("utf-8")).hexdigest()


class Tab(ttk.Frame):
    title_key = ""
    locked = False  # needs the PIN (if one is set) to open

    def __init__(self, master, app):
        ttk.Frame.__init__(self, master, padding=8)
        self.app = app
        self.store = app.store
        self.build()

    def build(self):
        raise NotImplementedError

    def refresh(self):
        pass


class App(object):
    def __init__(self, root, store, demo=False):
        self.root = root
        self.store = store
        self.demo = demo  # sample data in data/demo.db, never the real database
        self.member_windows = {}
        self.unlocked = False
        self._last_tab = None
        root.minsize(760, 520)
        root.geometry("1000x660")
        self.brand = brand.load()
        if self.brand.icon:
            try:
                # default= also applies the icon to every dialog and window.
                root.iconbitmap(default=self.brand.icon)
            except tk.TclError:
                pass
        i18n.set_language(store.get_setting("language", "en"))
        self._bind_keys()
        self.build()

    @property
    def currency(self):
        return self.store.get_setting("currency", "")

    def _setup_style(self):
        # Tahoma has good Arabic glyphs on every Windows version since XP.
        family = "Tahoma" if i18n.is_rtl() else "Segoe UI"
        size, row, big = TEXT_SIZES.get(self.store.get_setting("text_size"), TEXT_SIZES["normal"])
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(name).configure(family=family, size=size)
        style = ttk.Style(self.root)
        style.configure("Treeview", rowheight=row)
        style.configure("Treeview.Heading", font=(family, size, "bold"))
        style.configure("TButton", padding=(8, 3))
        style.configure("Big.TLabel", font=(family, big, "bold"))
        style.configure("Title.TLabel", font=(family, size + 2, "bold"))
        style.configure("Hint.TLabel", foreground="#666666")
        style.configure("Debt.TLabel", foreground="#b00020")
        style.configure("BigDebt.TLabel", font=(family, big, "bold"), foreground="#b00020")
        style.configure("Card.TLabel", font=(family, big - 2, "bold"))
        style.configure("CardDebt.TLabel", font=(family, big - 2, "bold"), foreground="#b00020")
        style.configure("Danger.TButton", foreground="#b00020")

        # Tk 8.6.9 (bundled with Python 3.8.10) ignores Treeview tag colours
        # unless these default state maps are removed.
        def fixed_map(option):
            return [e for e in style.map("Treeview", query_opt=option)
                    if e[:2] != ("!disabled", "!selected")]
        style.map("Treeview", foreground=fixed_map("foreground"),
                  background=fixed_map("background"))

    def _bind_keys(self):
        self.root.bind("<F5>", lambda e: self.refresh_current())
        self.root.bind("<F2>", lambda e: self.show_check_in())
        for key in ("<Control-f>", "<Control-F>"):
            self.root.bind(key, lambda e: self.show_members(focus_search=True))
        for key in ("<Control-n>", "<Control-N>"):
            self.root.bind(key, lambda e: self.members_tab().add())

    def build(self):
        from .attendance import AttendanceTab
        from .dashboard import DashboardTab
        from .debts import DebtsTab
        from .equipment import EquipmentTab
        from .members import MembersTab
        from .money import MoneyTab
        from .settings import SettingsTab
        tab_classes = [DashboardTab, AttendanceTab, MembersTab, EquipmentTab, DebtsTab,
                       MoneyTab, SettingsTab]

        for child in self.root.winfo_children():
            child.destroy()
        self.member_windows = {}
        title = (bidi("%s - %s" % (self.brand.name, t("app_title")))
                 if self.brand.name else t("app_title"))
        if self.demo:
            title = bidi("[%s] %s" % (t("demo"), title))
        self.root.title(title)
        self._setup_style()

        if self.demo:
            tk.Label(self.root, text=t("demo_banner"), bg="#ef6c00", fg="white",
                     font=("Tahoma" if i18n.is_rtl() else "Segoe UI", 10, "bold"),
                     pady=4).pack(side=tk.TOP, fill=tk.X)
        hint = label(self.root, t("hint_main"), style="Hint.TLabel", padding=(8, 0, 8, 4))
        hint.pack(side=tk.BOTTOM, fill=tk.X)
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=6, pady=(6, 2))
        self.tabs = [cls(self.notebook, self) for cls in tab_classes]
        for tab in ordered(self.tabs):
            self.notebook.add(tab, text="  %s  " % t(tab.title_key))
        self.notebook.bind("<<NotebookTabChanged>>", lambda e: self._tab_changed())
        self._last_tab = self.tabs[0]
        self.notebook.select(self.tabs[0])
        self.refresh_current()

    def _tab_changed(self):
        tab = self.current_tab()
        if tab.locked and not self.require_pin(self.root):
            # Go back where we came from; that tab needs no PIN.
            self.root.after_idle(self.notebook.select, self._last_tab or self.tabs[0])
            return
        self._last_tab = tab
        tab.refresh()

    # PIN -------------------------------------------------------------------

    def has_pin(self):
        return bool(self.store.get_setting("pin_hash"))

    def require_pin(self, parent):
        """True if no PIN is set, it was already entered, or it is entered now."""
        if self.unlocked or not self.has_pin():
            return True
        pin = simpledialog.askstring(t("security"), t("enter_pin"), show="*", parent=parent)
        if pin is None:
            return False
        if pin_hash(pin, self.store.get_setting("pin_salt", "")) != self.store.get_setting("pin_hash"):
            show_error(parent, "wrong_pin")
            return False
        self.unlocked = True
        return True

    def set_pin(self, pin):
        if pin is None:
            self.store.set_setting("pin_hash", "")
            return
        if len(pin) < 4:
            raise ValidationError("err_pin_short")
        salt = os.urandom(8).hex()
        self.store.set_setting("pin_salt", salt)
        self.store.set_setting("pin_hash", pin_hash(pin, salt))
        self.unlocked = True

    def lock(self):
        self.unlocked = False
        self.notebook.select(self.tabs[0])

    def current_tab(self):
        return self.root.nametowidget(self.notebook.select())

    def refresh_current(self):
        self.current_tab().refresh()

    def data_changed(self):
        """Refresh the visible tab and any open member windows."""
        self.refresh_current()
        for win in list(self.member_windows.values()):
            win.refresh()

    def run(self, parent, func, *args, **kwargs):
        """Call func; show ValidationError messages; refresh if data changed."""
        try:
            changed = func(*args, **kwargs)
        except ValidationError as e:
            show_error(parent, str(e))
            return None
        if changed:
            self.data_changed()
        return changed

    def set_language(self, code):
        self.store.set_setting("language", code)
        i18n.set_language(code)
        self.build()

    def set_text_size(self, size):
        self.store.set_setting("text_size", size)
        self.build()

    # navigation ----------------------------------------------------------------

    def tab_of(self, cls_name):
        for tab in self.tabs:
            if type(tab).__name__ == cls_name:
                return tab

    def members_tab(self):
        tab = self.tab_of("MembersTab")
        self.notebook.select(tab)
        return tab

    def show_members(self, status=None, focus_search=False):
        tab = self.members_tab()
        if status is not None:
            tab.set_filter(status)
        if focus_search:
            tab.search_entry.focus_set()
            tab.search_entry.select_range(0, tk.END)

    def show_tab(self, cls_name):
        self.notebook.select(self.tab_of(cls_name))

    def show_check_in(self):
        self.show_tab("AttendanceTab")
        self.tab_of("AttendanceTab").focus()

    def open_member(self, member_id):
        from .members import MemberWindow
        win = self.member_windows.get(member_id)
        if win is None or not win.winfo_exists():
            win = MemberWindow(self, member_id)
            self.member_windows[member_id] = win
        win.deiconify()
        win.lift()
        win.focus_set()

    # shared actions --------------------------------------------------------------

    def delete_member(self, parent, member_id):
        member = self.store.get_member(member_id)
        if member is None or not self.require_pin(parent):
            return False
        if not confirm_danger(parent, t("confirm_delete_member") % member["name"]):
            return False
        win = self.member_windows.pop(member_id, None)
        if win is not None:
            win.destroy()
        self.store.delete_member(member_id)
        self.data_changed()
        return True

    def reminder_message(self, member_id):
        """Text for WhatsApp: status, sessions and what they owe."""
        member = self.store.get_member(member_id)
        end = self.store.member_end_date(member_id)
        lines = [t("msg_hello") % member["name"]]
        if member_status(end)[0] != "none":
            status = export.status_text(end, self.store.member_sessions_left(member_id))
            lines.append(t("msg_status") % status)
        balance = self.store.member_balance(member_id)
        if balance > 0:
            lines.append(t("msg_owes") % fmt_money(balance, self.currency))
        closing = t("msg_thanks")
        if self.brand.name:
            closing = "%s\n%s" % (closing, self.brand.name)
        lines.append(closing)
        return "\n".join(plain(line) for line in lines)

    def copy_message(self, parent, member_id):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.reminder_message(member_id))
        show_info(parent, t("message_copied"))

    def export_excel(self, parent, start=None, end=None):
        """Everything, or with start/end just that period's money."""
        name = "MMA-%s.xlsx" % datetime.date.today().isoformat()
        if start is not None:
            name = "MMA-%s_%s.xlsx" % (start, end)
        path = filedialog.asksaveasfilename(
            parent=parent, defaultextension=".xlsx", initialfile=name,
            filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        try:
            if start is not None:
                export.export_period(self.store, start, end, path)
            else:
                export.export_all(self.store, path)
        except (IOError, OSError) as e:  # e.g. the file is open in Excel
            messagebox.showerror(t("error"), str(e), parent=parent)
            return
        if messagebox.askyesno(t("app_title"), t("export_done") % path + "\n\n" + t("open_file_now"),
                               parent=parent):
            try:
                os.startfile(path)
            except OSError:
                show_info(parent, t("export_done") % path)
