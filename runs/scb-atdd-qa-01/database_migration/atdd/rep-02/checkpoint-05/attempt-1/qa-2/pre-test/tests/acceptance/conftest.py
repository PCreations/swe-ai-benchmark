import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "migration_tool.py"
TIMEOUT = 30


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


class Workspace:
    def __init__(self, path: Path):
        self.path = path
        self.db = path / "app.db"
        self._n = 0

    def write_migration(self, data, name=None):
        self._n += 1
        p = self.path / (name or f"migration_{self._n}.json")
        if isinstance(data, str):
            p.write_text(data)
        else:
            p.write_text(json.dumps(data))
        return p

    def run(self, *args):
        proc = subprocess.run(
            [sys.executable, str(TOOL), *[str(a) for a in args]],
            cwd=str(self.path),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    def migrate(self, data, db=None):
        mig = self.write_migration(data)
        return self.run("migrate", mig, db or self.db)

    def connect(self):
        return sqlite3.connect(str(self.db))

    def query(self, sql, params=()):
        con = self.connect()
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()

    def columns(self, table):
        con = self.connect()
        try:
            rows = con.execute(
                "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info(?)",
                (table,),
            ).fetchall()
        finally:
            con.close()
        return {r[0]: {"type": r[1], "notnull": r[2], "default": r[3], "pk": r[4]} for r in rows}

    def tables(self):
        return {
            r[0]
            for r in self.query("SELECT name FROM sqlite_master WHERE type='table'")
        }

    def applied_versions(self):
        if "_migrations" not in self.tables():
            return []
        return [r[0] for r in self.query("SELECT version FROM _migrations ORDER BY version")]


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path)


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
