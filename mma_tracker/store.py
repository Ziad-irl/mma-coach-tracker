"""Business logic on top of the SQLite database.

Money model: every amount a member owes is a row in `charges`
(subscription, equipment bought on credit, or a manual debt) and every
amount they hand over is a row in `payments`. Balance = charges - payments.
Walk-in cash sales have no member and are paid in full on the spot.
"""

import datetime

from . import db


def today():
    return datetime.date.today()


def now():
    return datetime.datetime.now()


def parse_date(value):
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value).strip())


def money(value):
    return round(float(value or 0), 2)


def member_status(end_date):
    """("none", None), ("expired", days_ago), ("today", 0) or ("active", days_left)."""
    if not end_date:
        return "none", None
    left = (parse_date(end_date) - today()).days
    if left < 0:
        return "expired", -left
    if left == 0:
        return "today", 0
    return "active", left


# Sessions left on a member's running packages (correlated on m.id, takes
# today twice). NULL when an unlimited subscription is running or there
# is no package at all.
SESSIONS_LEFT_SQL = """
    (SELECT CASE WHEN SUM(s.sessions IS NULL AND s.start_date <= ?) > 0 THEN NULL
                 ELSE SUM(s.sessions - s.used) END
       FROM subscriptions s
      WHERE s.member_id = m.id AND s.active_until >= ?)"""


def optional_int(value):
    """'' / None / 0 -> None (unlimited), otherwise a positive int."""
    if value in (None, ""):
        return None
    value = int(value)
    if value < 0:
        raise ValidationError("err_amount_negative")
    return value or None


class ValidationError(ValueError):
    """Raised for bad user input; the message is an i18n key."""


