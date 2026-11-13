import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "migration_tool.py"


class Runner:
    def __init__(self, workdir: Path):
        self.workdir = workdir
        self.db = workdir / "app.db"
        self._n = 0

    def write_migration(self, data, name=None):
        self._n += 1
        path = self.workdir / (name or f"migration_{self._n}.json")
        if isinstance(data, str):
            path.write_text(data)
        else:
            path.write_text(json.dumps(data))
        return path

    def run(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *[str(a) for a in args]],
            cwd=str(self.workdir),
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )

    def migrate(self, data, db=None):
        path = self.write_migration(data)
        return self.run("migrate", path, db or self.db)

    def migrate_ok(self, data, db=None):
        res = self.migrate(data, db)
        assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
        return res

    def connect(self, db=None):
        return sqlite3.connect(str(db or self.db))

    def columns(self, table, db=None):
        con = self.connect(db)
        try:
            rows = con.execute(f'PRAGMA table_info("{table}")').fetchall()
        finally:
            con.close()
        # cid, name, type, notnull, dflt_value, pk
        return {r[1]: {"type": r[2], "notnull": r[3], "default": r[4], "pk": r[5]} for r in rows}

    def tables(self, db=None):
        con = self.connect(db)
        try:
            return {
                r[0]
                for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        finally:
            con.close()

    def query(self, sql, params=(), db=None):
        con = self.connect(db)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()


def parse_jsonl(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)
