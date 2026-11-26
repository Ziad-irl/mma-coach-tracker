"""Dialogs shared by several tabs. Each returns a truthy value if data changed."""

import datetime

from ..i18n import t, t_list
from ..store import ValidationError, money
from .widgets import FormDialog


def _today():
    return datetime.date.today().isoformat()


def _kind_choices():
    return [("other", t("type_other")), ("sub", t("type_sub")), ("sale", t("type_sale"))]


def _sessions_value(sessions):
    return str(sessions) if sessions else "0"


# ------------------------------------------------------------------ members

def member_form(parent, store, member=None):
    def submit(v):
        args = (v["name"], v["phone"], v["notes"], v["number"] or None,
                v["birth_date"], v["emergency"])
        if member is None:
            return store.add_member(*args)
        store.update_member(member["id"], *args)
        return member["id"]

    d = FormDialog(parent, t("edit_member" if member else "add_member"), submit)
    d.add_field("number", "member_number",
                str(member["number"] or "") if member else str(store.next_member_number()), "int")
    d.add_field("name", "name", member["name"] if member else "")
    d.add_field("phone", "phone", member["phone"] if member else "")
    d.add_field("emergency", "emergency_phone", member["emergency_phone"] if member else "")
    d.add_field("birth_date", "birth_date", member["birth_date"] if member else "", "optdate")
    d.add_field("notes", "notes", member["notes"] if member else "")
    return d.show()


# ------------------------------------------------------------ subscriptions

def subscribe_form(parent, store, member_id):
    plans = store.list_plans()
    if not plans:
        raise ValidationError("err_pick_plan")
    by_id = dict((p["id"], p) for p in plans)
    leftover = sum(p["sessions"] - p["used"] for p in store.open_packages(member_id))

    def submit(v):
        return store.subscribe(member_id, v["plan"], start_date=v["start"],
                               price=v["price"], paid_now=v["paid"], days=v["days"],
                               sessions=v["sessions"], carry_over=v.get("carry", False))

    def plan_label(p):
        text = "%s (%d %s" % (p["name"], p["days"], t("days"))
        if p["sessions"]:
            text += ", %d %s" % (p["sessions"], t("sessions"))
        return text + ")"

    d = FormDialog(parent, t("new_subscription"), submit)
    # Renewals usually repeat the last plan, so start with that one.
    previous = store.list_subscriptions(member_id)
    first = by_id.get(previous[0]["plan_id"], plans[0]) if previous else plans[0]
    d.add_field("plan", "plan", first["id"], "choice", [(p["id"], plan_label(p)) for p in plans])
    d.add_field("start", "start_date", store.next_start_date(member_id).isoformat(), "date")
    d.add_field("days", "days", str(first["days"]), "int")
    d.add_field("sessions", "sessions_field", _sessions_value(first["sessions"]), "int")
    d.add_field("price", "price", float(first["price"]), "money")
    d.add_field("paid", "paid_now", float(first["price"]), "money")
    if leftover > 0:
        d.add_field("carry", "", True, "check", label_text=t("carry_over") % leftover)

    def on_plan(_event):
        plan = by_id[d.choice_value("plan")]
        d.set_raw("days", str(plan["days"]))
        d.set_raw("sessions", _sessions_value(plan["sessions"]))
        d.set_raw("price", float(plan["price"]))
        d.set_raw("paid", float(plan["price"]))

    d.widgets["plan"].bind("<<ComboboxSelected>>", on_plan)
    return d.show()


def edit_subscription_form(parent, store, sub_id):
    sub = store.get_subscription(sub_id)
    if sub is None:
        return None

    def submit(v):
        store.update_subscription(sub_id, v["plan"], v["start"], v["end"], v["price"],
                                  v["sessions"])
        return True

    d = FormDialog(parent, t("edit_subscription"), submit)
    d.add_field("plan", "plan", sub["plan_name"])
    d.add_field("start", "start_date", sub["start_date"], "date")
    d.add_field("end", "end_date_field", sub["end_date"], "date")
    d.add_field("sessions", "sessions_field", _sessions_value(sub["sessions"]), "int")
    d.add_field("price", "price", float(sub["price"]), "money")
    return d.show()


