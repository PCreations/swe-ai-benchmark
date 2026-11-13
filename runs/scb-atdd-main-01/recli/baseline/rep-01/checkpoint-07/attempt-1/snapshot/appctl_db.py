"""Persistent state database (SQLite) stored under <APPCTL_ROOT_DIR>/db/."""

import os
import sqlite3
from datetime import datetime, timezone

import appctl_config

DB_FILENAME = "appctl.sqlite"


class DBError(Exception):
    pass


class DBConnectionError(DBError):
    pass


class DBTableError(DBError):
    pass


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS options (
        key TEXT PRIMARY KEY NOT NULL,
        value TEXT NOT NULL,
        modified_on TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS migrations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        type TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        UNIQUE (name, type)
    )""",
    """CREATE TABLE IF NOT EXISTS sites (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        site_url TEXT UNIQUE NOT NULL,
        site_type TEXT,
        site_fs_path TEXT,
        site_enabled INTEGER DEFAULT 1,
        created_on TEXT,
        modified_on TEXT
    )""",
)


def utc_now():
    """Deterministic, machine-parseable UTC timestamp (ISO 8601, second precision)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_dir():
    return os.path.join(appctl_config.root_dir(), "db")


def db_path():
    return os.path.join(db_dir(), DB_FILENAME)


_CONN = None


def _connect():
    path = db_path()
    try:
        directory = os.path.dirname(path)
        if not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    except (OSError, sqlite3.Error) as e:
        raise DBConnectionError(_details(e))
    return conn


def _details(e):
    if isinstance(e, OSError) and e.strerror:
        return e.strerror + (": %s" % e.filename if e.filename else "")
    return str(e) or e.__class__.__name__


def _create_tables(conn):
    try:
        for stmt in SCHEMA:
            conn.execute(stmt)
    except sqlite3.Error as e:
        raise DBTableError(_details(e))


def get_connection():
    """Return the shared connection, creating the store/tables on first access."""
    global _CONN
    if _CONN is None:
        conn = _connect()
        try:
            _create_tables(conn)
        except DBTableError:
            conn.close()
            raise
        _CONN = conn
    return _CONN


def close():
    global _CONN
    if _CONN is not None:
        try:
            _CONN.close()
        finally:
            _CONN = None


# ---------------------------------------------------------------------------
# Key-value options
# ---------------------------------------------------------------------------

def get_option(key):
    """Return the stored string for `key`, or False if it does not exist."""
    row = get_connection().execute(
        "SELECT value FROM options WHERE key = ?", (str(key),)).fetchone()
    if row is None:
        return False
    return str(row[0])


def update_option(key, value):
    """Insert or update `key` with `value` (stored as a string)."""
    if value is True:
        value = "1"
    elif value is False or value is None:
        value = ""
    get_connection().execute(
        "INSERT INTO options (key, value, modified_on) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "modified_on = excluded.modified_on",
        (str(key), str(value), utc_now()))
    return True


def delete_option(key):
    cur = get_connection().execute("DELETE FROM options WHERE key = ?", (str(key),))
    return cur.rowcount > 0


def list_options():
    rows = get_connection().execute(
        "SELECT key, value, modified_on FROM options ORDER BY key ASC").fetchall()
    return [{"key": r[0], "value": r[1], "modified_on": r[2]} for r in rows]


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

def get_migrations(mtype=None):
    """Applied migrations, ordered deterministically (timestamp, then id)."""
    conn = get_connection()
    if mtype is None:
        rows = conn.execute(
            "SELECT id, name, type, timestamp FROM migrations "
            "ORDER BY timestamp ASC, id ASC").fetchall()
    else:
        rows = conn.execute(
            "SELECT id, name, type, timestamp FROM migrations WHERE type = ? "
            "ORDER BY timestamp ASC, id ASC", (str(mtype),)).fetchall()
    return [{"id": r[0], "name": r[1], "type": r[2], "timestamp": r[3]} for r in rows]


def is_migrated(name, mtype):
    row = get_connection().execute(
        "SELECT 1 FROM migrations WHERE name = ? AND type = ?",
        (str(name), str(mtype))).fetchone()
    return row is not None


def add_migration(name, mtype):
    get_connection().execute(
        "INSERT OR REPLACE INTO migrations (name, type, timestamp) VALUES (?, ?, ?)",
        (str(name), str(mtype), utc_now()))
    return True


def remove_migration(name, mtype):
    cur = get_connection().execute(
        "DELETE FROM migrations WHERE name = ? AND type = ?", (str(name), str(mtype)))
    return cur.rowcount > 0


def run_migration(name, mtype, up):
    """Run `up()` unless already applied; record it on success."""
    if is_migrated(name, mtype):
        return False
    up()
    add_migration(name, mtype)
    return True


def rollback_migration(name, mtype, down):
    """Run `down()` if applied; remove the record on success."""
    if not is_migrated(name, mtype):
        return False
    down()
    remove_migration(name, mtype)
    return True


# ---------------------------------------------------------------------------
# Projects (sites)
# ---------------------------------------------------------------------------

def get_sites():
    rows = get_connection().execute(
        "SELECT id, site_url, site_type, site_fs_path, site_enabled FROM sites "
        "ORDER BY id ASC").fetchall()
    return [{"id": r[0], "site_url": r[1], "site_type": r[2], "site_fs_path": r[3],
             "site_enabled": r[4]} for r in rows]


def add_site(site_url, site_fs_path, site_type=None):
    now = utc_now()
    get_connection().execute(
        "INSERT OR REPLACE INTO sites (site_url, site_type, site_fs_path, created_on, "
        "modified_on) VALUES (?, ?, ?, ?, ?)",
        (str(site_url), site_type, str(site_fs_path), now, now))
    return True
