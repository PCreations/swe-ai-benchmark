"""QA round 3 (checkpoint: version upgrade infrastructure).

QA observations reproduced here:

* The disk space error must contain the phrase ``minimum 5GB disk space``
  (lower-case "minimum", as worded by the specification); the tool printed
  ``Minimum 5GB disk space ...`` which QA's check does not accept.
* Migration scenarios (discovery/sort, record creation, batch rollback,
  container migrations, no duplicate history, 5 GiB boundary) found no
  migration at all: QA places the *tool's own* migration artifacts under the
  tool root directory (``<APPCTL_ROOT_DIR>/migrations/{db,container}/*.py``),
  which the tool never looked at (it only looked next to ``appctl.py`` and in
  extension packages).
* The runtime data-root disk check never blocked anything when the runtime's
  ``docker info`` output is the regular human-readable listing
  (``Docker Root Dir: <path>``) rather than the bare formatted value.
* No image pull happened (and a pull failure exited 0) when the runtime lists
  images in its default table layout (``REPOSITORY  TAG  IMAGE ID ...``)
  instead of honouring the ``--format`` template.

These tests reuse the fake runtime / df / migration conventions pinned in
``test_upgrade_infrastructure.py`` and start from a fresh state (no recorded
version), invoking ``appctl`` without a command, as QA does.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_upgrade_infrastructure as base  # noqa: E402

GLOBAL_IMAGE = base.GLOBAL_IMAGE
DISK_PHRASE = "minimum 5GB disk space"

INFO_TEXT_DOCKER = base.FAKE_DOCKER.replace(
    'print(os.environ.get("FAKE_DATA_ROOT", "/fake/docker-data"))',
    'print("Client:\\n Version: 24.0.7\\n\\nServer:\\n Containers: 0\\n'
    ' Docker Root Dir: " + os.environ.get("FAKE_DATA_ROOT", "/fake/docker-data")'
    ' + "\\n Debug Mode: false")',
)
assert INFO_TEXT_DOCKER != base.FAKE_DOCKER

TABLE_IMAGES_DOCKER = base.FAKE_DOCKER.replace(
    'if fmt is None or fmt.startswith("table"):', "if True:")
assert TABLE_IMAGES_DOCKER != base.FAKE_DOCKER


@pytest.fixture
def fresh(tmp_path):
    e = base.Env(tmp_path)
    assert not e.db.exists()
    return e


def install_docker(e, template):
    script = template.format(python=sys.executable, log=str(e.calls))
    for name in ("docker", "docker-compose"):
        p = e.bindir / name
        p.write_text(script)
        p.chmod(0o755)


def tool_migration(e, mtype, name, **kw):
    """A migration shipped by the tool itself, under the tool root directory."""
    e.migration("tool", mtype, name, base=e.root, **kw)


# ---------------------------------------------------------------------------
# Disk space message wording
# ---------------------------------------------------------------------------

def test_disk_space_error_mentions_minimum_5gb_lowercase(fresh):
    fresh.migration("alpha", "db", "001_init")
    proc = fresh.run(extra={"FAKE_DF_LOW": str(fresh.root)})
    assert proc.returncode == 1
    assert DISK_PHRASE in proc.stderr, proc.stderr
    assert fresh.mig_events() == []


def test_runtime_disk_space_error_mentions_minimum_5gb_lowercase(fresh):
    proc = fresh.run(extra={"FAKE_DF_LOW": "docker-data"})
    assert proc.returncode == 1
    assert DISK_PHRASE in proc.stderr, proc.stderr


# ---------------------------------------------------------------------------
# Tool migrations under the tool root directory
# ---------------------------------------------------------------------------

def test_root_dir_migrations_discovered_in_ascending_order(fresh):
    tool_migration(fresh, "db", "002_second")
    tool_migration(fresh, "db", "001_first")
    tool_migration(fresh, "db", "003_third")
    proc = fresh.run()
    assert proc.returncode == 0, proc.stderr
    assert fresh.mig_events() == ["up tool:db:001_first", "up tool:db:002_second",
                                  "up tool:db:003_third"]


def test_root_dir_migration_creates_record(fresh):
    tool_migration(fresh, "db", "001_init")
    proc = fresh.run()
    assert proc.returncode == 0, proc.stderr
    recs = fresh.records("db")
    assert len(recs) == 1, recs
    assert "001_init" in recs[0][0]
    assert recs[0][1] == "db" and recs[0][2]


def test_root_dir_migration_no_duplicate_history(fresh):
    tool_migration(fresh, "db", "001_init")
    assert fresh.run().returncode == 0
    assert len(fresh.records()) == 1
    assert fresh.run().returncode == 0
    assert len(fresh.records()) == 1
    assert fresh.mig_events() == ["up tool:db:001_init"]


def test_root_dir_migration_failure_rolls_back_batch(fresh):
    tool_migration(fresh, "db", "001_ok")
    tool_migration(fresh, "db", "002_ok")
    tool_migration(fresh, "db", "003_bad", fail=True)
    proc = fresh.run()
    assert proc.returncode == 1, proc.stdout
    assert proc.stderr.strip()
    assert fresh.mig_events() == ["up tool:db:001_ok", "up tool:db:002_ok",
                                  "up tool:db:003_bad",
                                  "down tool:db:002_ok", "down tool:db:001_ok"]
    assert fresh.records() == []


def test_root_dir_rollback_skips_missing_undo_and_continues_after_undo_failure(fresh):
    tool_migration(fresh, "db", "001_ok")
    tool_migration(fresh, "db", "002_undo_fails", down_fail=True)
    tool_migration(fresh, "db", "003_no_undo", has_down=False)
    tool_migration(fresh, "db", "004_bad", fail=True)
    proc = fresh.run()
    assert proc.returncode == 1, proc.stdout
    assert fresh.mig_events() == ["up tool:db:001_ok", "up tool:db:002_undo_fails",
                                  "up tool:db:003_no_undo", "up tool:db:004_bad",
                                  "down tool:db:002_undo_fails", "down tool:db:001_ok"]
    assert fresh.records() == []


def test_root_dir_container_migrations_after_db_migrations(fresh):
    tool_migration(fresh, "container", "001_c")
    tool_migration(fresh, "db", "001_d")
    proc = fresh.run()
    assert proc.returncode == 0, proc.stderr
    assert fresh.mig_events() == ["up tool:db:001_d", "up tool:container:001_c"]
    assert len(fresh.records("db")) == 1, "DB migration must be recorded"
    assert len(fresh.records("container")) == 1


def test_root_dir_container_migration_failure_blocks_pulls(fresh):
    tool_migration(fresh, "container", "001_bad", fail=True)
    proc = fresh.run(extra={"FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 1, proc.stdout
    assert not any(l.startswith("docker pull") for l in fresh.call_lines())


def test_root_dir_migration_runs_at_exact_5gib_boundary(fresh):
    import test_qa_round9_upgrade_fresh as r9
    df = fresh.bindir / "df"
    df.write_text(r9.FAKE_DF_EXACT.format(python=sys.executable, log=str(fresh.calls)))
    df.chmod(0o755)
    tool_migration(fresh, "db", "001_init")
    proc = fresh.run(extra={"FAKE_DF_EXACT_PATH": str(fresh.root),
                            "FAKE_DF_EXACT_KB": str(5 * 1024 * 1024)})
    assert proc.returncode == 0, proc.stderr
    assert len(fresh.records("db")) == 1


# ---------------------------------------------------------------------------
# Runtime data root reported by a human-readable `docker info`
# ---------------------------------------------------------------------------

def test_runtime_data_root_from_plain_info_output_blocks_upgrade(fresh):
    install_docker(fresh, INFO_TEXT_DOCKER)
    fresh.migration("alpha", "db", "001_init")
    proc = fresh.run(extra={"FAKE_DF_LOW": "docker-data"})
    assert proc.returncode == 1, proc.stdout
    assert DISK_PHRASE in proc.stderr, proc.stderr
    assert fresh.mig_events() == []
    assert fresh.records() == []


# ---------------------------------------------------------------------------
# Image listing in the default table layout
# ---------------------------------------------------------------------------

def test_image_pull_with_table_image_listing(fresh):
    install_docker(fresh, TABLE_IMAGES_DOCKER)
    proc = fresh.run(extra={"FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 0, proc.stderr
    pulls = [l for l in fresh.call_lines() if l.startswith("docker pull")]
    assert pulls == [f"docker pull {GLOBAL_IMAGE}"], fresh.call_lines()
    assert "CONCURRENT-PULL" not in fresh.call_lines()


def test_image_pull_failure_with_table_image_listing(fresh):
    install_docker(fresh, TABLE_IMAGES_DOCKER)
    proc = fresh.run(extra={"FAKE_MISSING_IMAGES": GLOBAL_IMAGE,
                            "FAKE_PULL_FAIL": GLOBAL_IMAGE})
    assert proc.returncode == 1, proc.stdout
    assert f"Unable to pull {GLOBAL_IMAGE}. Please check logs for more details." in proc.stderr
    assert base.OVERALL_ERR in proc.stderr