def freeze_form(parent, store, member_id):
    holder = {}

    def submit(v):
        store.freeze(member_id, v["days"], v["from"])
        holder["days"] = v["days"]
        return True

    d = FormDialog(parent, t("freeze_title"), submit)
    d.add_field("days", "freeze_days", "7", "int")
    d.add_field("from", "freeze_from", _today(), "date")
    return holder.get("days") if d.show() else None


# ----------------------------------------------------------- payments, debts

def payment_form(parent, store, member_id):
    balance = store.member_balance(member_id)

    def submit(v):
        return store.add_payment(member_id, v["amount"], v["date"], v["note"], v["kind"])

    d = FormDialog(parent, t("record_payment"), submit)
    d.add_field("amount", "amount", float(max(balance, 0)) or "", "money")
    d.add_field("date", "date", _today(), "date")
    d.add_field("kind", "pay_for", "other", "choice", _kind_choices())
    d.add_field("note", "payment_note", "")
    return d.show()


def edit_payment_form(parent, store, payment_id):
    p = store.get_payment(payment_id)
    if p is None:
        return None

    def submit(v):
        store.update_payment(payment_id, v["amount"], v["date"], v["note"], v["kind"])
        return True

    d = FormDialog(parent, t("edit_payment"), submit)
    d.add_field("amount", "amount", float(p["amount"]), "money")
    d.add_field("date", "date", p["on_date"], "date")
    d.add_field("kind", "pay_for", p["kind"], "choice", _kind_choices())
    d.add_field("note", "payment_note", p["note"])
    return d.show()


def debt_form(parent, store, member_id):
    def submit(v):
        return store.add_charge(member_id, v["amount"], v["description"], v["date"])

    d = FormDialog(parent, t("add_debt"), submit)
    d.add_field("amount", "amount", "", "money")
    d.add_field("description", "description", "")
    d.add_field("date", "date", _today(), "date")
    return d.show()


def edit_debt_form(parent, store, charge_id):
    c = store.get_charge(charge_id)
    if c is None:
        return None

    def submit(v):
        store.update_charge(charge_id, v["amount"], v["description"], v["date"])
        return True

    d = FormDialog(parent, t("edit_debt"), submit)
    d.add_field("amount", "amount", float(c["amount"]), "money")
    d.add_field("description", "description", c["description"])
    d.add_field("date", "date", c["on_date"], "date")
    return d.show()


# ------------------------------------------------------------- equipment

def sell_form(parent, store, member_id=None, product_id=None):
    products = [p for p in store.list_products() if p["stock"] > 0]
    if not products:
        raise ValidationError("err_not_enough_stock")
    by_id = dict((p["id"], p) for p in products)
    members = [(None, t("walk_in"))] + [
        (m["id"], "#%s  %s" % (m["number"], m["name"])) for m in store.list_members()]

    def submit(v):
        return store.sell(v["product"], v["qty"], member_id=v["member"],
                          unit_price=v["price"], paid_now=v["paid"])

    d = FormDialog(parent, t("sell_title"), submit)
    start = by_id.get(product_id, products[0])
    d.add_field("product", "product", start["id"], "choice",
                [(p["id"], "%s  [%d]" % (p["name"], p["stock"])) for p in products])
    d.add_field("qty", "qty", "1", "int")
    d.add_field("price", "unit_price", float(start["price"]), "money")
    d.add_field("member", "member", member_id, "choice", members)
    d.add_field("paid", "paid_now", float(start["price"]), "money")

    def update_paid(*_):
        try:
            total = money(d.get_raw("price") or 0) * int(d.get_raw("qty") or 0)
        except ValueError:
            return
        d.set_raw("paid", float(total))

    def on_product(_event):
        d.set_raw("price", float(by_id[d.choice_value("product")]["price"]))

    d.widgets["product"].bind("<<ComboboxSelected>>", on_product)
    d.vars["qty"].trace_add("write", update_paid)
    d.vars["price"].trace_add("write", update_paid)
    return d.show()


