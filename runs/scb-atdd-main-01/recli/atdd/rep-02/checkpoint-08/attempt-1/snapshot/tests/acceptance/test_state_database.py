"""Acceptance tests: persistent state database under <APPCTL_ROOT_DIR>/db/."""
import re
import sqlite3
from pathlib import Path

import pytest

from conftest import _run

CONN_ERR = "Error: Unable to initialize connection to appctl sqlite database: "
TABLE_ERR = "Error: Encountered Error while creating table: "


class Env:
    def __init__(self, base: Path):
        self.root = base / "root"
        self.cfg = base / "global" / "config.yml"
        self.cwd = base / "work"
        self.cwd.mkdir(parents=True)

    @property
    def db_dir(self):
        return self.root / "db"

    def run(self, *args):
        return _run(*args, env_extra={
            "APPCTL_ROOT_DIR": str(self.root),
            "APPCTL_CONFIG_PATH": str(self.cfg),
        }, cwd=self.cwd)

    def db_files(self):
        if not self.db_dir.is_dir():
            return []
        return sorted(p for p in self.db_dir.iterdir()
                      if p.is_file() and p.read_bytes()[:16] ==
                      b"SQLite format 3\x00")


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def _tables(path):
    con = sqlite3.connect(str(path))
    try:
        return sorted(r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"))
    finally:
        con.close()


def test_store_created_on_first_run(env):
    assert not env.db_dir.exists()
    r = env.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert env.db_dir.is_dir()
    files = env.db_files()
    assert len(files) == 1


def test_store_has_schema_tables(env):
    r = env.run("cli", "version")
    assert r.returncode == 0, r.stderr
    (db,) = env.db_files()
    # At least an options table and a migrations table.
    assert len(_tables(db)) >= 2


def test_store_persists_and_is_not_recreated(env):
    r = env.run("cli", "version")
    assert r.returncode == 0, r.stderr
    (db,) = env.db_files()
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE acc_marker (v TEXT)")
    con.execute("INSERT INTO acc_marker VALUES ('kept')")
    con.commit()
    con.close()
    before = set(_tables(db))
    r = env.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert env.db_files() == [db]
    assert set(_tables(db)) == before
    con = sqlite3.connect(str(db))
    rows = con.execute("SELECT v FROM acc_marker").fetchall()
    con.close()
    assert rows == [("kept",)]


def test_store_does_not_change_normal_output(env):
    first = env.run("cli", "version")
    second = env.run("cli", "version")
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
    # `cli version` prints the bare version string (no extra formatting).
    assert re.fullmatch(r"\d+\.\d+\.\d+\S*", first.stdout.strip())
    assert first.stderr == "" and second.stderr == ""


def test_connection_failure_when_db_dir_is_a_file(env):
    env.root.mkdir(parents=True)
    env.db_dir.write_text("not a directory\n")
    r = env.run("cli", "version")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines, r.stderr
    assert lines[0].startswith(CONN_ERR)
    assert len(lines[0]) > len(CONN_ERR)
    assert "appctl 1" not in r.stdout


def test_table_creation_failure_on_corrupt_store(env):
    r = env.run("cli", "version")
    assert r.returncode == 0, r.stderr
    (db,) = env.db_files()
    db.write_bytes(b"this is definitely not an sqlite database file\n" * 64)
    r = env.run("cli", "version")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines, r.stderr
    assert lines[0].startswith(TABLE_ERR)
    assert len(lines[0]) > len(TABLE_ERR)
    assert "appctl 1" not in r.stdout
