"""Persistent state store (SQLite) under <APPCTL_ROOT_DIR>/db/."""
import os
import sqlite3
from datetime import datetime, timezone

DB_FILENAME = "appctl.sqlite"

CONN_ERROR = "Error: Unable to initialize connection to appctl sqlite database: "
TABLE_ERROR = "Error: Encountered Error while creating table: "

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS options ("
    " key TEXT PRIMARY KEY NOT NULL,"
    " value TEXT NOT NULL,"
    " modified_on TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS migrations ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " migration TEXT NOT NULL,"
    " type TEXT NOT NULL,"
    " timestamp TEXT NOT NULL,"
    " UNIQUE (migration, type))",
)


class DatabaseError(Exception):
    """Raised with a fully formatted user-facing error message."""


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StateDB:
    def __init__(self, directory):
        self.directory = directory
        self.path = os.path.join(directory, DB_FILENAME) if directory else ":memory:"
        self.conn = None

    # -- setup -----------------------------------------------------------
    def connect(self):
        if self.directory is None:
            self.path = ":memory:"
            self.conn = sqlite3.connect(self.path)
            return self._create_tables()
        try:
            if os.path.exists(self.directory) and not os.path.isdir(self.directory):
                raise OSError(f"'{self.directory}' exists and is not a directory")
            os.makedirs(self.directory, exist_ok=True)
            if not os.path.exists(self.path) and not os.access(self.directory, os.W_OK):
                raise OSError(f"directory '{self.directory}' is not writable")
            if os.path.isdir(self.path):
                raise OSError(f"'{self.path}' is a directory")
            self.conn = sqlite3.connect(self.path, timeout=30)
        except (OSError, sqlite3.Error) as e:
            raise DatabaseError(CONN_ERROR + _details(e))
        return self._create_tables()

    def _create_tables(self):
        try:
            with self.conn:
                for stmt in SCHEMA:
                    self.conn.execute(stmt)
        except sqlite3.Error as e:
            self.close()
            raise DatabaseError(TABLE_ERROR + _details(e))
        return self

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
            self.conn = None

    # -- options ---------------------------------------------------------
    def get_option(self, key):
        row = self.conn.execute(
            "SELECT value FROM options WHERE key = ?", (str(key),)).fetchone()
        return False if row is None else str(row[0])

    def update_option(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT INTO options (key, value, modified_on) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "modified_on = excluded.modified_on",
                (str(key), str(value), utc_now()))

    # -- migrations ------------------------------------------------------
    def insert_migration(self, name, migration_type, timestamp=None):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO migrations (migration, type, timestamp) "
                "VALUES (?, ?, ?)",
                (str(name), str(migration_type), timestamp or utc_now()))

    def delete_migration(self, name, migration_type=None):
        with self.conn:
            if migration_type is None:
                self.conn.execute("DELETE FROM migrations WHERE migration = ?", (str(name),))
            else:
                self.conn.execute(
                    "DELETE FROM migrations WHERE migration = ? AND type = ?",
                    (str(name), str(migration_type)))

    def get_migrations(self, migration_type=None):
        if migration_type is None:
            rows = self.conn.execute(
                "SELECT migration, type, timestamp FROM migrations "
                "ORDER BY migration, type").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT migration, type, timestamp FROM migrations WHERE type = ? "
                "ORDER BY migration", (str(migration_type),)).fetchall()
        return [{"migration": m, "type": t, "timestamp": ts} for m, t, ts in rows]

    def is_migration_applied(self, name, migration_type=None):
        return any(m["migration"] == str(name) for m in self.get_migrations(migration_type))


def _details(e):
    if isinstance(e, OSError) and e.strerror:
        msg = e.strerror
        if e.filename:
            msg += f": '{e.filename}'"
        return msg
    text = str(e).strip()
    return text or e.__class__.__name__


_INSTANCE = None


def open_db(directory):
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = StateDB(directory).connect()
    return _INSTANCE


def get_db():
    return _INSTANCE
