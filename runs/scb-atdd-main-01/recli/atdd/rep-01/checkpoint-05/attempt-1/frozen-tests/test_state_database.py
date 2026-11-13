"""Acceptance tests: persistent state database under <APPCTL_ROOT_DIR>/db/.

Assumptions (the spec defines no CLI for options/migrations, so only the
store's existence and its failure modes are externally observable):
  - The store is opened during bootstrap of every invocation (e.g. `cli version`).
  - The store is a SQLite database file located directly inside <root>/db/
    (file name not assumed).
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

CONN_ERR = "Error: Unable to initialize connection to appctl sqlite database: "
TABLE_ERR = "Error: Encountered Error while creating table: "
SQLITE_HEADER = b"SQLite format 3\x00"

IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "approot"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    e = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    e["APPCTL_ROOT_DIR"] = str(root)
    e["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    e["HOME"] = str(home)
    return e


def run(env, *args, cwd):
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )


def db_dir(env):
    return Path(env["APPCTL_ROOT_DIR"]) / "db"


def sqlite_files(env):
    d = db_dir(env)
    if not d.is_dir():
        return []
    found = []
    for p in sorted(d.iterdir()):
        if p.is_file():
            with open(p, "rb") as fh:
                if fh.read(16) == SQLITE_HEADER:
                    found.append(p)
    return found


def tables(path):
    con = sqlite3.connect(str(path))
    try:
        return sorted(r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"))
    finally:
        con.close()


def test_store_created_on_first_invocation(env, tmp_path):
    assert not db_dir(env).exists()
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert db_dir(env).is_dir()
    files = sqlite_files(env)
    assert len(files) >= 1
    assert any(tables(f) for f in files), "store should contain schema tables"


def test_store_creation_does_not_pollute_output(env, tmp_path):
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 0
    r2 = run(env, "cli", "version", cwd=tmp_path)
    assert r2.returncode == 0
    assert r.stdout == r2.stdout
    assert "sqlite" not in r.stderr.lower()
    assert "Error" not in r.stderr


def test_store_persists_across_invocations(env, tmp_path):
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    files = sqlite_files(env)
    assert files
    target = files[0]
    before = tables(target)
    con = sqlite3.connect(str(target))
    con.execute("CREATE TABLE acceptance_sentinel (v TEXT)")
    con.execute("INSERT INTO acceptance_sentinel VALUES ('keep-me')")
    con.commit()
    con.close()

    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert target.exists()
    after = tables(target)
    assert "acceptance_sentinel" in after
    for t in before:
        assert t in after
    con = sqlite3.connect(str(target))
    rows = con.execute("SELECT v FROM acceptance_sentinel").fetchall()
    con.close()
    assert rows == [("keep-me",)]


def test_store_schema_is_stable_across_runs(env, tmp_path):
    for _ in range(3):
        r = run(env, "cli", "version", cwd=tmp_path)
        assert r.returncode == 0, r.stderr
    files = sqlite_files(env)
    assert files
    first = {f.name: tables(f) for f in files}
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert {f.name: tables(f) for f in sqlite_files(env)} == first


def test_store_works_with_other_commands(env, tmp_path):
    r = run(env, "site", "create", "example", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'example' (type: standard)." in r.stdout
    assert sqlite_files(env)


def test_connection_failure_when_db_path_is_a_file(env, tmp_path):
    db_dir(env).write_text("not a directory\n")
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 1
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert any(l.startswith(CONN_ERR) and len(l) > len(CONN_ERR) for l in lines), r.stderr
    assert TABLE_ERR not in r.stderr


def test_connection_failure_does_not_run_command(env, tmp_path):
    db_dir(env).write_text("x")
    r = run(env, "site", "create", "example", cwd=tmp_path)
    assert r.returncode == 1
    assert CONN_ERR in r.stderr
    assert "Success" not in r.stdout


@pytest.mark.skipif(IS_ROOT, reason="root bypasses directory permissions")
def test_connection_failure_when_db_dir_unwritable(env, tmp_path):
    d = db_dir(env)
    d.mkdir()
    os.chmod(d, 0o500)
    try:
        r = run(env, "cli", "version", cwd=tmp_path)
    finally:
        os.chmod(d, 0o700)
    assert r.returncode == 1
    assert any(l.startswith(CONN_ERR) for l in r.stderr.splitlines()), r.stderr


def test_table_creation_failure_on_corrupt_store(env, tmp_path):
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    files = sqlite_files(env)
    assert files
    for p in sorted(db_dir(env).iterdir()):
        if p.is_file():
            if p in files:
                p.write_bytes(b"this is definitely not a sqlite database file " * 64)
            else:
                p.unlink()
    r = run(env, "cli", "version", cwd=tmp_path)
    assert r.returncode == 1
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert any(l.startswith(TABLE_ERR) and len(l) > len(TABLE_ERR) for l in lines), r.stderr
    assert CONN_ERR not in r.stderr
