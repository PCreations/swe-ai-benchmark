"""Persistent state database (sqlite) for appctl."""

import os
import sqlite3
from datetime import datetime, timezone

DB_FILENAME = "appctl.sqlite"

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS options ("
    " key TEXT PRIMARY KEY NOT NULL,"
    " value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS migrations ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " migration TEXT NOT NULL,"
    " type TEXT NOT NULL,"
    " modified_on TEXT NOT NULL,"
    " UNIQUE (migration, type))",
)


class DBError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.message = message
        self.code = code
        self.sensitive = False


def db_dir():
    import appctl_config
    return os.path.join(appctl_config.root_dir(), "db")


def db_path():
    return os.path.join(db_dir(), DB_FILENAME)


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _details(e):
    return str(e) or e.__class__.__name__


class Database:
    def __init__(self, path=None):
        self.path = path or db_path()
        self.conn = None

    def connect(self):
        if self.conn is not None:
            return self
        try:
            directory = os.path.dirname(self.path)
            if directory and not os.path.isdir(directory):
                os.makedirs(directory)
            self.conn = sqlite3.connect(self.path)
        except (OSError, sqlite3.Error) as e:
            if isinstance(e, OSError) and e.strerror:
                detail = "%s: %s" % (e.strerror, e.filename or self.path)
            else:
                detail = _details(e)
            raise DBError("Error: Unable to initialize connection to appctl "
                          "sqlite database: %s" % detail)
        try:
            with self.conn:
                for stmt in SCHEMA:
                    self.conn.execute(stmt)
        except sqlite3.Error as e:
            self.close()
            raise DBError("Error: Encountered Error while creating table: %s"
                          % _details(e))
        return self

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    # ---- key/value options -------------------------------------------
    def get_option(self, key):
        self.connect()
        row = self.conn.execute(
            "SELECT value FROM options WHERE key = ?", (str(key),)).fetchone()
        if row is None:
            return False
        return str(row[0])

    def set_option(self, key, value):
        self.connect()
        with self.conn:
            self.conn.execute(
                "INSERT INTO options (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(key), str(value)))

    # ---- migrations --------------------------------------------------
    def add_migration(self, name, mtype):
        self.connect()
        with self.conn:
            self.conn.execute(
                "INSERT INTO migrations (migration, type, modified_on) "
                "VALUES (?, ?, ?) ON CONFLICT(migration, type) DO UPDATE "
                "SET modified_on = excluded.modified_on",
                (str(name), str(mtype), _utc_now()))

    def remove_migration(self, name, mtype):
        self.connect()
        with self.conn:
            self.conn.execute(
                "DELETE FROM migrations WHERE migration = ? AND type = ?",
                (str(name), str(mtype)))

    def get_migrations(self, mtype=None):
        self.connect()
        if mtype is None:
            rows = self.conn.execute(
                "SELECT migration FROM migrations ORDER BY migration, type")
        else:
            rows = self.conn.execute(
                "SELECT migration FROM migrations WHERE type = ? "
                "ORDER BY migration", (str(mtype),))
        return [r[0] for r in rows]

    def is_migrated(self, name, mtype):
        self.connect()
        row = self.conn.execute(
            "SELECT 1 FROM migrations WHERE migration = ? AND type = ?",
            (str(name), str(mtype))).fetchone()
        return row is not None


_DB = None


def get_db():
    global _DB
    if _DB is None:
        _DB = Database()
    return _DB.connect()
