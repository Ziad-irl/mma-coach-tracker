"""Income & expenses: money in and out for any period, and the expense book."""

import datetime
import tkinter as tk
from tkinter import ttk

from ..i18n import t
from ..store import parse_date
from . import dialogs
from .app import Tab
from .visuals import GREEN, RED, BarChart
from .widgets import (Table, button, confirm, fmt_money, ordered, show_error, side_end,
                      side_start, toolbar)

PRESETS = ("period_month", "period_today", "period_week", "period_last_month",
           "period_year", "period_custom")


def preset_range(key, today=None):
    """(start, end) dates for a preset, or None for custom dates."""
    today = today or datetime.date.today()
    if key == "period_today":
        return today, today
    if key == "period_week":
        return today - datetime.timedelta(days=6), today
    if key == "period_month":
        return today.replace(day=1), today
    if key == "period_last_month":
        last = today.replace(day=1) - datetime.timedelta(days=1)
        return last.replace(day=1), last
    if key == "period_year":
        return today.replace(month=1, day=1), today
    return None


class MoneyTab(Tab):
    title_key = "tab_money"
    locked = True

    # (report key, card title)
    CARDS = (("income_total", "total_income"), ("expenses_total", "total_expenses"),
             ("net", "net"))
    DETAILS = (("sub", "income_subs"), ("sale", "income_equipment"), ("other", "income_other"),
               ("equipment_profit", "equipment_profit"), ("new_members", "new_members"),
               ("subscriptions", "new_subscriptions"), ("check_ins", "check_ins"))

    def build(self):
        bar = toolbar(self)
        ttk.Label(bar, text=t("period")).pack(side=side_start(), padx=2)
        self.preset = ttk.Combobox(bar, state="readonly", width=16,
                                   values=[t(k) for k in PRESETS])
        self.preset.current(0)
        self.preset.bind("<<ComboboxSelected>>", lambda e: self.apply_preset())
        self.preset.pack(side=side_start(), padx=2)
        self.start_var = tk.StringVar(self)
        self.end_var = tk.StringVar(self)
        for key, var in (("from", self.start_var), ("to", self.end_var)):
            ttk.Label(bar, text=t(key)).pack(side=side_start(), padx=(8, 2))
            entry = ttk.Entry(bar, textvariable=var, width=11, justify=tk.CENTER)
            entry.pack(side=side_start(), padx=2)
            entry.bind("<Return>", lambda e: self.show_custom())
        button(bar, "show", self.show_custom)
        button(bar, "export_period", self.export, side=side_end())

        cards = ttk.Frame(self)
        cards.pack(fill=tk.X, pady=(0, 6))
        self.card_labels = {}
        for col, (key, title) in enumerate(ordered(self.CARDS)):
            box = ttk.LabelFrame(cards, text=t(title), padding=4)
            box.grid(row=0, column=col, sticky="nsew", padx=3)
            cards.columnconfigure(col, weight=1)
            value = ttk.Label(box, text="-", style="Card.TLabel", anchor="center")
            value.pack(fill=tk.X)
            self.card_labels[key] = value

        details = ttk.Frame(self)
        details.pack(fill=tk.X, pady=(0, 6))
        self.detail_labels = {}
        for col, (key, title) in enumerate(ordered(self.DETAILS)):
            box = ttk.LabelFrame(details, text=t(title), padding=(4, 0))
            box.grid(row=0, column=col, sticky="nsew", padx=2)
            details.columnconfigure(col, weight=1)
            value = ttk.Label(box, text="-", anchor="center")
            value.pack(fill=tk.X)
            self.detail_labels[key] = value

        chart = ttk.LabelFrame(self, text=t("money_chart"), padding=4)
        chart.pack(fill=tk.X, pady=(0, 6))
        self.chart = BarChart(chart, height=110, colour=GREEN, colour2=RED, fmt=fmt_money,
                              label_every=5)
        self.chart.pack(fill=tk.BOTH, expand=True)

        tabs = ttk.Notebook(self)
        tabs.pack(fill=tk.BOTH, expand=True)
        exp = ttk.Frame(tabs, padding=6)
        pay = ttk.Frame(tabs, padding=6)
        sales = ttk.Frame(tabs, padding=6)
        for page, key in ordered([(exp, "expenses"), (pay, "payments"), (sales, "sales")]):
            tabs.add(page, text="  %s  " % t(key))
        tabs.select(exp)

        # expenses + totals per category
        ebar = toolbar(exp)
        button(ebar, "add_expense", self.add_expense)
        button(ebar, "edit", self.edit_expense)
        button(ebar, "delete", self.delete_expense, side=side_end())
        cats = ttk.Frame(exp)
        cats.pack(side=side_end(), fill=tk.Y, padx=(6, 0))
        self.categories = Table(cats, [
            ("category", "category", 160, "text"),
            ("amount", "amount", 90, "num"),
        ], height=5)
        self.categories.pack(fill=tk.BOTH, expand=True)
        self.expenses = Table(exp, [
            ("date", "date", 90, "text"),
            ("category", "category", 150, "text"),
            ("amount", "amount", 90, "num"),
            ("note", "payment_note", 220, "text"),
        ], height=5, on_open=lambda iid: self.edit_expense())
        self.expenses.pack(side=side_start(), fill=tk.BOTH, expand=True)

        pbar = toolbar(pay)
        button(pbar, "edit", self.edit_payment)
        button(pbar, "open", self.open_payment_member)
        button(pbar, "delete", self.delete_payment, side=side_end())
        self.payments = Table(pay, [
            ("date", "date", 90, "text"),
            ("member", "member", 190, "text"),
            ("kind", "pay_for", 110, "text"),
            ("amount", "amount", 90, "num"),
            ("note", "payment_note", 200, "text"),
        ], height=5, on_open=lambda iid: self.edit_payment())
        self.payments.pack(fill=tk.BOTH, expand=True)

        sbar = toolbar(sales)
        button(sbar, "edit", self.edit_sale)
        button(sbar, "undo_sale", self.undo_sale, side=side_end())
        self.sales = Table(sales, [
            ("date", "date", 90, "text"),
            ("product", "product", 170, "text"),
            ("qty", "qty", 60, "num"),
            ("total", "total", 90, "num"),
            ("profit", "profit", 90, "num"),
            ("member", "member", 180, "text"),
        ], height=5, on_open=lambda iid: self.edit_sale())
        self.sales.pack(fill=tk.BOTH, expand=True)

        self.apply_preset(refresh=False)

    # period ----------------------------------------------------------------

    def apply_preset(self, refresh=True):
        dates = preset_range(PRESETS[max(self.preset.current(), 0)])
        if dates is not None:
            self.start_var.set(dates[0].isoformat())
            self.end_var.set(dates[1].isoformat())
        if refresh:
            self.refresh()

    def show_custom(self):
        self.preset.current(PRESETS.index("period_custom"))
        self.refresh()

    def period(self):
        try:
            start, end = parse_date(self.start_var.get()), parse_date(self.end_var.get())
        except ValueError:
            show_error(self, "err_bad_date")
            return None
        if end < start:
            show_error(self, "err_end_before_start")
            return None
        return start, end

    def refresh(self):
        preset = PRESETS[max(self.preset.current(), 0)]
        if preset != "period_custom":  # keep "this month" current after midnight
            self.apply_preset(refresh=False)
        period = self.period()
        if period is None:
            return
        start, end = period
        report = self.store.period_report(start, end)
        cur = self.app.currency
        for key, _title in self.CARDS:
            value = report[key]
            style = "CardDebt.TLabel" if key == "expenses_total" or value < 0 else "Card.TLabel"
            self.card_labels[key].configure(text=fmt_money(value, cur), style=style)
        for key, _title in self.DETAILS:
            value = report["income"][key] if key in report["income"] else report[key]
            money_like = key in ("sub", "sale", "other", "equipment_profit")
            self.detail_labels[key].configure(text=fmt_money(value) if money_like else str(value))

        series = self.store.money_series(start, end)
        self.chart.label_every = max(1, len(series) // 8)
        self.chart.set_data(series)

        self.categories.set_rows(
            (i, {"category": cat, "amount": fmt_money(amount)}, "")
            for i, (cat, amount) in enumerate(report["expenses_by_category"]))
        self.expenses.set_rows(
            (e["id"], {"date": e["on_date"], "category": e["category"],
                       "amount": fmt_money(e["amount"]), "note": e["note"]}, "")
            for e in self.store.list_expenses(start, end))
        kinds = {"sub": t("type_sub"), "sale": t("type_sale"), "other": t("type_other")}
        self._payment_members = {}
        rows = []
        for p in self.store.list_payments(start, end):
            self._payment_members[str(p["id"])] = p["member_id"]
            rows.append((p["id"], {"date": p["on_date"],
                                   "member": "#%s  %s" % (p["number"], p["member_name"]),
                                   "kind": kinds.get(p["kind"], p["kind"]),
                                   "amount": fmt_money(p["amount"]), "note": p["note"]}, "ok"))
        self.payments.set_rows(rows)
        self.sales.set_rows(
            (s["id"], {"date": s["on_date"], "product": s["product_name"], "qty": s["qty"],
                       "total": fmt_money(s["total"]),
                       "profit": fmt_money((s["unit_price"] - s["unit_cost"]) * s["qty"])
                       if s["unit_cost"] else "",
                       "member": s["member_name"] or t("walk_in")}, "")
            for s in self.store.list_sales(start, end, limit=2000))

    def export(self):
        period = self.period()
        if period is not None:
            self.app.export_excel(self, period[0].isoformat(), period[1].isoformat())

    # actions -----------------------------------------------------------------

    def add_expense(self):
        self.app.run(self, dialogs.expense_form, self, self.store)

    def edit_expense(self):
        iid = self.expenses.require_selected()
        if iid is not None:
            self.app.run(self, dialogs.expense_form, self, self.store,
                         self.store.get_expense(int(iid)))

    def delete_expense(self):
        iid = self.expenses.require_selected()
        if iid is not None and confirm(self, "confirm_delete"):
            self.store.delete_expense(int(iid))
            self.app.data_changed()

    def edit_payment(self):
        iid = self.payments.require_selected()
        if iid is not None:
            self.app.run(self, dialogs.edit_payment_form, self, self.store, int(iid))

    def delete_payment(self):
        iid = self.payments.require_selected()
        if iid is not None and confirm(self, "confirm_delete"):
            self.store.delete_payment(int(iid))
            self.app.data_changed()

    def open_payment_member(self):
        iid = self.payments.require_selected()
        if iid is not None:
            self.app.open_member(self._payment_members[iid])

    def edit_sale(self):
        iid = self.sales.require_selected()
        if iid is not None:
            self.app.run(self, dialogs.edit_sale_form, self, self.store, int(iid))

    def undo_sale(self):
        iid = self.sales.require_selected()
        if iid is not None and confirm(self, "confirm_undo_sale"):
            self.store.delete_sale(int(iid))
            self.app.data_changed()
