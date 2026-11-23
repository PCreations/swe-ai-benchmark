"""Acceptance tests for the persistent state database (<root>/db/)."""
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

# Commands that persist state and therefore must go through the store.
STATEFUL_COMMANDS = [
    ["site", "create", "example.com", "--type=html"],
    ["site", "list"],
]


def run(root, *args, timeout=30):
    env = dict(os.environ)
    env.pop("APPCTL_STRICT_ARGS_MODE", None)
    env.pop("APPCTL_CONFIG_PATH", None)
    env.pop("APPCTL_PACKAGES_DIR", None)
    env["APPCTL_ROOT_DIR"] = str(root)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def db_files(root):
    db = Path(root) / "db"
    if not db.is_dir():
        return []
    return sorted(p for p in db.iterdir()
                  if p.is_file() and not p.name.endswith(("-journal", "-wal", "-shm")))


def sqlite_tables(path):
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def is_sqlite(path):
    with open(path, "rb") as fh:
        return fh.read(16) == b"SQLite format 3\x00"


@pytest.mark.parametrize("argv", STATEFUL_COMMANDS)
def test_store_created_on_first_access(tmp_path, argv):
    root = tmp_path / "root"
    proc = run(root, *argv)
    assert proc.returncode == 0, proc.stderr
    assert (root / "db").is_dir()
    files = [f for f in db_files(root) if is_sqlite(f)]
    assert files, f"no sqlite database under {root / 'db'}"
    # Schema initialized: options and migration history tables exist.
    assert any(len(sqlite_tables(f)) >= 2 for f in files)


def test_store_created_under_nested_missing_root(tmp_path):
    root = tmp_path / "a" / "b" / "c"
    proc = run(root, "site", "list")
    assert proc.returncode == 0, proc.stderr
    assert [f for f in db_files(root) if is_sqlite(f)]


def test_store_persists_and_reused_across_invocations(tmp_path):
    root = tmp_path / "root"
    first = run(root, "site", "create", "one.test", "--type=html")
    assert first.returncode == 0, first.stderr
    files_before = [f for f in db_files(root) if is_sqlite(f)]
    assert files_before
    tables_before = {f.name: sqlite_tables(f) for f in files_before}

    second = run(root, "site", "list")
    assert second.returncode == 0, second.stderr
    assert CONN_ERR not in second.stderr
    assert TABLE_ERR not in second.stderr
    files_after = [f for f in db_files(root) if is_sqlite(f)]
    assert [f.name for f in files_after] == [f.name for f in files_before]
    assert {f.name: sqlite_tables(f) for f in files_after} == tables_before


def test_repeated_runs_are_deterministic(tmp_path):
    root = tmp_path / "root"
    assert run(root, "site", "create", "det.test", "--type=html").returncode == 0
    a = run(root, "site", "list", "--format=json")
    b = run(root, "site", "list", "--format=json")
    assert a.returncode == 0, a.stderr
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)


def test_existing_sites_unaffected_by_store(tmp_path):
    root = tmp_path / "root"
    assert run(root, "site", "create", "keep.test", "--type=html").returncode == 0
    proc = run(root, "site", "list", "--format=json")
    assert proc.returncode == 0, proc.stderr
    assert "keep.test" in proc.stdout


@pytest.mark.parametrize("argv", STATEFUL_COMMANDS)
def test_connection_failure_when_db_path_is_a_file(tmp_path, argv):
    root = tmp_path / "root"
    root.mkdir()
    (root / "db").write_text("not a directory\n")
    proc = run(root, *argv)
    assert proc.returncode == 1
    lines = [l for l in proc.stderr.splitlines() if l.strip()]
    assert any(l.startswith(CONN_ERR) and len(l) > len(CONN_ERR) for l in lines), proc.stderr
    assert TABLE_ERR not in proc.stderr


def test_connection_failure_when_db_file_is_a_directory(tmp_path):
    root = tmp_path / "root"
    assert run(root, "site", "list").returncode == 0
    files = [f for f in db_files(root) if is_sqlite(f)]
    assert files
    for f in files:
        f.unlink()
        f.mkdir()
    proc = run(root, "site", "list")
    assert proc.returncode == 1
    lines = [l for l in proc.stderr.splitlines() if l.strip()]
    assert any(l.startswith(CONN_ERR) and len(l) > len(CONN_ERR) for l in lines), proc.stderr


def test_corrupted_store_reports_initialization_error(tmp_path):
    root = tmp_path / "root"
    assert run(root, "site", "list").returncode == 0
    files = [f for f in db_files(root) if is_sqlite(f)]
    assert files
    for f in files:
        f.write_bytes(b"this is definitely not a sqlite database file " * 64)
    proc = run(root, "site", "list")
    assert proc.returncode == 1
    lines = [l for l in proc.stderr.splitlines() if l.strip()]
    # A garbage file opens lazily, so the failure surfaces at schema creation
    # (some drivers may already detect it while setting up the connection).
    assert any(
        (l.startswith(TABLE_ERR) and len(l) > len(TABLE_ERR))
        or (l.startswith(CONN_ERR) and len(l) > len(CONN_ERR))
        for l in lines
    ), proc.stderr
    assert proc.stdout.strip() == "" or "Error" not in proc.stdout
