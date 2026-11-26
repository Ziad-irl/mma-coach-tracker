"""SQLite connection and schema.

Everything is kept in one file so the coach can back it up by copying it.
Only SQL supported by the SQLite bundled with Python 3.8 is used
(no RETURNING, no generated columns, no STRICT tables).
"""

import datetime
import os
import sqlite3
import sys

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
    id         INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL,
    phone      TEXT    NOT NULL DEFAULT '',
    notes      TEXT    NOT NULL DEFAULT '',
    created_on TEXT    NOT NULL,
    archived   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS plans (
    id       INTEGER PRIMARY KEY,
    name     TEXT    NOT NULL,
    days     INTEGER NOT NULL,
    price    REAL    NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0
);

-- Everything a member owes money for. Balance = charges - payments.
CREATE TABLE IF NOT EXISTS charges (
    id          INTEGER PRIMARY KEY,
    member_id   INTEGER NOT NULL REFERENCES members(id),
    kind        TEXT    NOT NULL,          -- 'sub', 'sale' or 'other'
    description TEXT    NOT NULL,
    amount      REAL    NOT NULL,
    on_date     TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id        INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    amount    REAL    NOT NULL,
    on_date   TEXT    NOT NULL,
    note      TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id         INTEGER PRIMARY KEY,
    member_id  INTEGER NOT NULL REFERENCES members(id),
    plan_id    INTEGER REFERENCES plans(id),
    plan_name  TEXT    NOT NULL,
    start_date TEXT    NOT NULL,
    end_date   TEXT    NOT NULL,
    price      REAL    NOT NULL,
    charge_id  INTEGER REFERENCES charges(id)
);

CREATE TABLE IF NOT EXISTS products (
    id       INTEGER PRIMARY KEY,
    name     TEXT    NOT NULL,
    price    REAL    NOT NULL,
    stock    INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0
);

-- member_id is NULL for walk-in cash sales.
CREATE TABLE IF NOT EXISTS sales (
    id           INTEGER PRIMARY KEY,
    product_id   INTEGER NOT NULL REFERENCES products(id),
    product_name TEXT    NOT NULL,
    member_id    INTEGER REFERENCES members(id),
    qty          INTEGER NOT NULL,
    unit_price   REAL    NOT NULL,
    total        REAL    NOT NULL,
    on_date      TEXT    NOT NULL,
    charge_id    INTEGER REFERENCES charges(id)
);

CREATE INDEX IF NOT EXISTS ix_charges_member  ON charges(member_id);
CREATE INDEX IF NOT EXISTS ix_payments_member ON payments(member_id);
CREATE INDEX IF NOT EXISTS ix_payments_date   ON payments(on_date);
CREATE INDEX IF NOT EXISTS ix_subs_member_end ON subscriptions(member_id, end_date);
CREATE INDEX IF NOT EXISTS ix_sales_date      ON sales(on_date);
"""

# Version 2: attendance. One row per member per day they trained.
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS attendance (
    id         INTEGER PRIMARY KEY,
    member_id  INTEGER NOT NULL REFERENCES members(id),
    on_date    TEXT    NOT NULL,
    checked_at TEXT    NOT NULL DEFAULT '',
    UNIQUE (member_id, on_date)
);

CREATE INDEX IF NOT EXISTS ix_attendance_date ON attendance(on_date);
"""

