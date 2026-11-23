"""QA round (checkpoint: version upgrade infrastructure).

QA observed, for every upgrade scenario, that the tool printed its usage
listing and exited 0 without running anything: no migration ran, no migration
history row was written, the disk space check never blocked anything, and the
fake container runtime was never invoked (its call log was never created).
QA's scenarios start from a *fresh* state: no tool version has been recorded
yet, and the tool is invoked without a command (``appctl``). A missing
recorded version is a version change (nothing -> current version), so the
upgrade flow (disk check, migrations, image pulls, finalization) must run.
The current code only records the version in that case.

QA also reads migration history ordered by an ``id`` column
(``sqlite3.OperationalError: no such column: id``): the ``migrations`` table
must have an ``id`` column that increases in execution order.

These tests reuse the fake runtime / df / migration conventions pinned in
``test_upgrade_infrastructure.py``, but never pre-seed the state database.
"""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_upgrade_infrastructure as base  # noqa: E402

GLOBAL_IMAGE = base.GLOBAL_IMAGE

# df fake that reports an exact amount of free space (in 1K blocks) for paths
# containing the FAKE_DF_EXACT_PATH substring, 100 GiB otherwise.
FAKE_DF_EXACT = r'''#!{python}
import os, sys
log = {log!r}
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join(["df"] + args) + "\n")
paths = [a for a in args if not a.startswith("-")]
path = paths[-1] if paths else "/"
avail = 100 * 1024 * 1024
target = os.environ.get("FAKE_DF_EXACT_PATH")
if target and target in path:
    avail = int(os.environ["FAKE_DF_EXACT_KB"])
print("Filesystem 1024-blocks Used Available Capacity Mounted on")
print("/dev/fake %d %d %d 50%% /" % (avail * 2, avail, avail))
'''


@pytest.fixture
def fresh(tmp_path):
    # No version recorded, no database created beforehand.
    e = base.Env(tmp_path)
    assert not e.db.exists()
    return e


def run_bare(e, extra=None):
    """`appctl` without any command, as QA invokes it."""
    return e.run(extra=extra)


def test_fresh_state_runs_pending_migration_and_records_it(fresh):
    fresh.migration("alpha", "db", "001_init")
    proc = run_bare(fresh)
    assert proc.returncode == 0, proc.stderr
    assert fresh.mig_events() == ["up alpha:db:001_init"]
    recs = fresh.records("db")
    assert len(recs) == 1, recs
    assert "001_init" in recs[0][0] and "alpha" in recs[0][0]
    assert recs[0][2]
    assert fresh.stored_version() == base.tool_version()


def test_fresh_state_second_run_does_not_duplicate_history(fresh):
    fresh.migration("alpha", "db", "001_init")
    assert run_bare(fresh).returncode == 0
    assert len(fresh.records()) == 1, "Expected one history row after the first run"
    proc = run_bare(fresh)
    assert proc.returncode == 0, proc.stderr
    assert fresh.mig_events() == ["up alpha:db:001_init"]
    assert len(fresh.records()) == 1


def test_migrations_table_has_id_in_ascending_execution_order(fresh):
    fresh.migration("beta", "db", "20240102_second")
    fresh.migration("alpha", "db", "20240103_third")
    fresh.migration("alpha", "db", "20240101_first")
    proc = run_bare(fresh)
    assert proc.returncode == 0, proc.stderr
    conn = sqlite3.connect(str(fresh.db))
    try:
        rows = conn.execute("SELECT id, migration, type FROM migrations "
                            "ORDER BY id").fetchall()
    finally:
        conn.close()
    stems = [r[1] for r in rows]
    assert len(stems) == 3, rows
    assert "20240101_first" in stems[0]
    assert "20240102_second" in stems[1]
    assert "20240103_third" in stems[2]
    ids = [r[0] for r in rows]
    assert len(set(ids)) == 3