def edit_sale_form(parent, store, sale_id):
    sale = store.get_sale(sale_id)
    if sale is None:
        return None

    def submit(v):
        store.update_sale(sale_id, v["qty"], v["price"], v["date"])
        return True

    d = FormDialog(parent, "%s: %s" % (t("edit_sale"), sale["product_name"]), submit)
    d.add_field("qty", "qty", str(sale["qty"]), "int")
    d.add_field("price", "unit_price", float(sale["unit_price"]), "money")
    d.add_field("date", "date", sale["on_date"], "date")
    return d.show()


def product_form(parent, store, product=None):
    def submit(v):
        if product is None:
            return store.add_product(v["name"], v["price"], v["stock"], v["cost"])
        store.update_product(product["id"], v["name"], v["price"], v["stock"], v["cost"])
        return product["id"]

    d = FormDialog(parent, t("edit_product" if product else "add_product"), submit)
    d.add_field("name", "name", product["name"] if product else "")
    d.add_field("price", "price", float(product["price"]) if product else "", "money")
    d.add_field("cost", "cost", float(product["cost"]) if product else "", "money")
    d.add_field("stock", "stock", str(product["stock"]) if product else "0", "int")
    return d.show()


def restock_form(parent, store, product_id):
    product = store.get_product(product_id)
    if product is None:
        return None
    category = t_list("expense_categories")[3]  # "Equipment stock"

    def submit(v):
        store.restock(product_id, v["qty"], v["cost"], v["expense"], category, v["date"])
        return True

    d = FormDialog(parent, "%s: %s" % (t("restock"), product["name"]), submit)
    d.add_field("qty", "qty", "", "int")
    d.add_field("cost", "cost", float(product["cost"]) if product["cost"] else "", "money")
    d.add_field("date", "date", _today(), "date")
    d.add_field("expense", "record_expense", True, "check")
    return d.show()


# ------------------------------------------------------------------ plans

def plan_form(parent, store, plan=None):
    def submit(v):
        if plan is None:
            return store.add_plan(v["name"], v["days"], v["price"], v["sessions"])
        store.update_plan(plan["id"], v["name"], v["days"], v["price"], v["sessions"])
        return plan["id"]

    d = FormDialog(parent, t("edit_plan" if plan else "add_plan"), submit)
    d.add_field("name", "name", plan["name"] if plan else "")
    d.add_field("days", "days", str(plan["days"]) if plan else "30", "int")
    d.add_field("sessions", "sessions_field",
                _sessions_value(plan["sessions"]) if plan else "0", "int")
    d.add_field("price", "price", float(plan["price"]) if plan else "", "money")
    return d.show()


# --------------------------------------------------------------- expenses

def expense_form(parent, store, expense=None):
    categories = list(store.expense_categories())
    for name in t_list("expense_categories"):
        if name not in categories:
            categories.append(name)

    def submit(v):
        if expense is None:
            return store.add_expense(v["date"], v["category"], v["amount"], v["note"])
        store.update_expense(expense["id"], v["date"], v["category"], v["amount"], v["note"])
        return expense["id"]

    d = FormDialog(parent, t("edit_expense" if expense else "add_expense"), submit)
    d.add_field("amount", "amount", float(expense["amount"]) if expense else "", "money")
    d.add_field("category", "category", expense["category"] if expense else "", "combo",
                categories)
    d.add_field("date", "date", expense["on_date"] if expense else _today(), "date")
    d.add_field("note", "payment_note", expense["note"] if expense else "")
    return d.show()
