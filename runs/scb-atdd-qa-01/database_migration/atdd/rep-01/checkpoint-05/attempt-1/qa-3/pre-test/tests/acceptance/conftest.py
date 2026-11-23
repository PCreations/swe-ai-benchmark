import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "migration_tool.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


def run_tool(args, cwd):
    proc = subprocess.run(
        [sys.executable, str(TOOL), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    return Result(proc)


@pytest.fixture
def workdir(tmp_path):
    return tmp_path


@pytest.fixture
def migrate(workdir):
    """Write a migration dict to a file and run the tool against db 'app.db'."""
    counter = {"n": 0}

    def _migrate(migration, db="app.db"):
        counter["n"] += 1
        path = workdir / f"migration_{counter['n']}.json"
        if isinstance(migration, str):
            path.write_text(migration)
        else:
            path.write_text(json.dumps(migration))
        return run_tool(["migrate", path, workdir / db], workdir)

    return _migrate


def table_info(db_path, table):
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    finally:
        conn.close()
    # (cid, name, type, notnull, dflt_value, pk)
    return rows


def tables(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()


def query(db_path, sql, params=()):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def execute(db_path, sql, params=()):
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()
