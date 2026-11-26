"""Member numbers, session packages, freezing, editing entries, expenses
and period reports, plus the upgrade of an older database."""

import datetime
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from mma_tracker import db, store as store_mod
from mma_tracker.store import Store, ValidationError

TODAY = datetime.date(2026, 3, 10)


def day(offset):
    return TODAY + datetime.timedelta(days=offset)


class Base(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(store_mod, "today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.s = Store(":memory:")
        self.addCleanup(self.s.close)
        plans = dict((p["name"], p["id"]) for p in self.s.list_plans())
        self.monthly = plans["Monthly"]
        self.s.update_plan(self.monthly, "Monthly", 30, 500)
        self.pack = self.s.add_plan("4 sessions", 30, 300, sessions=4)
        self.ali = self.s.add_member("Ali", "0100")

    def visit(self, member_id, *offsets):
        for offset in offsets:
            self.s.check_in(member_id, day(offset))


class MemberNumberTests(Base):
    def test_numbers_are_sequential_unique_and_searchable(self):
        omar = self.s.add_member("Omar")
        self.assertEqual(self.s.get_member(self.ali)["number"], 1)
        self.assertEqual(self.s.get_member(omar)["number"], 2)
        with self.assertRaises(ValidationError):
            self.s.add_member("Copy", number=1)
        self.s.update_member(omar, "Omar", number=10)
        self.assertEqual(self.s.add_member("Karim") and self.s.next_member_number(), 12)
        # Typing a number finds that member first, even if a phone contains it.
        self.s.add_member("Zed", phone="01010")
        self.assertEqual(self.s.list_members("10")[0]["name"], "Omar")

    def test_details_are_saved(self):
        self.s.update_member(self.ali, "Ali", "0100", "", None, "2010-05-01", "0122")
        m = self.s.get_member(self.ali)
        self.assertEqual((m["birth_date"], m["emergency_phone"], m["number"]),
                         ("2010-05-01", "0122", 1))
        with self.assertRaises(ValidationError):
            self.s.update_member(self.ali, "Ali", birth_date="31/02/2010")


class SessionTests(Base):
    def test_default_plans_include_packages(self):
        s = Store(":memory:")
        self.addCleanup(s.close)
        names = [(p["name"], p["sessions"]) for p in s.list_plans()]
        self.assertEqual(names[0], ("Monthly", None))
        self.assertIn(("12 sessions", 12), names)

    def test_visits_use_up_sessions(self):
        self.s.subscribe(self.ali, self.pack, start_date=day(-5))
        self.visit(self.ali, -5, -3)
        self.assertEqual(self.s.member_sessions_left(self.ali), 2)
        self.assertEqual(self.s.list_members()[0]["sessions_left"], 2)
        self.visit(self.ali, -1, 0)
        self.assertEqual(self.s.member_sessions_left(self.ali), 0)
        # The last session was today: valid until today, then it's over.
        self.assertEqual(self.s.member_end_date(self.ali), TODAY)
        self.assertTrue(self.s.package_used_up(self.ali))
        self.assertEqual([r["name"] for r in self.s.expiring(7)], ["Ali"])
        # Undoing a visit gives the session back.
        self.s.remove_check_in(self.ali, TODAY)
        self.assertEqual(self.s.member_sessions_left(self.ali), 1)
        self.assertEqual(self.s.member_end_date(self.ali), day(-5 + 29))

    def test_extra_visit_after_used_up_is_not_counted(self):
        self.s.subscribe(self.ali, self.pack, start_date=day(-9))
        self.visit(self.ali, -9, -7, -5, -3, -1)
        sub = self.s.list_subscriptions(self.ali)[0]
        self.assertEqual((sub["used"], sub["active_until"]), (4, day(-3).isoformat()))
        self.assertIsNone(self.s.package_for_day(self.ali, day(-1)))
        self.assertEqual(self.s.package_for_day(self.ali, day(-3))["id"], sub["id"])

    def test_renewal_starts_today_and_uses_old_package_first(self):
        old = self.s.subscribe(self.ali, self.pack, start_date=day(-5))
        self.visit(self.ali, -5)
        self.assertEqual(self.s.next_start_date(self.ali), TODAY)
        new = self.s.subscribe(self.ali, self.pack)
        self.visit(self.ali, 0)
        subs = dict((s["id"], s) for s in self.s.list_subscriptions(self.ali))
        self.assertEqual((subs[old]["used"], subs[new]["used"]), (2, 0))
        self.assertEqual(self.s.member_sessions_left(self.ali), 6)

    def test_carry_over_moves_unused_sessions(self):
        old = self.s.subscribe(self.ali, self.pack, start_date=day(-5))
        self.visit(self.ali, -5)
        new = self.s.subscribe(self.ali, self.pack, carry_over=True)
        subs = dict((s["id"], s) for s in self.s.list_subscriptions(self.ali))
        self.assertEqual(subs[old]["sessions"], 1)
        self.assertEqual(subs[new]["sessions"], 7)
        self.assertEqual(self.s.member_sessions_left(self.ali), 7)

    def test_monthly_still_chains_and_has_no_session_count(self):
        self.s.subscribe(self.ali, self.monthly)
        self.assertIsNone(self.s.member_sessions_left(self.ali))
        self.assertEqual(self.s.next_start_date(self.ali), day(30))

    def test_session_count_can_be_overridden(self):
        self.s.subscribe(self.ali, self.pack, sessions=10)
        self.assertEqual(self.s.member_sessions_left(self.ali), 10)
        self.s.subscribe(self.ali, self.monthly, sessions=0)  # 0 = unlimited
        self.assertIsNone(self.s.list_subscriptions(self.ali)[0]["sessions"])


class FreezeAndEditTests(Base):
    def test_freeze_moves_end_and_later_subscriptions(self):
        first = self.s.subscribe(self.ali, self.monthly)         # 03-10 .. 04-08
        second = self.s.subscribe(self.ali, self.monthly)        # 04-09 .. 05-08
        self.s.freeze(self.ali, 7)
        subs = dict((s["id"], s) for s in self.s.list_subscriptions(self.ali))
        self.assertEqual((subs[first]["end_date"], subs[first]["frozen_days"]), ("2026-04-15", 7))
        self.assertEqual((subs[second]["start_date"], subs[second]["end_date"]),
                         ("2026-04-16", "2026-05-15"))
        self.assertEqual(self.s.member_end_date(self.ali), datetime.date(2026, 5, 15))

    def test_freeze_needs_a_running_subscription(self):
        with self.assertRaises(ValidationError):
            self.s.freeze(self.ali, 7)

    def test_edit_subscription_updates_charge(self):
        sub = self.s.subscribe(self.ali, self.monthly, paid_now=0)
        self.s.update_subscription(sub, "Monthly (discount)", "2026-03-10", "2026-04-20", 400)
        self.assertEqual(self.s.member_balance(self.ali), 400)
        self.assertEqual(self.s.member_end_date(self.ali), datetime.date(2026, 4, 20))
        with self.assertRaises(ValidationError):
            self.s.update_subscription(sub, "x", "2026-03-10", "2026-03-01", 400)

    def test_edit_payment_and_debt(self):
        pay = self.s.add_payment(self.ali, 100)
        self.s.update_payment(pay, 150, "2026-03-01", "fixed", "sub")
        p = self.s.get_payment(pay)
        self.assertEqual((p["amount"], p["on_date"], p["kind"]), (150, "2026-03-01", "sub"))
        debt = self.s.add_charge(self.ali, 50, "Water")
        self.s.update_charge(debt, 70, "Water bottles", "2026-03-09")
        self.assertEqual(self.s.member_balance(self.ali), -80)

    def test_edit_sale_moves_stock_and_charge(self):
        gloves = self.s.add_product("Gloves", 800, 5, cost=500)
        sale = self.s.sell(gloves, 1, member_id=self.ali, paid_now=0)
        self.s.update_sale(sale, 3, 700, "2026-03-09")
        self.assertEqual(self.s.get_product(gloves)["stock"], 2)
        self.assertEqual(self.s.member_balance(self.ali), 2100)
        with self.assertRaises(ValidationError):
            self.s.update_sale(sale, 6, 700, "2026-03-09")
        self.assertEqual(self.s.get_sale(sale)["unit_cost"], 500)

    def test_linked_charges_can_be_found(self):
        sub = self.s.subscribe(self.ali, self.monthly)
        charge = self.s.get_subscription(sub)["charge_id"]
        self.assertEqual(self.s.subscription_for_charge(charge)["id"], sub)


class MoneyTests(Base):
    def test_period_report(self):
        gloves = self.s.add_product("Gloves", 800, 5, cost=500)
        self.s.subscribe(self.ali, self.monthly, paid_now=500)
        self.s.sell(gloves, 1)                                  # walk-in, cash
        self.s.sell(gloves, 1, member_id=self.ali, paid_now=300)
        self.s.add_payment(self.ali, 200, note="old debt")
        self.s.add_expense(TODAY, "Rent", 3000)
        self.s.add_expense(day(-40), "Rent", 3000)              # outside the period
        self.s.restock(gloves, 2, 450, record_expense=True, category="Equipment stock")
        r = self.s.period_report(day(-6), TODAY)
        self.assertEqual(r["income"], {"sub": 500, "sale": 1100, "other": 200})
        self.assertEqual(r["income_total"], 1800)
        self.assertEqual(r["expenses_total"], 3900)
        self.assertEqual(r["net"], -2100)
        self.assertEqual(r["expenses_by_category"], [("Rent", 3000), ("Equipment stock", 900)])
        self.assertEqual(r["equipment_profit"], 600)
        self.assertEqual((r["items_sold"], r["subscriptions"], r["new_members"]), (2, 1, 1))
        self.assertEqual(self.s.get_product(gloves)["stock"], 5)
        self.assertEqual(self.s.get_product(gloves)["cost"], 450)
        self.assertEqual(self.s.summary()["expenses_month"], 3900)

    def test_series_is_daily_for_short_periods_monthly_for_long(self):
        self.s.add_payment(self.ali, 100, day(-1))
        self.s.add_expense(day(-1), "Rent", 40)
        daily = self.s.money_series(day(-6), TODAY)
        self.assertEqual(len(daily), 7)
        self.assertEqual(daily[-2], (day(-1).strftime("%d/%m"), 100, 40))
        monthly = self.s.money_series("2025-04-01", TODAY)
        self.assertEqual(len(monthly), 12)
        self.assertEqual(monthly[-1], ("03/26", 100, 40))

    def test_expense_validation_and_categories(self):
        with self.assertRaises(ValidationError):
            self.s.add_expense(TODAY, "", 10)
        with self.assertRaises(ValidationError):
            self.s.add_expense(TODAY, "Rent", 0)
        e = self.s.add_expense(TODAY, "Rent", 10)
        self.s.add_expense(TODAY, "Rent", 10)
        self.s.add_expense(TODAY, "Water", 5)
        self.assertEqual(self.s.expense_categories(), ["Rent", "Water"])
        self.s.update_expense(e, TODAY, "Water", 20, "fixed")
        self.s.delete_expense(e)
        self.assertEqual(self.s.expenses_total(TODAY, TODAY), 15)


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_version_2_database_upgrades_with_backup(self):
        path = os.path.join(self.tmp, "tracker.db")
        conn = sqlite3.connect(path)
        conn.executescript(db.SCHEMA + db.SCHEMA_V2)
        conn.executescript("""
            INSERT INTO plans(name, days, price) VALUES ('Monthly', 30, 500);
            INSERT INTO members(name, phone, created_on) VALUES ('Ali', '', '2026-01-01');
            INSERT INTO members(name, phone, created_on) VALUES ('Omar', '', '2026-01-02');
            INSERT INTO charges(member_id, kind, description, amount, on_date)
                 VALUES (1, 'sub', 'Monthly', 500, '2026-01-01');
            INSERT INTO subscriptions(member_id, plan_id, plan_name, start_date, end_date,
                                      price, charge_id)
                 VALUES (1, 1, 'Monthly', '2026-01-01', '2026-01-30', 500, 1);
            INSERT INTO payments(member_id, amount, on_date, note)
                 VALUES (1, 500, '2026-01-01', 'Monthly');
            INSERT INTO payments(member_id, amount, on_date, note)
                 VALUES (2, 50, '2026-01-05', 'cash');
            PRAGMA user_version = 2;
        """)
        conn.commit()
        conn.close()

        s = Store(path)
        self.addCleanup(s.close)
        self.assertEqual(s.conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertEqual([m["number"] for m in s.list_members()], [1, 2])
        sub = s.list_subscriptions(1)[0]
        self.assertEqual((sub["active_until"], sub["sessions"]), ("2026-01-30", None))
        kinds = [p["kind"] for p in s.conn.execute("SELECT kind FROM payments ORDER BY id")]
        self.assertEqual(kinds, ["sub", "other"])
        self.assertEqual(len(s.list_plans()), 1)  # no default plans added to old data
        backups = os.listdir(os.path.join(self.tmp, "backups"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].startswith("before-upgrade-v2-"))
        old = sqlite3.connect(os.path.join(self.tmp, "backups", backups[0]))
        self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 2)
        old.close()

    def test_new_database_makes_no_upgrade_backup(self):
        s = Store(os.path.join(self.tmp, "new.db"))
        s.close()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "backups")))


if __name__ == "__main__":
    unittest.main()
