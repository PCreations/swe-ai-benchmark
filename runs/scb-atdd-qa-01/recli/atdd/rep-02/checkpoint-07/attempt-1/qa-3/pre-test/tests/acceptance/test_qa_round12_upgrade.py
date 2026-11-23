"""QA round 12: upgrade infrastructure on a fresh install / bare invocation.

QA's failing scenarios (disk space, image pulls, pull failure, rollback)
ran the bare `appctl` command (help output, exit 0) against a state with no
recorded tool version, i.e. a first run. A missing recorded version is a
version change: the full upgrade flow (disk space check before any
mutation, image pulls, finalization) must run, not only migrations.

QA also reads/writes migration history through a `timestamp` column of the
`migrations` table ("a record ... with its type and current timestamp").
"""
import re
import sqlite3

from test_upgrade_infrastructure import (_setup, _run, _db, _calls, _pulls,
                                         _clear_log, _options,
                                         _small_filesystem_dir, PULL_ERR_RE,
                                         UPGRADE_ERR, OLD_VERSION)
from test_upgrade_migrations import _add

import pytest


def _bare(work, env, **extra):
    return _run(work, env, **extra)


# --------------------------------------------------------------------------
# Fresh install runs the image part of the upgrade
# --------------------------------------------------------------------------

def test_fresh_install_bare_command_pulls_images_sequentially(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _bare(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    pulls = _pulls(_calls(tmp_path))
    assert pulls, _calls(tmp_path)
    assert not (tmp_path / "pull_overlap").exists()


def test_fresh_install_pull_failure_reports_error(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _bare(work, env, FAKE_FAIL_PULL="1")
    assert r.returncode == 1, r.stdout + r.stderr
    assert PULL_ERR_RE.search(r.stderr), r.stderr
    assert UPGRADE_ERR in r.stderr, r.stderr


# --------------------------------------------------------------------------
# Disk space check on a fresh install, before any mutation
# --------------------------------------------------------------------------

def test_fresh_install_low_runtime_disk_blocks_upgrade(tmp_path):
    small = _small_filesystem_dir()
    if small is None:
        pytest.skip("no filesystem with less than 5 GiB free available")
    root, work, env = _setup(tmp_path)
    packages = tmp_path / "packages"
    log = tmp_path / "mig.log"
    env["APPCTL_PACKAGES_DIR"] = str(packages)
    r = _bare(work, env, FAKE_DATA_ROOT=small)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "5GB" in r.stderr, r.stderr
    assert _pulls(_calls(tmp_path)) == [], _calls(tmp_path)
    # Nothing was finalized: a later run with enough space still upgrades.
    _clear_log(tmp_path)
    r = _bare(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _pulls(_calls(tmp_path)), _calls(tmp_path)
    assert not log.exists()


def test_fresh_install_pull_failure_rolls_back_migrations(tmp_path):
    """A failure later in the upgrade restores the pre-upgrade state:
    completed migrations are undone in strict reverse order and their
    history records removed."""
    root, work, env = _setup(tmp_path)
    packages = tmp_path / "packages"
    log = tmp_path / "mig.log"
    _add(packages, "alpha", "db", "001_a", log)
    _add(packages, "alpha", "db", "002_b", log)
    env["APPCTL_PACKAGES_DIR"] = str(packages)
    r = _bare(work, env, FAKE_FAIL_PULL="1")
    assert r.returncode == 1, r.stdout + r.stderr
    assert UPGRADE_ERR in r.stderr, r.stderr
    assert log.read_text().splitlines() == [
        "up alpha:001_a", "up alpha:002_b",
        "down alpha:002_b", "down alpha:001_a"]
    con = sqlite3.connect(str(_db(root)))
    try:
        assert con.execute("SELECT COUNT(*) FROM migrations").fetchone() \
            == (0,)
    finally:
        con.close()


# --------------------------------------------------------------------------
# Migration history: timestamp column
# --------------------------------------------------------------------------

def test_migration_record_has_timestamp_column(tmp_path):
    root, work, env = _setup(tmp_path)
    packages = tmp_path / "packages"
    log = tmp_path / "mig.log"
    _add(packages, "alpha", "db", "001_a", log)
    env["APPCTL_PACKAGES_DIR"] = str(packages)
    r = _bare(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    con = sqlite3.connect(str(_db(root)))
    try:
        rows = con.execute(
            "SELECT migration, type, timestamp FROM migrations").fetchall()
    finally:
        con.close()
    assert len(rows) == 1, rows
    migration, type_, ts = rows[0]
    assert "001_a" in migration and "alpha" in migration, rows
    assert type_ == "db"
    assert re.search(r"\d{4}-\d{2}-\d{2}", str(ts)), ts


def test_history_row_inserted_with_timestamp_is_excluded(tmp_path):
    root, work, env = _setup(tmp_path)
    packages = tmp_path / "packages"
    log = tmp_path / "mig.log"
    _add(packages, "alpha", "db", "001_a", log)
    env["APPCTL_PACKAGES_DIR"] = str(packages)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    version = r.stdout.split()[1]
    con = sqlite3.connect(str(_db(root)))
    try:
        (ident, type_), = con.execute(
            "SELECT migration, type FROM migrations").fetchall()
        con.execute("DELETE FROM migrations")
        con.execute("INSERT INTO migrations (migration, type, timestamp) "
                    "VALUES (?, ?, ?)", (ident, type_, "2020-01-01 00:00:00"))
        con.execute("UPDATE options SET value = ? WHERE value = ?",
                    (OLD_VERSION, version))
        con.commit()
    finally:
        con.close()
    r = _bare(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().splitlines() == ["up alpha:001_a"]