@pytest.mark.parametrize("low", ["root", "docker-data"])
def test_fresh_state_low_disk_blocks_upgrade(fresh, low):
    fresh.migration("alpha", "db", "001_a")
    proc = run_bare(fresh, extra={"FAKE_DF_LOW": str(fresh.tmp / low),
                                  "FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 1, proc.stdout
    assert "5GB" in proc.stderr
    assert fresh.mig_events() == []
    assert fresh.records() == []
    calls = fresh.call_lines()
    assert not any(l.startswith("docker pull") for l in calls)
    assert not any(" prune" in l for l in calls)


def test_fresh_state_exact_5gib_threshold_allows_upgrade(fresh):
    p = fresh.bindir / "df"
    p.write_text(FAKE_DF_EXACT.format(python=sys.executable, log=str(fresh.calls)))
    p.chmod(0o755)
    fresh.migration("alpha", "db", "001_a")
    proc = run_bare(fresh, extra={"FAKE_DF_EXACT_PATH": str(fresh.root),
                                  "FAKE_DF_EXACT_KB": str(5 * 1024 * 1024)})
    assert proc.returncode == 0, proc.stderr
    assert len(fresh.records("db")) == 1


def test_fresh_state_failed_migration_rolls_back_in_reverse(fresh):
    fresh.migration("alpha", "db", "001_a")
    fresh.migration("beta", "db", "002_b")
    fresh.migration("alpha", "db", "003_fails", fail=True)
    proc = run_bare(fresh)
    assert proc.returncode == 1, proc.stdout
    assert "Error" in proc.stderr
    assert fresh.mig_events() == [
        "up alpha:db:001_a",
        "up beta:db:002_b",
        "up alpha:db:003_fails",
        "down beta:db:002_b",
        "down alpha:db:001_a",
    ]
    assert fresh.records() == []


def test_fresh_state_undo_failure_logged_and_no_undo_skipped(fresh):
    fresh.migration("alpha", "db", "001_a")
    fresh.migration("alpha", "db", "002_no_undo", has_down=False)
    fresh.migration("alpha", "db", "003_b", down_fail=True)
    fresh.migration("alpha", "db", "004_fails", fail=True)
    proc = run_bare(fresh)
    assert proc.returncode == 1, proc.stdout
    assert fresh.mig_events() == [
        "up alpha:db:001_a",
        "up alpha:db:002_no_undo",
        "up alpha:db:003_b",
        "up alpha:db:004_fails",
        "down alpha:db:003_b",
        "down alpha:db:001_a",
    ]
    assert fresh.records() == []
    assert "Traceback" not in proc.stderr


def test_fresh_state_container_migrations_after_db_migrations(fresh):
    fresh.migration("alpha", "container", "001_c")
    fresh.migration("alpha", "db", "009_d")
    proc = run_bare(fresh)
    assert proc.returncode == 0, proc.stderr
    assert fresh.mig_events() == ["up alpha:db:009_d", "up alpha:container:001_c"]
    assert len(fresh.records("db")) == 1, "DB migration must be recorded"
    assert len(fresh.records("container")) == 1


def test_fresh_state_container_migration_failure_blocks_pulls(fresh):
    fresh.migration("alpha", "container", "001_a")
    fresh.migration("beta", "container", "002_fails", fail=True)
    proc = run_bare(fresh, extra={"FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 1, proc.stdout
    assert fresh.mig_events() == [
        "up alpha:container:001_a",
        "up beta:container:002_fails",
        "down alpha:container:001_a",
    ]
    assert fresh.records("container") == []
    assert not any(l.startswith("docker pull") for l in fresh.call_lines())


def test_fresh_state_missing_images_pulled_sequentially(fresh):
    fresh.compose(base.COMPOSE)
    proc = run_bare(fresh, extra={"FAKE_MISSING_IMAGES":
                                  f"{GLOBAL_IMAGE} example/web:1.2.3"})
    assert proc.returncode == 0, proc.stderr
    calls = fresh.call_lines()
    pulls = [l for l in calls if l.startswith("docker pull")]
    assert len(pulls) == 2, calls
    assert any(GLOBAL_IMAGE in l for l in pulls)
    assert any("example/web:1.2.3" in l for l in pulls)
    assert "CONCURRENT-PULL" not in calls


def test_fresh_state_pull_failure_reports_error(fresh):
    fresh.compose(base.COMPOSE)
    proc = run_bare(fresh, extra={"FAKE_MISSING_IMAGES": "example/web:1.2.3",
                                  "FAKE_PULL_FAIL": "example/web:1.2.3"})
    assert proc.returncode == 1, proc.stdout
    assert ("Unable to pull example/web:1.2.3. Please check logs for more details."
            in proc.stderr)
