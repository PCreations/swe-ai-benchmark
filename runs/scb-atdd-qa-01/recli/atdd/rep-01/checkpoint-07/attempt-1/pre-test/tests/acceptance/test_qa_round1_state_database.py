"""QA round 1 (checkpoint: persistent state database).

QA saw no store file under <APPCTL_ROOT_DIR>/db (`assert []`) in every
scenario, and the connection-failure scenario printed the root usage text
and exited 0. QA's invocations do not go through a stateful command: the
bare tool (root usage) and help-only invocations (`help`, a command group
such as `cli`) never opened the store.

Spec: "On first access, if the store does not exist, the implementation must
create it" and the connection/table-creation failures must exit 1. The store
is part of the tool's bootstrap, so it must be initialized on every
invocation, including the bare one, `help`, and group help output.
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

# Invocations that only print usage/help.
HELP_INVOCATIONS = [
    [],
    ["help"],
    ["cli"],
    ["help", "site"],
]


def run(root, *args, timeout=30):
    env = dict(os.environ)
    for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_PACKAGES_DIR",
              "APPCTL_RUNTIME_ALIAS", "APPCTL_CACHE_DIR"):
        env.pop(k, None)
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


def store_files(root):
    db = Path(root) / "db"
    if not db.is_dir():
        return []
    return sorted(p for p in db.iterdir()
                  if p.is_file() and not p.name.endswith(("-journal", "-wal", "-shm")))


def tables(path):
    conn = sqlite3.connect(str(path))
    try:
        return sorted(r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'").fetchall())
    finally:
        conn.close()


def columns(path, table):
    conn = sqlite3.connect(str(path))
    try:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    finally:
        conn.close()


def has_err(stderr, prefix):
    return any(l.startswith(prefix) and len(l) > len(prefix) for l in stderr.splitlines())


@pytest.mark.parametrize("argv", HELP_INVOCATIONS, ids=lambda a: " ".join(a) or "bare")
def test_store_auto_created_with_tables_on_any_invocation(tmp_path, argv):
    root = tmp_path / "root"
    proc = run(root, *argv)
    assert proc.returncode == 0, proc.stderr
    files = store_files(root)
    assert files, f"Expected a persistence store file under {root / 'db'}"
    assert len(files) == 1
    assert len(tables(files[0])) >= 2, tables(files[0])


def test_store_has_option_and_migration_tables_after_bare_run(tmp_path):
    root = tmp_path / "root"
    assert run(root).returncode == 0
    files = store_files(root)
    assert files, f"Expected a persistence store file under {root / 'db'}"
    found = tables(files[0])
    # One table stores key/value options, another the migration history
    # (identifier, category and applied time).
    kv = [t for t in found if len(columns(files[0], t)) == 2]
    hist = [t for t in found if len(columns(files[0], t)) >= 3]
    assert kv and hist, found


def test_existing_empty_store_file_gets_required_tables(tmp_path):
    root = tmp_path / "root"
    assert run(root).returncode == 0
    files = store_files(root)
    assert files, f"Expected a persistence store file under {root / 'db'}"
    files[0].write_bytes(b"")
    assert run(root).returncode == 0
    assert len(tables(files[0])) >= 2


def test_bare_run_with_db_path_as_file_reports_connection_error(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "db").write_text("not a directory\n")
    proc = run(root)
    assert proc.returncode == 1, proc.stdout
    assert has_err(proc.stderr, CONN_ERR), proc.stderr


def test_help_with_db_path_as_file_reports_connection_error(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "db").write_text("not a directory\n")
    proc = run(root, "help")
    assert proc.returncode == 1, proc.stdout
    assert has_err(proc.stderr, CONN_ERR), proc.stderr


def test_bare_run_with_corrupted_store_reports_table_error(tmp_path):
    root = tmp_path / "root"
    assert run(root).returncode == 0
    files = store_files(root)
    assert files, f"Expected a persistence store file under {root / 'db'}"
    files[0].write_bytes(b"this is definitely not a sqlite database file " * 64)
    proc = run(root)
    assert proc.returncode == 1, proc.stdout
    assert has_err(proc.stderr, TABLE_ERR) or has_err(proc.stderr, CONN_ERR), proc.stderr
