"""Export data to Excel workbooks, one sheet per kind of record.
Headers and status words follow the current UI language."""

from . import i18n
from .i18n import plain
from .i18n import t as ui_t
from .store import member_status
from .xlsx import write_xlsx


def t(key):
    return plain(ui_t(key))


def sessions_text(left):
    if left <= 0:
        return t("no_sessions_left")
    return t("sessions_left_one") if left == 1 else t("sessions_left_n") % left


def status_text(end_date, sessions_left=None):
    """'Active - 5 days left', plus the sessions left on a package."""
    code, days = member_status(end_date)
    if code == "none":
        return t("status_none")
    if code == "expired":
        return t("status_expired_one") if days == 1 else t("status_expired_ago") % days
    if code == "today":
        text = t("status_ends_today")
    else:
        text = t("status_active_one") if days == 1 else t("status_active_days") % days
    if sessions_left is not None:
        text = "%s - %s" % (text, sessions_text(sessions_left))
    return text


def _sessions_cell(sub):
    return "%d / %d" % (sub["used"], sub["sessions"]) if sub["sessions"] is not None else t("unlimited")


def _members_sheet(store):
    rows = [(m["number"], m["name"], m["phone"], m["emergency_phone"], m["birth_date"],
             m["notes"], m["end_date"] or "", status_text(m["end_date"], m["sessions_left"]),
             m["visits_30"], m["last_visit"] or "", m["balance"],
             t("yes") if m["archived"] else t("no"))
            for m in store.list_members(include_archived=True)]
    return (t("tab_members"), [
        (t("number"), "int", 7), (t("name"), "text", 24), (t("phone"), "text", 15),
        (t("emergency_phone"), "text", 15), (t("birth_date"), "text", 12),
        (t("notes"), "text", 24), (t("end_date"), "text", 12), (t("status"), "text", 30),
        (t("visits_30"), "int", 14), (t("last_visit"), "text", 12),
        (t("balance"), "money", 12), (t("archived"), "text", 10),
    ], rows)


def _payments_sheet(payments):
    kinds = _kinds()
    return (t("payments"), [
        (t("date"), "text", 12), (t("member"), "text", 24), (t("pay_for"), "text", 14),
        (t("amount"), "money", 12), (t("payment_note"), "text", 30),
    ], [(p["on_date"], p["member_name"], kinds.get(p["kind"], p["kind"]), p["amount"], p["note"])
        for p in payments])


def _expenses_sheet(expenses):
    return (t("expenses"), [
        (t("date"), "text", 12), (t("category"), "text", 22),
        (t("amount"), "money", 12), (t("payment_note"), "text", 30),
    ], [(e["on_date"], e["category"], e["amount"], e["note"]) for e in expenses])


def _sales_sheet(sales):
    return (t("sales"), [
        (t("date"), "text", 12), (t("product"), "text", 22), (t("qty"), "int", 9),
        (t("unit_price"), "money", 12), (t("total"), "money", 12),
        (t("cost"), "money", 12), (t("member"), "text", 24),
    ], [(s["on_date"], s["product_name"], s["qty"], s["unit_price"], s["total"],
         s["unit_cost"] * s["qty"] if s["unit_cost"] else None,
         s["member_name"] or t("walk_in"))
        for s in sales])


def _kinds():
    return {"sub": t("type_sub"), "sale": t("type_sale"), "other": t("type_other")}


def build_sheets(store):
    kinds = _kinds()
    return [
        _members_sheet(store),
        (t("tab_debts"), [
            (t("number"), "int", 7), (t("name"), "text", 24), (t("phone"), "text", 15),
            (t("balance"), "money", 12),
        ], [(r["number"], r["name"], r["phone"], r["balance"]) for r in store.debtors()]),
        (t("subscriptions"), [
            (t("member"), "text", 24), (t("plan"), "text", 18), (t("start"), "text", 12),
            (t("end_date"), "text", 12), (t("sessions"), "text", 12),
            (t("frozen"), "int", 9), (t("price"), "money", 12),
        ], [(s["member_name"], s["plan_name"], s["start_date"], s["end_date"],
             _sessions_cell(s), s["frozen_days"] or None, s["price"])
            for s in store.all_subscriptions()]),
        _payments_sheet(store.all_payments()),
        (t("charges"), [
            (t("date"), "text", 12), (t("member"), "text", 24), (t("type"), "text", 14),
            (t("description"), "text", 36), (t("amount"), "money", 12),
        ], [(c["on_date"], c["member_name"], kinds.get(c["kind"], c["kind"]),
             c["description"], c["amount"]) for c in store.all_charges()]),
        _sales_sheet(store.list_sales(limit=1000000)),
        (t("products"), [
            (t("name"), "text", 24), (t("price"), "money", 12), (t("cost"), "money", 12),
            (t("stock"), "int", 9),
        ], [(p["name"], p["price"], p["cost"] or None, p["stock"]) for p in store.list_products()]),
        (t("monthly_income"), [
            (t("month"), "text", 12), (t("amount"), "money", 14),
        ], store.monthly_income(120)),
        (t("tab_attendance"), [
            (t("date"), "text", 12), (t("time"), "text", 8), (t("member"), "text", 24),
        ], [(a["on_date"], a["checked_at"], a["member_name"])
            for a in store.all_attendance()]),
        _expenses_sheet(store.list_expenses()),
    ]


def summary_rows(report):
    """[(label, value)] for a period report, shared by the screen and Excel."""
    rows = [
        (t("income_subs"), report["income"]["sub"]),
        (t("income_equipment"), report["income"]["sale"]),
        (t("income_other"), report["income"]["other"]),
        (t("total_income"), report["income_total"]),
        (t("total_expenses"), report["expenses_total"]),
        (t("net"), report["net"]),
    ]
    if report["equipment_profit"]:
        rows.append((t("equipment_profit"), report["equipment_profit"]))
    return rows


def export_period(store, start, end, path):
    report = store.period_report(start, end)
    summary = [(t("from"), report["start"]), (t("to"), report["end"])]
    summary += summary_rows(report)
    summary += [(t("charged"), report["charged"]),
                (t("new_members"), report["new_members"]),
                (t("new_subscriptions"), report["subscriptions"]),
                (t("items_sold"), report["items_sold"]),
                (t("check_ins"), report["check_ins"])]
    summary += [("%s: %s" % (t("total_expenses"), cat), amount)
                for cat, amount in report["expenses_by_category"]]
    sheets = [
        # "int" keeps numbers as plain numbers and dates as text.
        (t("summary"), [(t("description"), "text", 34), (t("value"), "int", 16)],
         [(label, value) for label, value in summary]),
        _payments_sheet(store.list_payments(start, end)),
        _sales_sheet(store.list_sales(start, end, limit=1000000)),
        _expenses_sheet(store.list_expenses(start, end)),
    ]
    return write_xlsx(path, sheets, rtl=i18n.is_rtl())


def export_all(store, path):
    return write_xlsx(path, build_sheets(store), rtl=i18n.is_rtl())
