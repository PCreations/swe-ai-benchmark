"""Persistent state database (SQLite store under <APPCTL_ROOT_DIR>/db/).

The store has no dedicated CLI command; it is observable through the files it
creates under `<APPCTL_ROOT_DIR>/db/` and through the initialization error
messages. Tests treat a regular command invocation (`cli version`,
`cli info`) as a "first access" of the store.
"""
import os
import sqlite3
from pathlib import Path

import pytest

SQLITE_HEADER = b"SQLite format 3\x00"
CONN_ERR = "Error: Unable to initialize connection to appctl sqlite database: "
TABLE_ERR = "Error: Encountered Error while creating table: "


def _env(tmp_path):
    root = tmp_path / "appctl_root"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    return root, {
        "APPCTL_ROOT_DIR": str(root),
        "HOME": str(home),
    }


def _db_files(root):
    d = root / "db"
    return sorted(
        p for p in d.iterdir()
        if p.is_file() and p.read_bytes()[:16] == SQLITE_HEADER
    )


def _columns(path):
    con = sqlite3.connect(str(path))
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {t: [r[1] for r in con.execute('PRAGMA table_info("%s")' % t)]
                for t in tables}
    finally:
        con.close()


@pytest.mark.parametrize("cmd", [["cli", "version"], ["cli", "info"]])
def test_store_created_on_first_access(run, tmp_path, cmd):
    root, env = _env(tmp_path)
    assert not (root / "db").exists()
    res = run(*cmd, env_extra=env)
    assert res.returncode == 0, res.stderr
    assert (root / "db").is_dir()
    files = _db_files(root)
    assert len(files) == 1, list((root / "db").iterdir())


def test_store_has_options_and_migrations_tables(run, tmp_path):
    root, env = _env(tmp_path)
    res = run("cli", "version", env_extra=env)
    assert res.returncode == 0, res.stderr
    schema = _columns(_db_files(root)[0])
    assert len(schema) >= 2, schema
    # Migration history keeps the time it was applied in `modified_on`.
    assert any("modified_on" in cols for cols in schema.values()), schema


def test_store_persists_across_invocations(run, tmp_path):
    root, env = _env(tmp_path)
    assert run("cli", "version", env_extra=env).returncode == 0
    path = _db_files(root)[0]
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE test_marker (v TEXT)")
    con.execute("INSERT INTO test_marker VALUES ('kept')")
    con.commit()
    con.close()
    before = _columns(path)

    res = run("cli", "version", env_extra=env)
    assert res.returncode == 0, res.stderr
    assert res.stdout.startswith("appctl ")
    assert _db_files(root) == [path]
    assert _columns(path) == before
    con = sqlite3.connect(str(path))
    try:
        assert con.execute("SELECT v FROM test_marker").fetchall() == [("kept",)]
    finally:
        con.close()


def test_existing_empty_db_dir_is_used(run, tmp_path):
    root, env = _env(tmp_path)
    (root / "db").mkdir()
    res = run("cli", "version", env_extra=env)
    assert res.returncode == 0, res.stderr
    assert len(_db_files(root)) == 1


def test_connection_failure_reports_error(run, tmp_path):
    root, env = _env(tmp_path)
    # A regular file where the db directory should be: the store cannot be
    # created/opened.
    (root / "db").write_text("not a directory")
    res = run("cli", "version", env_extra=env)
    assert res.returncode == 1
    assert res.stdout == ""
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert any(l.startswith(CONN_ERR) and len(l) > len(CONN_ERR)
               for l in lines), res.stderr
    assert TABLE_ERR not in res.stderr


def test_table_creation_failure_reports_error(run, tmp_path):
    root, env = _env(tmp_path)
    assert run("cli", "version", env_extra=env).returncode == 0
    path = _db_files(root)[0]
    # Corrupt the store: opening the file still works, but creating the
    # schema fails ("file is not a database").
    for p in (root / "db").iterdir():
        if p.is_file() and p != path:
            p.unlink()
    path.write_bytes(b"this is definitely not an sqlite database file\n" * 64)
    res = run("cli", "version", env_extra=env)
    assert res.returncode == 1
    assert res.stdout == ""
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert any(l.startswith(TABLE_ERR) and len(l) > len(TABLE_ERR)
               for l in lines), res.stderr
    assert CONN_ERR not in res.stderr


def test_runs_are_deterministic_for_db_state(run, tmp_path):
    outs = []
    for i in range(2):
        sub = tmp_path / ("r%d" % i)
        sub.mkdir()
        root, env = _env(sub)
        res = run("cli", "version", env_extra=env)
        assert res.returncode == 0, res.stderr
        outs.append((res.stdout, res.stderr, _columns(_db_files(root)[0])))
    assert outs[0] == outs[1]