# Version 3: member numbers, session packages, freezes, payment kinds,
# product cost prices and expenses. Runs inside one transaction.
SCHEMA_V3 = """
ALTER TABLE members ADD COLUMN number INTEGER;
ALTER TABLE members ADD COLUMN birth_date TEXT NOT NULL DEFAULT '';
ALTER TABLE members ADD COLUMN emergency_phone TEXT NOT NULL DEFAULT '';
UPDATE members SET number = id;
CREATE UNIQUE INDEX IF NOT EXISTS ux_members_number ON members(number);

-- sessions NULL = unlimited visits for the plan's days.
ALTER TABLE plans ADD COLUMN sessions INTEGER;
ALTER TABLE subscriptions ADD COLUMN sessions INTEGER;
-- Kept up to date by Store._recalc(): visits counted against the
-- subscription, and the last day it is valid (the end date, or the day
-- the last session was used).
ALTER TABLE subscriptions ADD COLUMN used INTEGER NOT NULL DEFAULT 0;
ALTER TABLE subscriptions ADD COLUMN active_until TEXT;
ALTER TABLE subscriptions ADD COLUMN frozen_days INTEGER NOT NULL DEFAULT 0;
UPDATE subscriptions SET active_until = end_date;
CREATE INDEX IF NOT EXISTS ix_subs_member_until ON subscriptions(member_id, active_until);

-- What a payment was for: 'sub', 'sale' or 'other' (paying off debt).
ALTER TABLE payments ADD COLUMN kind TEXT NOT NULL DEFAULT 'other';
UPDATE payments SET kind = 'sub' WHERE EXISTS (
    SELECT 1 FROM subscriptions s
     WHERE s.member_id = payments.member_id AND s.plan_name = payments.note);
UPDATE payments SET kind = 'sale' WHERE kind = 'other' AND EXISTS (
    SELECT 1 FROM sales s
     WHERE s.member_id = payments.member_id
       AND s.product_name || ' x' || s.qty = payments.note);

ALTER TABLE products ADD COLUMN cost REAL NOT NULL DEFAULT 0;
ALTER TABLE sales ADD COLUMN unit_cost REAL NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS expenses (
    id       INTEGER PRIMARY KEY,
    on_date  TEXT    NOT NULL,
    category TEXT    NOT NULL,
    amount   REAL    NOT NULL,
    note     TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_expenses_date ON expenses(on_date);
"""

# Plans every new database starts with: (name, days, price, sessions).
DEFAULT_PLANS = (
    ("Monthly", 30, 0, None),
    ("8 sessions", 30, 0, 8),
    ("12 sessions", 45, 0, 12),
    ("Single session", 1, 0, 1),
)

DEFAULT_SETTINGS = {
    "language": "en",
    "currency": "EGP",
}


def app_dir():
    """Folder the app runs from (works for both source and a PyInstaller exe)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_db_path():
    return os.path.join(app_dir(), "data", "tracker.db")


def connect(path):
    if path != ":memory:":
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Safer against power cuts than the default and still fast on old disks.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    if path != ":memory:":
        _backup_before_upgrade(conn, path)
    _migrate(conn)
    return conn


def _backup_before_upgrade(conn, path):
    """Copy the database aside before a newer app version changes it, so
    an update can always be undone by putting this file back."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if not 1 <= version < SCHEMA_VERSION:
        return None
    folder = os.path.join(os.path.dirname(os.path.abspath(path)), "backups")
    if not os.path.isdir(folder):
        os.makedirs(folder)
    dest_path = os.path.join(folder, "before-upgrade-v%d-%s.db" % (
        version, datetime.datetime.now().strftime("%Y%m%d-%H%M%S")))
    dest = sqlite3.connect(dest_path)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return dest_path


def _migrate(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        with conn:
            conn.executescript(SCHEMA)
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value),
                )
            conn.execute("PRAGMA user_version = 1")
    if version < 2:
        with conn:
            conn.executescript(SCHEMA_V2)
            conn.execute("PRAGMA user_version = 2")
    if version < 3:
        try:
            conn.executescript("BEGIN;\n" + SCHEMA_V3 + "\nPRAGMA user_version = 3;\nCOMMIT;")
        except sqlite3.Error:
            conn.rollback()
            raise
        if version < 1:  # brand-new database
            with conn:
                conn.executemany(
                    "INSERT INTO plans(name, days, price, sessions) VALUES (?, ?, ?, ?)",
                    DEFAULT_PLANS)
