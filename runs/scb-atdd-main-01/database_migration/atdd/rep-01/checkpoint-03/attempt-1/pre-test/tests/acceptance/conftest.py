import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "migration_tool.py"


class Runner:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.db = tmp_path / "app.db"
        self.counter = 0

    def write(self, migration):
        self.counter += 1
        p = self.tmp / f"migration_{self.counter}.json"
        if isinstance(migration, str):
            p.write_text(migration)
        else:
            p.write_text(json.dumps(migration))
        return p

    def run_args(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *map(str, args)],
            capture_output=True, text=True, timeout=30, cwd=str(self.tmp),
        )

    def migrate(self, migration, db=None):
        p = self.write(migration)
        return self.run_args("migrate", p, db or self.db)

    def events(self, result):
        return [json.loads(l) for l in result.stdout.splitlines() if l.strip()]

    def connect(self):
        return sqlite3.connect(str(self.db))

    def columns(self, table):
        con = self.connect()
        try:
            return con.execute(f'PRAGMA table_info("{table}")').fetchall()
        finally:
            con.close()

    def tables(self):
        con = self.connect()
        try:
            return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()

    def migrations(self):
        con = self.connect()
        try:
            return con.execute("SELECT version, description FROM _migrations ORDER BY version").fetchall()
        finally:
            con.close()


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)


USERS_V1 = {
    "version": 1,
    "description": "Create users table",
    "operations": [
        {
            "type": "create_table",
            "table": "users",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "email", "type": "TEXT", "not_null": True, "unique": True},
                {"name": "name", "type": "TEXT", "not_null": True},
            ],
        }
    ],
}