class Store(object):
    def __init__(self, path=None):
        self.path = path or db.default_db_path()
        self.conn = db.connect(self.path)

    def close(self):
        self.conn.close()

    # ---------------------------------------------------------------- settings

    def get_setting(self, key, default=None):
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                (key, str(value)),
            )

    # ----------------------------------------------------------------- members

    def next_member_number(self):
        row = self.conn.execute("SELECT MAX(number) FROM members").fetchone()
        return (row[0] or 0) + 1

    def _check_member(self, name, number, birth_date, member_id=None):
        name = (name or "").strip()
        if not name:
            raise ValidationError("err_name_required")
        if number in (None, ""):
            number = self.next_member_number()
        try:
            number = int(number)
        except (TypeError, ValueError):
            raise ValidationError("err_bad_number")
        if number <= 0:
            raise ValidationError("err_number_positive")
        taken = self.conn.execute(
            "SELECT id FROM members WHERE number = ? AND id IS NOT ?",
            (number, member_id)).fetchone()
        if taken:
            raise ValidationError("err_number_taken")
        birth_date = birth_date or ""
        if birth_date:
            try:
                birth_date = parse_date(birth_date).isoformat()
            except ValueError:
                raise ValidationError("err_bad_date")
        return name, number, birth_date

    def add_member(self, name, phone="", notes="", number=None, birth_date="",
                   emergency_phone=""):
        name, number, birth_date = self._check_member(name, number, birth_date)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO members(name, phone, notes, created_on, number, "
                "birth_date, emergency_phone) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, phone.strip(), notes.strip(), today().isoformat(), number,
                 birth_date, (emergency_phone or "").strip()),
            )
        return cur.lastrowid

    def update_member(self, member_id, name, phone="", notes="", number=None,
                      birth_date="", emergency_phone=""):
        if number is None:
            number = self.get_member(member_id)["number"]
        name, number, birth_date = self._check_member(name, number, birth_date, member_id)
        with self.conn:
            self.conn.execute(
                "UPDATE members SET name = ?, phone = ?, notes = ?, number = ?, "
                "birth_date = ?, emergency_phone = ? WHERE id = ?",
                (name, phone.strip(), notes.strip(), number, birth_date,
                 (emergency_phone or "").strip(), member_id),
            )

    def find_member_by_number(self, number):
        return self.conn.execute(
            "SELECT * FROM members WHERE number = ?", (number,)).fetchone()

    def set_member_archived(self, member_id, archived):
        with self.conn:
            self.conn.execute(
                "UPDATE members SET archived = ? WHERE id = ?",
                (1 if archived else 0, member_id),
            )

    def delete_member(self, member_id):
        """Permanently remove a member and everything linked to them:
        subscriptions, charges, payments and their equipment sales.
        Stock is not returned - the items really left the gym."""
        with self.conn:
            self.conn.execute("DELETE FROM subscriptions WHERE member_id = ?", (member_id,))
            self.conn.execute("DELETE FROM sales WHERE member_id = ?", (member_id,))
            self.conn.execute("DELETE FROM charges WHERE member_id = ?", (member_id,))
            self.conn.execute("DELETE FROM payments WHERE member_id = ?", (member_id,))
            self.conn.execute("DELETE FROM attendance WHERE member_id = ?", (member_id,))
            self.conn.execute("DELETE FROM members WHERE id = ?", (member_id,))

    def get_member(self, member_id):
        return self.conn.execute(
            "SELECT * FROM members WHERE id = ?", (member_id,)
        ).fetchone()

    def list_members(self, search="", include_archived=False):
        """Members with their latest subscription end date, balance,
        visits in the last 30 days and last visit date."""
        sql = """
            SELECT m.id, m.number, m.name, m.phone, m.notes, m.archived,
                   m.birth_date, m.emergency_phone,
                   (SELECT COUNT(*) FROM attendance a
                     WHERE a.member_id = m.id AND a.on_date > ?) AS visits_30,
                   (SELECT MAX(on_date) FROM attendance a
                     WHERE a.member_id = m.id) AS last_visit,
                   (SELECT MAX(active_until) FROM subscriptions s
                     WHERE s.member_id = m.id) AS end_date,
                   %s AS sessions_left,
                   ROUND(
                     IFNULL((SELECT SUM(amount) FROM charges c
                              WHERE c.member_id = m.id), 0)
                   - IFNULL((SELECT SUM(amount) FROM payments p
                              WHERE p.member_id = m.id), 0), 2) AS balance
              FROM members m
             WHERE 1 = 1
        """ % SESSIONS_LEFT_SQL
        t = today().isoformat()
        args = [(today() - datetime.timedelta(days=30)).isoformat(), t, t]
        if not include_archived:
            sql += " AND m.archived = 0"
        search = (search or "").strip()
        order = "m.name COLLATE NOCASE"
        if search:
            like = "%" + search + "%"
            if search.isdigit():
                # A member number finds that member first.
                sql += " AND (m.number = ? OR m.name LIKE ? OR m.phone LIKE ?)"
                args += [int(search), like, like]
                order = "m.number = %d DESC, %s" % (int(search), order)
            else:
                sql += " AND (m.name LIKE ? OR m.phone LIKE ?)"
                args += [like, like]
        sql += " ORDER BY " + order
        return self.conn.execute(sql, args).fetchall()

    def member_sessions_left(self, member_id):
        """Sessions left on running packages, or None for unlimited / none."""
        t = today().isoformat()
        return self.conn.execute(
            "SELECT %s FROM members m WHERE m.id = ?" % SESSIONS_LEFT_SQL,
            (t, t, member_id)).fetchone()[0]

    def member_balance(self, member_id):
        row = self.conn.execute(
            """SELECT
                 IFNULL((SELECT SUM(amount) FROM charges  WHERE member_id = ?), 0)
               - IFNULL((SELECT SUM(amount) FROM payments WHERE member_id = ?), 0)
            """,
            (member_id, member_id),
        ).fetchone()
        return money(row[0])

    def member_end_date(self, member_id):
        """Last day the member can train: the latest end date, or the day the
        last session of a used-up package was taken."""
        row = self.conn.execute(
            "SELECT MAX(active_until) FROM subscriptions WHERE member_id = ?",
            (member_id,),
        ).fetchone()
        return parse_date(row[0]) if row[0] else None

    def member_history(self, member_id):
        """Charges and payments for one member, newest first."""
        return self.conn.execute(
            """SELECT 'charge' AS type, id, on_date, description, amount, kind
                 FROM charges WHERE member_id = ?
               UNION ALL
               SELECT 'payment' AS type, id, on_date, note AS description, amount, kind
                 FROM payments WHERE member_id = ?
               ORDER BY on_date DESC, id DESC""",
            (member_id, member_id),
        ).fetchall()

    # ------------------------------------------------------------------- plans

    @staticmethod
    def _check_plan(name, days, price, sessions):
        name = (name or "").strip()
        days = int(days)
        if not name:
            raise ValidationError("err_name_required")
        if days <= 0:
            raise ValidationError("err_days_positive")
        if money(price) < 0:
            raise ValidationError("err_amount_negative")
        return name, days, money(price), optional_int(sessions)

    def add_plan(self, name, days, price, sessions=None):
        """sessions: number of visits included, or None for unlimited."""
        values = self._check_plan(name, days, price, sessions)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO plans(name, days, price, sessions) VALUES (?, ?, ?, ?)",
                values,
            )
        return cur.lastrowid

    def update_plan(self, plan_id, name, days, price, sessions=None):
        values = self._check_plan(name, days, price, sessions)
        with self.conn:
            self.conn.execute(
                "UPDATE plans SET name = ?, days = ?, price = ?, sessions = ? WHERE id = ?",
                values + (plan_id,),
            )

    def archive_plan(self, plan_id):
        with self.conn:
            self.conn.execute("UPDATE plans SET archived = 1 WHERE id = ?", (plan_id,))

    def list_plans(self):
        return self.conn.execute(
            "SELECT * FROM plans WHERE archived = 0 "
            "ORDER BY sessions IS NOT NULL, days, sessions, name"
        ).fetchall()

    def get_plan(self, plan_id):
        return self.conn.execute(
            "SELECT * FROM plans WHERE id = ?", (plan_id,)
        ).fetchone()

    # ----------------------------------------------------------- subscriptions

    def next_start_date(self, member_id):
        """Renewals continue from the end of a running time-based
        subscription. Session packages start straight away: visits are
        always taken from the oldest package that still has sessions."""
        row = self.conn.execute(
            "SELECT MAX(active_until) FROM subscriptions "
            "WHERE member_id = ? AND sessions IS NULL", (member_id,)).fetchone()
        if row[0] and parse_date(row[0]) >= today():
            return parse_date(row[0]) + datetime.timedelta(days=1)
        return today()

    def open_packages(self, member_id):
        """Running session packages that still have sessions left."""
        return self.conn.execute(
            "SELECT * FROM subscriptions WHERE member_id = ? AND sessions IS NOT NULL "
            "AND used < sessions AND active_until >= ? ORDER BY start_date, id",
            (member_id, today().isoformat())).fetchall()

    def package_for_day(self, member_id, day=None):
        """The session package a visit on `day` counts against (the oldest
        subscription covering that day that still had room), or None when
        it falls under an unlimited subscription or none at all."""
        day = parse_date(day or today()).isoformat()
        row = self.conn.execute(
            "SELECT * FROM subscriptions WHERE member_id = ? AND start_date <= ? "
            "AND end_date >= ? AND active_until >= ? ORDER BY start_date, id LIMIT 1",
            (member_id, day, day, day)).fetchone()
        return row if row is not None and row["sessions"] is not None else None

    def package_used_up(self, member_id):
        """True when the latest subscription is a package with no sessions left."""
        row = self.conn.execute(
            "SELECT sessions, used FROM subscriptions WHERE member_id = ? "
            "ORDER BY start_date DESC, id DESC LIMIT 1", (member_id,)).fetchone()
        return row is not None and row["sessions"] is not None and row["used"] >= row["sessions"]

    def subscribe(self, member_id, plan_id, start_date=None, price=None,
                  paid_now=0, days=None, sessions="plan", carry_over=False):
        """sessions: "plan" uses the plan's count, None/0 = unlimited.
        carry_over moves unused sessions of running packages into this one."""
        plan = self.get_plan(plan_id)
        if plan is None:
            raise ValidationError("err_pick_plan")
        start = parse_date(start_date) if start_date else self.next_start_date(member_id)
        days = int(days if days is not None else plan["days"])
        if days <= 0:
            raise ValidationError("err_days_positive")
        sessions = optional_int(plan["sessions"] if sessions == "plan" else sessions)
        price = money(plan["price"] if price is None else price)
        paid_now = money(paid_now)
        if price < 0 or paid_now < 0:
            raise ValidationError("err_amount_negative")
        end = start + datetime.timedelta(days=days - 1)
        desc = "%s (%s - %s)" % (plan["name"], start.isoformat(), end.isoformat())
        with self.conn:
            if carry_over and sessions is not None:
                for old in self.open_packages(member_id):
                    sessions += old["sessions"] - old["used"]
                    # Close the old package at what it has used so far.
                    self.conn.execute("UPDATE subscriptions SET sessions = used WHERE id = ?",
                                      (old["id"],))
            charge_id = self.conn.execute(
                "INSERT INTO charges(member_id, kind, description, amount, on_date) "
                "VALUES (?, 'sub', ?, ?, ?)",
                (member_id, desc, price, today().isoformat()),
            ).lastrowid
            sub_id = self.conn.execute(
                "INSERT INTO subscriptions(member_id, plan_id, plan_name, "
                "start_date, end_date, price, charge_id, sessions, active_until) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (member_id, plan_id, plan["name"], start.isoformat(),
                 end.isoformat(), price, charge_id, sessions, end.isoformat()),
            ).lastrowid
            if paid_now > 0:
                self._insert_payment(member_id, paid_now, today(), plan["name"], "sub")
            self._recalc(member_id)
        return sub_id

    def get_subscription(self, sub_id):
        return self.conn.execute(
            "SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()

    def list_subscriptions(self, member_id):
        return self.conn.execute(
            "SELECT * FROM subscriptions WHERE member_id = ? "
            "ORDER BY start_date DESC, id DESC",
            (member_id,),
        ).fetchall()

    def update_subscription(self, sub_id, plan_name, start_date, end_date, price,
                            sessions=None):
        """Correct a subscription. The linked charge follows the new price."""
        sub = self.get_subscription(sub_id)
        if sub is None:
            return
        plan_name = (plan_name or "").strip()
        if not plan_name:
            raise ValidationError("err_name_required")
        start, end = parse_date(start_date), parse_date(end_date)
        if end < start:
            raise ValidationError("err_end_before_start")
        price = money(price)
        if price < 0:
            raise ValidationError("err_amount_negative")
        sessions = optional_int(sessions)
        desc = "%s (%s - %s)" % (plan_name, start.isoformat(), end.isoformat())
        with self.conn:
            self.conn.execute(
                "UPDATE subscriptions SET plan_name = ?, start_date = ?, end_date = ?, "
                "price = ?, sessions = ? WHERE id = ?",
                (plan_name, start.isoformat(), end.isoformat(), price, sessions, sub_id))
            if sub["charge_id"]:
                self.conn.execute(
                    "UPDATE charges SET description = ?, amount = ? WHERE id = ?",
                    (desc, price, sub["charge_id"]))
            self._recalc(sub["member_id"])

    def delete_subscription(self, sub_id):
        row = self.get_subscription(sub_id)
        if row is None:
            return
        with self.conn:
            self.conn.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
            if row["charge_id"]:
                self.conn.execute("DELETE FROM charges WHERE id = ?", (row["charge_id"],))
            self._recalc(row["member_id"])

    def freeze(self, member_id, days, from_date=None):
        """Pause a member (injury, travel): every subscription still running
        on from_date ends `days` later, and later ones move along with it.
        Returns how many subscriptions changed."""
        days = int(days)
        if days <= 0:
            raise ValidationError("err_days_positive")
        start = parse_date(from_date or today()).isoformat()
        shift = "date(%s, '+%d days')"
        subs = self.conn.execute(
            "SELECT id FROM subscriptions WHERE member_id = ? AND end_date >= ?",
            (member_id, start)).fetchall()
        if not subs:
            raise ValidationError("err_nothing_to_freeze")
        with self.conn:
            self.conn.execute(
                ("UPDATE subscriptions SET frozen_days = frozen_days + ? "
                 "WHERE member_id = ? AND start_date <= ? AND end_date >= ?"),
                (days, member_id, start, start))
            self.conn.execute(
                ("UPDATE subscriptions SET start_date = " + shift % ("start_date", days) +
                 " WHERE member_id = ? AND start_date > ?"), (member_id, start))
            self.conn.execute(
                ("UPDATE subscriptions SET end_date = " + shift % ("end_date", days) +
                 " WHERE member_id = ? AND end_date >= ?"), (member_id, start))
            self._recalc(member_id)
        return len(subs)

    def _recalc(self, member_id):
        """Give each visit to the oldest subscription that covers its day
        and still has sessions, then store how many each one used and the
        last day it is valid. Called after anything that changes
        subscriptions or attendance (inside the caller's transaction)."""
        subs = [dict(r) for r in self.conn.execute(
            "SELECT id, start_date, end_date, sessions FROM subscriptions "
            "WHERE member_id = ? ORDER BY start_date, id", (member_id,))]
        if not subs:
            return
        for s in subs:
            s["used"], s["last"] = 0, None
        for (day,) in self.conn.execute(
                "SELECT on_date FROM attendance WHERE member_id = ? ORDER BY on_date",
                (member_id,)):
            for s in subs:
                if (s["start_date"] <= day <= s["end_date"]
                        and (s["sessions"] is None or s["used"] < s["sessions"])):
                    s["used"] += 1
                    s["last"] = day
                    break
        rows = []
        for s in subs:
            until = s["end_date"]
            if s["sessions"] is not None and s["used"] >= s["sessions"]:
                # Used up: valid until the day of the last session.
                until = s["last"] or (parse_date(s["start_date"])
                                      - datetime.timedelta(days=1)).isoformat()
            rows.append((s["used"], until, s["id"]))
        self.conn.executemany(
            "UPDATE subscriptions SET used = ?, active_until = ? WHERE id = ?", rows)

    def recalc_all(self):
        with self.conn:
            for (member_id,) in self.conn.execute(
                    "SELECT DISTINCT member_id FROM subscriptions").fetchall():
                self._recalc(member_id)

    def expiring(self, within_days=7):
        """Active members whose latest subscription ends within N days,
        plus members whose subscription has already ended."""
        limit = (today() + datetime.timedelta(days=within_days)).isoformat()
        t = today().isoformat()
        return self.conn.execute(
            """SELECT * FROM (
                 SELECT m.id, m.number, m.name, m.phone,
                        MAX(s.active_until) AS end_date, %s AS sessions_left
                   FROM members m JOIN subscriptions s ON s.member_id = m.id
                  WHERE m.archived = 0
                  GROUP BY m.id)
                WHERE end_date <= ? OR sessions_left <= 2
                ORDER BY end_date""" % SESSIONS_LEFT_SQL,
            (t, t, limit),
        ).fetchall()

    # ---------------------------------------------------------------- payments

    def _insert_payment(self, member_id, amount, on_date, note, kind="other"):
        return self.conn.execute(
            "INSERT INTO payments(member_id, amount, on_date, note, kind) "
            "VALUES (?, ?, ?, ?, ?)",
            (member_id, money(amount), parse_date(on_date).isoformat(), note.strip(), kind),
        ).lastrowid

    def add_payment(self, member_id, amount, on_date=None, note="", kind="other"):
        """kind says what the money was for in reports: 'sub', 'sale' or
        'other' (paying off what they owe)."""
        if money(amount) <= 0:
            raise ValidationError("err_amount_positive")
        with self.conn:
            return self._insert_payment(member_id, amount, on_date or today(), note, kind)

    def get_payment(self, payment_id):
        return self.conn.execute(
            "SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()

    def update_payment(self, payment_id, amount, on_date, note="", kind=None):
        if money(amount) <= 0:
            raise ValidationError("err_amount_positive")
        sql = "UPDATE payments SET amount = ?, on_date = ?, note = ?"
        args = [money(amount), parse_date(on_date).isoformat(), (note or "").strip()]
        if kind:
            sql += ", kind = ?"
            args.append(kind)
        with self.conn:
            self.conn.execute(sql + " WHERE id = ?", args + [payment_id])

    def delete_payment(self, payment_id):
        with self.conn:
            self.conn.execute("DELETE FROM payments WHERE id = ?", (payment_id,))

    def list_payments(self, start, end):
        return self.conn.execute(
            "SELECT p.*, m.name AS member_name, m.number FROM payments p "
            "JOIN members m ON m.id = p.member_id WHERE p.on_date BETWEEN ? AND ? "
            "ORDER BY p.on_date DESC, p.id DESC",
            (parse_date(start).isoformat(), parse_date(end).isoformat())).fetchall()

    def add_charge(self, member_id, amount, description, on_date=None):
        """A manual debt, e.g. 'borrowed 100' or an old balance."""
        if money(amount) <= 0:
            raise ValidationError("err_amount_positive")
        description = (description or "").strip()
        if not description:
            raise ValidationError("err_description_required")
        with self.conn:
            return self.conn.execute(
                "INSERT INTO charges(member_id, kind, description, amount, on_date) "
                "VALUES (?, 'other', ?, ?, ?)",
                (member_id, description, money(amount),
                 parse_date(on_date or today()).isoformat()),
            ).lastrowid

    def get_charge(self, charge_id):
        return self.conn.execute(
            "SELECT * FROM charges WHERE id = ?", (charge_id,)
        ).fetchone()

    def update_charge(self, charge_id, amount, description, on_date):
        """Correct a manual debt. Subscription and sale charges change
        through update_subscription / update_sale."""
        if money(amount) <= 0:
            raise ValidationError("err_amount_positive")
        description = (description or "").strip()
        if not description:
            raise ValidationError("err_description_required")
        with self.conn:
            self.conn.execute(
                "UPDATE charges SET amount = ?, description = ?, on_date = ? "
                "WHERE id = ? AND kind = 'other'",
                (money(amount), description, parse_date(on_date).isoformat(), charge_id))

    def subscription_for_charge(self, charge_id):
        return self.conn.execute(
            "SELECT * FROM subscriptions WHERE charge_id = ?", (charge_id,)).fetchone()

    def sale_for_charge(self, charge_id):
        return self.conn.execute(
            "SELECT * FROM sales WHERE charge_id = ?", (charge_id,)).fetchone()

    def delete_charge(self, charge_id):
        """Delete a manual charge. Subscription and sale charges must be
        removed through delete_subscription / delete_sale."""
        with self.conn:
            self.conn.execute(
                "DELETE FROM charges WHERE id = ? AND kind = 'other'", (charge_id,)
            )

    def debtors(self):
        return self.conn.execute(
            """SELECT * FROM (
                 SELECT m.id, m.number, m.name, m.phone,
                        ROUND(
                          IFNULL((SELECT SUM(amount) FROM charges c
                                   WHERE c.member_id = m.id), 0)
                        - IFNULL((SELECT SUM(amount) FROM payments p
                                   WHERE p.member_id = m.id), 0), 2) AS balance
                   FROM members m)
                WHERE balance > 0
                ORDER BY balance DESC"""
        ).fetchall()

    def total_debt(self):
        row = self.conn.execute(
            "SELECT IFNULL(SUM(balance), 0) FROM ("
            "  SELECT IFNULL((SELECT SUM(amount) FROM charges c WHERE c.member_id = m.id), 0)"
            "       - IFNULL((SELECT SUM(amount) FROM payments p WHERE p.member_id = m.id), 0)"
            "         AS balance FROM members m) WHERE balance > 0"
        ).fetchone()
        return money(row[0])

    # --------------------------------------------------------- products, sales

    @staticmethod
    def _check_product(name, price, stock, cost):
        name = (name or "").strip()
        if not name:
            raise ValidationError("err_name_required")
        if money(price) < 0 or int(stock) < 0 or money(cost) < 0:
            raise ValidationError("err_amount_negative")
        return name, money(price), int(stock), money(cost)

    def add_product(self, name, price, stock=0, cost=0):
        """cost: what the coach pays per item (0 = unknown); used for profit."""
        values = self._check_product(name, price, stock, cost)
        with self.conn:
            return self.conn.execute(
                "INSERT INTO products(name, price, stock, cost) VALUES (?, ?, ?, ?)",
                values,
            ).lastrowid

    def update_product(self, product_id, name, price, stock, cost=None):
        if cost is None:
            cost = self.get_product(product_id)["cost"]
        values = self._check_product(name, price, stock, cost)
        with self.conn:
            self.conn.execute(
                "UPDATE products SET name = ?, price = ?, stock = ?, cost = ? WHERE id = ?",
                values + (product_id,),
            )

    def restock(self, product_id, qty, unit_cost=None, record_expense=False,
                category="", on_date=None):
        """Items arrived: add to stock, optionally update the cost price and
        record what was paid as an expense."""
        product = self.get_product(product_id)
        if product is None:
            raise ValidationError("err_pick_product")
        qty = int(qty)
        if qty <= 0:
            raise ValidationError("err_qty_positive")
        unit_cost = money(product["cost"] if unit_cost is None else unit_cost)
        if unit_cost < 0:
            raise ValidationError("err_amount_negative")
        with self.conn:
            self.conn.execute(
                "UPDATE products SET stock = stock + ?, cost = ? WHERE id = ?",
                (qty, unit_cost, product_id))
            if record_expense and unit_cost > 0:
                self._insert_expense(on_date or today(), category or product["name"],
                                     unit_cost * qty, "%s x%d" % (product["name"], qty))

    def archive_product(self, product_id):
        with self.conn:
            self.conn.execute(
                "UPDATE products SET archived = 1 WHERE id = ?", (product_id,)
            )

    def list_products(self):
        return self.conn.execute(
            "SELECT * FROM products WHERE archived = 0 ORDER BY name COLLATE NOCASE"
        ).fetchall()

    def get_product(self, product_id):
        return self.conn.execute(
            "SELECT * FROM products WHERE id = ?", (product_id,)
        ).fetchone()

    def sell(self, product_id, qty, member_id=None, unit_price=None, paid_now=None):
        """Sell equipment. Walk-in sales (no member) are always paid in full.
        For a member, whatever is not paid now is added to their debt."""
        product = self.get_product(product_id)
        if product is None:
            raise ValidationError("err_pick_product")
        qty = int(qty)
        if qty <= 0:
            raise ValidationError("err_qty_positive")
        if qty > product["stock"]:
            raise ValidationError("err_not_enough_stock")
        unit_price = money(product["price"] if unit_price is None else unit_price)
        if unit_price < 0:
            raise ValidationError("err_amount_negative")
        total = money(unit_price * qty)
        on_date = today().isoformat()
        desc = "%s x%d" % (product["name"], qty)
        with self.conn:
            charge_id = None
            if member_id:
                charge_id = self.conn.execute(
                    "INSERT INTO charges(member_id, kind, description, amount, on_date) "
                    "VALUES (?, 'sale', ?, ?, ?)",
                    (member_id, desc, total, on_date),
                ).lastrowid
                paid = total if paid_now is None else money(paid_now)
                if paid < 0:
                    raise ValidationError("err_amount_negative")
                if paid > 0:
                    self._insert_payment(member_id, paid, on_date, desc, "sale")
            self.conn.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ?", (qty, product_id)
            )
            return self.conn.execute(
                "INSERT INTO sales(product_id, product_name, member_id, qty, "
                "unit_price, total, on_date, charge_id, unit_cost) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (product_id, product["name"], member_id, qty, unit_price, total,
                 on_date, charge_id, product["cost"]),
            ).lastrowid

    def get_sale(self, sale_id):
        return self.conn.execute(
            "SELECT s.*, m.name AS member_name FROM sales s "
            "LEFT JOIN members m ON m.id = s.member_id WHERE s.id = ?",
            (sale_id,)).fetchone()

    def update_sale(self, sale_id, qty, unit_price, on_date):
        """Correct quantity, price or date. Stock and the member's charge
        follow; payments already recorded are left alone."""
        sale = self.get_sale(sale_id)
        if sale is None:
            return
        qty = int(qty)
        if qty <= 0:
            raise ValidationError("err_qty_positive")
        unit_price = money(unit_price)
        if unit_price < 0:
            raise ValidationError("err_amount_negative")
        extra = qty - sale["qty"]
        product = self.get_product(sale["product_id"])
        if product is not None and extra > product["stock"]:
            raise ValidationError("err_not_enough_stock")
        total = money(unit_price * qty)
        on_date = parse_date(on_date).isoformat()
        with self.conn:
            self.conn.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ?",
                (extra, sale["product_id"]))
            self.conn.execute(
                "UPDATE sales SET qty = ?, unit_price = ?, total = ?, on_date = ? WHERE id = ?",
                (qty, unit_price, total, on_date, sale_id))
            if sale["charge_id"]:
                self.conn.execute(
                    "UPDATE charges SET amount = ?, description = ?, on_date = ? WHERE id = ?",
                    (total, "%s x%d" % (sale["product_name"], qty), on_date,
                     sale["charge_id"]))

    def delete_sale(self, sale_id):
        """Undo a sale: stock goes back, the member's charge is removed.
        Payments are kept; delete them separately if money was refunded."""
        sale = self.conn.execute(
            "SELECT * FROM sales WHERE id = ?", (sale_id,)
        ).fetchone()
        if sale is None:
            return
        with self.conn:
            self.conn.execute(
                "UPDATE products SET stock = stock + ? WHERE id = ?",
                (sale["qty"], sale["product_id"]),
            )
            self.conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
            if sale["charge_id"]:
                self.conn.execute("DELETE FROM charges WHERE id = ?", (sale["charge_id"],))

    def list_sales(self, start=None, end=None, limit=500):
        sql = ("SELECT s.*, m.name AS member_name FROM sales s "
               "LEFT JOIN members m ON m.id = s.member_id WHERE 1 = 1")
        args = []
        if start:
            sql += " AND s.on_date >= ?"
            args.append(parse_date(start).isoformat())
        if end:
            sql += " AND s.on_date <= ?"
            args.append(parse_date(end).isoformat())
        sql += " ORDER BY s.on_date DESC, s.id DESC LIMIT ?"
        args.append(int(limit))
        return self.conn.execute(sql, args).fetchall()

    # ---------------------------------------------------------------- expenses

    def _check_expense(self, on_date, category, amount, note):
        if money(amount) <= 0:
            raise ValidationError("err_amount_positive")
        category = (category or "").strip()
        if not category:
            raise ValidationError("err_category_required")
        return parse_date(on_date).isoformat(), category, money(amount), (note or "").strip()

    def _insert_expense(self, on_date, category, amount, note=""):
        return self.conn.execute(
            "INSERT INTO expenses(on_date, category, amount, note) VALUES (?, ?, ?, ?)",
            self._check_expense(on_date, category, amount, note)).lastrowid

    def add_expense(self, on_date, category, amount, note=""):
        with self.conn:
            return self._insert_expense(on_date, category, amount, note)

    def update_expense(self, expense_id, on_date, category, amount, note=""):
        values = self._check_expense(on_date, category, amount, note)
        with self.conn:
            self.conn.execute(
                "UPDATE expenses SET on_date = ?, category = ?, amount = ?, note = ? "
                "WHERE id = ?", values + (expense_id,))

    def delete_expense(self, expense_id):
        with self.conn:
            self.conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))

    def get_expense(self, expense_id):
        return self.conn.execute(
            "SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()

    def list_expenses(self, start=None, end=None):
        sql, args = "SELECT * FROM expenses WHERE 1 = 1", []
        if start:
            sql += " AND on_date >= ?"
            args.append(parse_date(start).isoformat())
        if end:
            sql += " AND on_date <= ?"
            args.append(parse_date(end).isoformat())
        return self.conn.execute(sql + " ORDER BY on_date DESC, id DESC", args).fetchall()

    def expense_categories(self):
        """Categories used before, most used first (for the input list)."""
        return [r[0] for r in self.conn.execute(
            "SELECT category FROM expenses GROUP BY category "
            "ORDER BY COUNT(*) DESC, category")]

    def expenses_total(self, start, end):
        return money(self.conn.execute(
            "SELECT IFNULL(SUM(amount), 0) FROM expenses WHERE on_date BETWEEN ? AND ?",
            (parse_date(start).isoformat(), parse_date(end).isoformat())).fetchone()[0])

    # ----------------------------------------------------------------- reports

    def all_subscriptions(self):
        return self.conn.execute(
            "SELECT s.*, m.name AS member_name, m.number FROM subscriptions s "
            "JOIN members m ON m.id = s.member_id ORDER BY s.start_date DESC, s.id DESC"
        ).fetchall()

    def all_payments(self):
        return self.conn.execute(
            "SELECT p.*, m.name AS member_name FROM payments p "
            "JOIN members m ON m.id = p.member_id ORDER BY p.on_date DESC, p.id DESC"
        ).fetchall()

    def all_charges(self):
        return self.conn.execute(
            "SELECT c.*, m.name AS member_name FROM charges c "
            "JOIN members m ON m.id = c.member_id ORDER BY c.on_date DESC, c.id DESC"
        ).fetchall()

    def income(self, start, end):
        """Cash actually received between two dates (inclusive)."""
        start = parse_date(start).isoformat()
        end = parse_date(end).isoformat()
        payments = self.conn.execute(
            "SELECT IFNULL(SUM(amount), 0) FROM payments WHERE on_date BETWEEN ? AND ?",
            (start, end),
        ).fetchone()[0]
        walk_in = self.conn.execute(
            "SELECT IFNULL(SUM(total), 0) FROM sales "
            "WHERE member_id IS NULL AND on_date BETWEEN ? AND ?",
            (start, end),
        ).fetchone()[0]
        return money(payments + walk_in)

    def monthly_income(self, months=12):
        """[(\"YYYY-MM\", amount), ...] newest first, months with no income skipped."""
        t = today()
        y, m = t.year, t.month - (months - 1)
        while m <= 0:
            m += 12
            y -= 1
        first = "%04d-%02d" % (y, m)
        rows = self.conn.execute(
            """SELECT ym, SUM(x) AS amount FROM (
                 SELECT substr(on_date, 1, 7) AS ym, amount AS x FROM payments
                 UNION ALL
                 SELECT substr(on_date, 1, 7), total FROM sales WHERE member_id IS NULL)
                WHERE ym >= ?
                GROUP BY ym ORDER BY ym DESC""",
            (first,),
        ).fetchall()
        return [(r["ym"], money(r["amount"])) for r in rows]

    def period_report(self, start, end):
        """Money and activity between two dates (inclusive)."""
        start = parse_date(start).isoformat()
        end = parse_date(end).isoformat()
        period = (start, end)

        def one(sql, args=period):
            return self.conn.execute(sql, args).fetchone()[0] or 0

        by_kind = dict(self.conn.execute(
            "SELECT kind, SUM(amount) FROM payments WHERE on_date BETWEEN ? AND ? "
            "GROUP BY kind", period).fetchall())
        walk_in = one("SELECT SUM(total) FROM sales "
                      "WHERE member_id IS NULL AND on_date BETWEEN ? AND ?")
        income = {
            "sub": money(by_kind.get("sub", 0)),
            "sale": money(by_kind.get("sale", 0) + walk_in),
            "other": money(by_kind.get("other", 0)),
        }
        income_total = money(sum(income.values()))
        expenses = money(one("SELECT SUM(amount) FROM expenses WHERE on_date BETWEEN ? AND ?"))
        return {
            "start": start,
            "end": end,
            "income": income,
            "income_total": income_total,
            "expenses_total": expenses,
            "net": money(income_total - expenses),
            "expenses_by_category": [
                (r[0], money(r[1])) for r in self.conn.execute(
                    "SELECT category, SUM(amount) AS total FROM expenses "
                    "WHERE on_date BETWEEN ? AND ? GROUP BY category "
                    "ORDER BY total DESC", period)],
            "sales_value": money(one(
                "SELECT SUM(total) FROM sales WHERE on_date BETWEEN ? AND ?")),
            "items_sold": one("SELECT SUM(qty) FROM sales WHERE on_date BETWEEN ? AND ?"),
            # Only items with a known cost price count towards profit.
            "equipment_profit": money(one(
                "SELECT SUM((unit_price - unit_cost) * qty) FROM sales "
                "WHERE unit_cost > 0 AND on_date BETWEEN ? AND ?")),
            "charged": money(one("SELECT SUM(amount) FROM charges WHERE on_date BETWEEN ? AND ?")),
            "new_members": one("SELECT COUNT(*) FROM members WHERE created_on BETWEEN ? AND ?"),
            "subscriptions": one(
                "SELECT COUNT(*) FROM charges WHERE kind = 'sub' AND on_date BETWEEN ? AND ?"),
            "check_ins": one("SELECT COUNT(*) FROM attendance WHERE on_date BETWEEN ? AND ?"),
        }

    def money_series(self, start, end):
        """[(label, income, expenses)] per day for periods up to 62 days,
        otherwise per month. Oldest first, empty days/months included."""
        first, last = parse_date(start), parse_date(end)
        daily = (last - first).days <= 61
        width = 10 if daily else 7
        args = (first.isoformat(), last.isoformat())
        income = dict(self.conn.execute(
            """SELECT k, SUM(x) FROM (
                 SELECT substr(on_date, 1, %d) AS k, amount AS x FROM payments
                  WHERE on_date BETWEEN ? AND ?
                 UNION ALL
                 SELECT substr(on_date, 1, %d), total FROM sales
                  WHERE member_id IS NULL AND on_date BETWEEN ? AND ?)
               GROUP BY k""" % (width, width), args + args).fetchall())
        spent = dict(self.conn.execute(
            "SELECT substr(on_date, 1, %d) AS k, SUM(amount) FROM expenses "
            "WHERE on_date BETWEEN ? AND ? GROUP BY k" % width, args).fetchall())
        out = []
        if daily:
            day = first
            while day <= last:
                key = day.isoformat()
                out.append((day.strftime("%d/%m"), money(income.get(key, 0)),
                            money(spent.get(key, 0))))
                day += datetime.timedelta(days=1)
        else:
            index = first.year * 12 + first.month - 1
            while index <= last.year * 12 + last.month - 1:
                key = "%04d-%02d" % (index // 12, index % 12 + 1)
                out.append(("%s/%s" % (key[5:], key[2:4]), money(income.get(key, 0)),
                            money(spent.get(key, 0))))
                index += 1
        return out

    def summary(self):
        t = today()
        month_start = t.replace(day=1)
        active = self.conn.execute(
            """SELECT COUNT(*) FROM (
                 SELECT m.id FROM members m
                   JOIN subscriptions s ON s.member_id = m.id
                  WHERE m.archived = 0
                  GROUP BY m.id HAVING MAX(s.active_until) >= ?)""",
            (t.isoformat(),),
        ).fetchone()[0]
        members = self.conn.execute(
            "SELECT COUNT(*) FROM members WHERE archived = 0"
        ).fetchone()[0]
        return {
            "members": members,
            "active": active,
            "expired": members - active,
            "total_debt": self.total_debt(),
            "income_today": self.income(t, t),
            "income_month": self.income(month_start, t),
            "expenses_month": self.expenses_total(month_start, t),
            "checked_in_today": self.conn.execute(
                "SELECT COUNT(*) FROM attendance WHERE on_date = ?", (t.isoformat(),)
            ).fetchone()[0],
        }

    # -------------------------------------------------------------- attendance

    def check_in(self, member_id, on_date=None):
        """Record that a member trained on a day. Returns False if they were
        already checked in that day (one visit per day is counted)."""
        on_date = parse_date(on_date or today())
        checked_at = now().strftime("%H:%M") if on_date == today() else ""
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO attendance(member_id, on_date, checked_at) "
                "VALUES (?, ?, ?)",
                (member_id, on_date.isoformat(), checked_at),
            )
            if cur.rowcount == 1:
                self._recalc(member_id)  # the visit uses a package session
        return cur.rowcount == 1

    def remove_check_in(self, member_id, on_date):
        with self.conn:
            self.conn.execute(
                "DELETE FROM attendance WHERE member_id = ? AND on_date = ?",
                (member_id, parse_date(on_date).isoformat()),
            )
            self._recalc(member_id)  # gives the session back

    def toggle_check_in(self, member_id, on_date):
        """Calendar click: add the visit, or remove it if it was there."""
        if not self.check_in(member_id, on_date):
            self.remove_check_in(member_id, on_date)
            return False
        return True

    def attendance_dates(self, member_id, start=None, end=None):
        sql = "SELECT on_date FROM attendance WHERE member_id = ?"
        args = [member_id]
        if start:
            sql += " AND on_date >= ?"
            args.append(parse_date(start).isoformat())
        if end:
            sql += " AND on_date <= ?"
            args.append(parse_date(end).isoformat())
        return [r[0] for r in self.conn.execute(sql + " ORDER BY on_date", args)]

    def attendance_stats(self, member_id):
        """Insights for one member. 'week' is the last 7 days including today;
        'streak_weeks' counts back-to-back 7-day periods with a visit."""
        t = today()
        dates = [parse_date(d) for d in self.attendance_dates(member_id, end=t)]

        def since(days):
            first = t - datetime.timedelta(days=days - 1)
            return sum(1 for d in dates if d >= first)

        streak = 0
        while True:
            end = t - datetime.timedelta(days=7 * streak)
            start = end - datetime.timedelta(days=6)
            if not any(start <= d <= end for d in dates):
                break
            streak += 1
        return {
            "week": since(7),
            "month": sum(1 for d in dates if (d.year, d.month) == (t.year, t.month)),
            "last_30": since(30),
            "avg_week": round(since(28) / 4.0, 1),
            "total": len(dates),
            "last_visit": dates[-1].isoformat() if dates else None,
            "streak_weeks": streak,
        }

    def attendance_on(self, on_date=None):
        """Who trained on a day, latest check-in first."""
        return self.conn.execute(
            """SELECT a.member_id, a.checked_at, m.number, m.name, m.phone
                 FROM attendance a JOIN members m ON m.id = a.member_id
                WHERE a.on_date = ?
                ORDER BY a.checked_at DESC, a.id DESC""",
            (parse_date(on_date or today()).isoformat(),),
        ).fetchall()

    def daily_attendance(self, days=30):
        """[(date, count)] for the last N days, oldest first, zeros included."""
        t = today()
        first = t - datetime.timedelta(days=days - 1)
        counts = dict(self.conn.execute(
            "SELECT on_date, COUNT(*) FROM attendance WHERE on_date BETWEEN ? AND ? "
            "GROUP BY on_date", (first.isoformat(), t.isoformat())).fetchall())
        out = []
        for i in range(days):
            day = first + datetime.timedelta(days=i)
            out.append((day, counts.get(day.isoformat(), 0)))
        return out

    def top_attendees(self, start, end, limit=10):
        return self.conn.execute(
            """SELECT m.id, m.name, COUNT(*) AS visits
                 FROM attendance a JOIN members m ON m.id = a.member_id
                WHERE a.on_date BETWEEN ? AND ? AND m.archived = 0
                GROUP BY m.id ORDER BY visits DESC, m.name COLLATE NOCASE
                LIMIT ?""",
            (parse_date(start).isoformat(), parse_date(end).isoformat(), int(limit)),
        ).fetchall()

    def inactive_members(self, days=14):
        """Members with a running subscription who have not trained for N days
        (or never). These are the ones to call before they quit."""
        t = today()
        cutoff = (t - datetime.timedelta(days=days)).isoformat()
        return self.conn.execute(
            """SELECT * FROM (
                 SELECT m.id, m.number, m.name, m.phone,
                        (SELECT MAX(on_date) FROM attendance a
                          WHERE a.member_id = m.id) AS last_visit
                   FROM members m
                   JOIN subscriptions s ON s.member_id = m.id
                  WHERE m.archived = 0
                  GROUP BY m.id HAVING MAX(s.active_until) >= ?)
                WHERE last_visit IS NULL OR last_visit <= ?
                ORDER BY last_visit IS NOT NULL, last_visit, name COLLATE NOCASE""",
            (t.isoformat(), cutoff),
        ).fetchall()

    def all_attendance(self):
        return self.conn.execute(
            "SELECT a.on_date, a.checked_at, m.name AS member_name FROM attendance a "
            "JOIN members m ON m.id = a.member_id "
            "ORDER BY a.on_date DESC, a.checked_at DESC"
        ).fetchall()

    def subscription_days(self, member_id, start, end):
        """Set of ISO dates between start and end covered by a subscription."""
        days = set()
        start, end = parse_date(start), parse_date(end)
        for sub in self.list_subscriptions(member_id):
            first = max(parse_date(sub["start_date"]), start)
            last = min(parse_date(sub["active_until"] or sub["end_date"]), end)
            while first <= last:
                days.add(first.isoformat())
                first += datetime.timedelta(days=1)
        return days
