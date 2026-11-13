"""Acceptance tests: version upgrade infrastructure (migrations, image pulls,
rollback, finalization, disk space check).

Conventions pinned by these tests (public interface):

* The tool version currently stored in persistent state is the ``version``
  key of the ``options`` table of ``<APPCTL_ROOT_DIR>/db/appctl.sqlite``.
  When it differs from the running version (``appctl cli version``), any
  command triggers the upgrade before the command itself runs.
* Extensions live in ``$APPCTL_PACKAGES_DIR/<extension>/``. Their
  migrations are Python files in ``migrations/db/*.py`` (database
  migrations, recorded with type ``db``) and ``migrations/container/*.py``
  (custom container migrations, recorded with type ``container``). Each one
  defines ``up()`` and an optional ``down()``. A migration is identified as
  ``<extension>/<file stem>`` in the ``migrations.migration`` column.
  Pending migrations are ordered ascending by (file stem, source).
* Target image versions are declared in ``<extension>/img-versions.json``
  (``{"<image>": "<tag>"}``). The stored versions are the
  ``img_version:<image>`` keys of the ``options`` table. An image that needs
  to change is pulled with ``docker pull <image>:<tag>``.
* Free disk space can be overridden (bytes) with
  ``APPCTL_DISK_FREE_ROOT_BYTES`` (tool root filesystem) and
  ``APPCTL_DISK_FREE_RUNTIME_BYTES`` (container runtime data root).
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from conftest import _run

GIB = 1024 ** 3
OLD_VERSION = "0.0.1"
OVERALL_ERR = "Error: There was some error while migrating. Please check logs."

FAKE_DOCKER = r'''#!{python}
import os, sys
args = sys.argv[1:]
name = os.path.basename(sys.argv[0])
with open(os.environ["EVENT_LOG"], "a") as fh:
    fh.write("docker " + " ".join(args) + "\n")
if name == "docker-compose" or args[:1] == ["compose"]:
    rest = args if name == "docker-compose" else args[1:]
    if rest[:1] in (["version"], ["--version"], ["-v"]):
        if "--short" in rest:
            print("99.0.0")
        else:
            print("Docker Compose version v99.0.0")
    sys.exit(0)
if args[:1] in (["--version"], ["-v"]):
    print("Docker version 99.0.0, build fake")
    sys.exit(0)
if args[:1] == ["info"]:
    print(os.environ.get("FAKE_DATA_ROOT", "/"))
    sys.exit(0)
if args[:1] == ["pull"]:
    fails = [x for x in os.environ.get("FAKE_PULL_FAIL", "").split(",") if x]
    if any(args[-1].startswith(f) for f in fails):
        sys.stderr.write("pull failed\n")
        sys.exit(1)
    sys.exit(0)
if "prune" in args:
    sys.exit(1 if os.environ.get("FAKE_PRUNE_FAIL") else 0)
if args[:1] in (["inspect"], ["ps"]) or args[:2] == ["image", "inspect"]:
    sys.exit(0 if args[:1] == ["ps"] else 1)
sys.exit(0)
'''

MIGRATION = '''\
import os

def _log(word):
    with open(os.environ["EVENT_LOG"], "a") as fh:
        fh.write("%s {ident}\\n" % word)

def up():
    _log("up")
    if os.environ.get("FAIL_UP") == "{ident}":
        raise RuntimeError("boom in {ident}")
'''

MIGRATION_DOWN = '''
def down():
    _log("down")
    if os.environ.get("FAIL_DOWN") == "{ident}":
        raise RuntimeError("undo boom in {ident}")
'''


class Env:
    def __init__(self, base: Path):
        self.base = base
        self.root = base / "root"
        self.cfg = base / "global" / "config.yml"
        self.pkgs = base / "packages"
        self.pkgs.mkdir(parents=True)
        self.cwd = base / "work"
        self.cwd.mkdir()
        self.bin = base / "bin"
        self.bin.mkdir()
        self.log = base / "events.log"
        self.data_root = base / "docker-data"
        self.data_root.mkdir()
        for n in ("docker", "docker-compose"):
            p = self.bin / n
            p.write_text(FAKE_DOCKER.replace("{python}", sys.executable))
            p.chmod(0o755)
        self.extra = {
            "APPCTL_DISK_FREE_ROOT_BYTES": str(100 * GIB),
            "APPCTL_DISK_FREE_RUNTIME_BYTES": str(100 * GIB),
        }
        # Initialise the store with the current version (no upgrade).
        r = self.run("cli", "version")
        assert r.returncode == 0, r.stderr
        self.current = r.stdout.strip().split()[-1]
        self.set_option("version", self.current)

    @property
    def db(self):
        return self.root / "db" / "appctl.sqlite"

    def run(self, *args, **extra):
        env = {
            "APPCTL_ROOT_DIR": str(self.root),
            "APPCTL_CONFIG_PATH": str(self.cfg),
            "APPCTL_PACKAGES_DIR": str(self.pkgs),
            "PATH": str(self.bin) + os.pathsep + "/usr/bin:/bin",
            "EVENT_LOG": str(self.log),
            "FAKE_DATA_ROOT": str(self.data_root),
        }
        env.update(self.extra)
        env.update(extra)
        return _run(*args, env_extra=env, cwd=self.cwd)

    def upgrade(self, **extra):
        self.set_option("version", OLD_VERSION)
        if self.log.exists():
            self.log.unlink()
        return self.run("cli", "version", **extra)

    def _con(self):
        return sqlite3.connect(str(self.db))

    def set_option(self, key, value):
        con = self._con()
        with con:
            con.execute("INSERT INTO options (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))
        con.close()

    def option(self, key):
        con = self._con()
        row = con.execute("SELECT value FROM options WHERE key=?",
                          (key,)).fetchone()
        con.close()
        return None if row is None else row[0]

    def records(self, mtype=None):
        con = self._con()
        q = "SELECT migration, type, modified_on FROM migrations"
        rows = con.execute(q).fetchall()
        con.close()
        return sorted((m, t, s) for m, t, s in rows
                      if mtype is None or t == mtype)

    def names(self, mtype="db"):
        return sorted(r[0] for r in self.records(mtype))

    def add_record(self, ident, mtype="db"):
        con = self._con()
        with con:
            con.execute("INSERT INTO migrations (migration, type, modified_on)"
                        " VALUES (?, ?, '2000-01-01T00:00:00Z')",
                        (ident, mtype))
        con.close()

    def migration(self, ext, stem, kind="db", down=True):
        d = self.pkgs / ext / "migrations" / kind
        d.mkdir(parents=True, exist_ok=True)
        ident = "%s/%s" % (ext, stem)
        body = MIGRATION + (MIGRATION_DOWN if down else "")
        (d / ("%s.py" % stem)).write_text(body.replace("{ident}", ident))
        return d / ("%s.py" % stem)

    def images(self, ext, mapping):
        d = self.pkgs / ext
        d.mkdir(parents=True, exist_ok=True)
        (d / "img-versions.json").write_text(json.dumps(mapping))

    def events(self, prefix=None):
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        if prefix:
            lines = [l for l in lines if l.startswith(prefix)]
        return lines

    def mig_events(self):
        return [l for l in self.events()
                if l.startswith("up ") or l.startswith("down ")]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# Database migrations
# ---------------------------------------------------------------------------

def test_pending_migrations_run_in_ascending_order(env):
    env.migration("extb", "0001_beta")
    env.migration("exta", "0002_second")
    env.migration("exta", "0001_alpha")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    assert env.mig_events() == ["up exta/0001_alpha", "up extb/0001_beta",
                                "up exta/0002_second"]
    assert env.current in r.stdout


def test_successful_migrations_are_recorded(env):
    env.migration("exta", "0001_alpha")
    env.migration("exta", "0002_second")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    recs = env.records("db")
    assert [m for m, _, _ in recs] == ["exta/0001_alpha", "exta/0002_second"]
    for _, _, stamp in recs:
        assert stamp and stamp != "2000-01-01T00:00:00Z"


def test_same_named_migrations_from_different_sources_are_distinct(env):
    env.migration("exta", "0001_init")
    env.migration("extb", "0001_init")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    assert env.mig_events() == ["up exta/0001_init", "up extb/0001_init"]
    assert env.names("db") == ["exta/0001_init", "extb/0001_init"]


def test_migrations_in_history_are_skipped(env):
    env.migration("exta", "0001_alpha")
    env.migration("exta", "0002_second")
    env.add_record("exta/0001_alpha")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    assert env.mig_events() == ["up exta/0002_second"]
    assert env.names("db") == ["exta/0001_alpha", "exta/0002_second"]


def test_no_upgrade_when_version_unchanged(env):
    env.migration("exta", "0001_alpha")
    r = env.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert env.mig_events() == []
    assert env.names("db") == []


def test_no_pending_migrations_continue_silently(env):
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    assert "Error" not in r.stderr
    assert env.current in r.stdout
    assert env.option("version") == env.current


def test_failed_migration_rolls_back_batch_in_reverse(env):
    env.migration("exta", "0001_a")
    env.migration("exta", "0002_b")
    env.migration("exta", "0003_c")
    env.migration("exta", "0004_d")
    r = env.upgrade(FAIL_UP="exta/0003_c")
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    ev = env.mig_events()
    assert ev[:3] == ["up exta/0001_a", "up exta/0002_b", "up exta/0003_c"]
    assert "up exta/0004_d" not in ev
    assert ev[3:] == ["down exta/0002_b", "down exta/0001_a"]
    assert env.names("db") == []
    assert env.option("version") == OLD_VERSION


def test_rollback_keeps_previous_batches(env):
    env.migration("exta", "0001_a")
    env.add_record("exta/0001_a")
    env.migration("exta", "0002_b")
    env.migration("exta", "0003_c")
    r = env.upgrade(FAIL_UP="exta/0003_c")
    assert r.returncode == 1
    assert "down exta/0001_a" not in env.mig_events()
    assert env.names("db") == ["exta/0001_a"]


def test_failing_undo_is_logged_and_rollback_continues(env):
    env.migration("exta", "0001_a")
    env.migration("exta", "0002_b")
    env.migration("exta", "0003_c")
    r = env.upgrade(FAIL_UP="exta/0003_c", FAIL_DOWN="exta/0002_b")
    assert r.returncode == 1
    ev = env.mig_events()
    assert ev[-2:] == ["down exta/0002_b", "down exta/0001_a"]
    log = env.root / "logs" / "appctl.log"
    assert log.is_file()
    assert "undo boom in exta/0002_b" in log.read_text()


def test_migration_without_undo_is_skipped_silently(env):
    env.migration("exta", "0001_a")
    env.migration("exta", "0002_nodown", down=False)
    env.migration("exta", "0003_c")
    r = env.upgrade(FAIL_UP="exta/0003_c")
    assert r.returncode == 1
    ev = env.mig_events()
    assert ev[3:] == ["down exta/0001_a"]
    assert env.names("db") == []


def test_missing_migration_file_reports_path(env):
    env.migration("exta", "0001_a")
    d = env.pkgs / "exta" / "migrations" / "db"
    missing = d / "0002_gone.py"
    os.symlink(str(env.base / "does-not-exist.py"), str(missing))
    r = env.upgrade()
    assert r.returncode == 1
    assert "0002_gone.py" in r.stderr
    assert env.option("version") == OLD_VERSION


# ---------------------------------------------------------------------------
# Container migrations
# ---------------------------------------------------------------------------

def test_container_migrations_run_after_db_migrations(env):
    env.migration("exta", "0001_container", kind="container")
    env.migration("exta", "0002_db")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    assert env.mig_events() == ["up exta/0002_db", "up exta/0001_container"]
    assert env.names("container") == ["exta/0001_container"]
    assert env.names("db") == ["exta/0002_db"]


def test_container_migration_failure_rolls_back(env):
    env.migration("exta", "0001_c1", kind="container")
    env.migration("exta", "0002_c2", kind="container")
    r = env.upgrade(FAIL_UP="exta/0002_c2")
    assert r.returncode == 1
    assert "down exta/0001_c1" in env.mig_events()
    assert env.names("container") == []
    assert env.option("version") == OLD_VERSION


def test_overall_failure_message(env):
    env.migration("exta", "0001_a")
    r = env.upgrade(FAIL_UP="exta/0001_a")
    assert r.returncode == 1
    assert OVERALL_ERR in r.stderr
    assert env.current not in r.stdout


# ---------------------------------------------------------------------------
# Images and finalization
# ---------------------------------------------------------------------------

def test_changed_images_pulled_sequentially_and_recorded(env):
    env.images("exta", {"acme/zeta": "2.0", "acme/alpha": "1.5",
                        "acme/same": "1.0"})
    env.set_option("img_version:acme/same", "1.0")
    env.set_option("img_version:acme/zeta", "1.0")
    env.migration("exta", "0001_a")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    pulls = env.events("docker pull")
    assert sorted(pulls) == ["docker pull acme/alpha:1.5",
                             "docker pull acme/zeta:2.0"]
    ev = env.events()
    # Pulls happen after the migrations.
    assert ev.index("up exta/0001_a") < ev.index(pulls[0])
    assert env.option("img_version:acme/zeta") == "2.0"
    assert env.option("img_version:acme/alpha") == "1.5"
    assert env.option("img_version:acme/same") == "1.0"
    assert env.option("version") == env.current


def test_exact_tag_comparison(env):
    env.images("exta", {"acme/x": "1.0.0"})
    env.set_option("img_version:acme/x", "1.0")
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    assert env.events("docker pull") == ["docker pull acme/x:1.0.0"]


def test_pull_failure_reported_and_state_not_finalized(env):
    env.images("exta", {"acme/good": "2.0", "acme/bad": "2.0"})
    env.set_option("img_version:acme/good", "1.0")
    env.set_option("img_version:acme/bad", "1.0")
    env.migration("exta", "0001_a")
    r = env.upgrade(FAKE_PULL_FAIL="acme/bad")
    assert r.returncode == 1
    assert "Unable to pull acme/bad" in r.stderr
    assert "Please check logs for more details." in r.stderr
    assert env.option("version") == OLD_VERSION
    assert env.option("img_version:acme/good") == "1.0"
    assert env.option("img_version:acme/bad") == "1.0"
    assert "down exta/0001_a" in env.mig_events()
    assert env.names("db") == []


def test_prune_runs_after_success(env):
    r = env.upgrade()
    assert r.returncode == 0, r.stderr
    ev = env.events("docker ")
    assert any("image" in l and "prune" in l for l in ev), ev
    assert any("network" in l and "prune" in l for l in ev), ev


def test_prune_failure_is_not_fatal(env):
    env.images("exta", {"acme/x": "2.0"})
    env.migration("exta", "0001_a")
    r = env.upgrade(FAKE_PRUNE_FAIL="1")
    assert r.returncode == 0, r.stderr
    assert env.current in r.stdout
    assert env.option("version") == env.current
    assert env.option("img_version:acme/x") == "2.0"
    assert env.names("db") == ["exta/0001_a"]
    assert "down exta/0001_a" not in env.mig_events()


# ---------------------------------------------------------------------------
# Disk space
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("var", ["APPCTL_DISK_FREE_ROOT_BYTES",
                                 "APPCTL_DISK_FREE_RUNTIME_BYTES"])
def test_insufficient_disk_space_blocks_upgrade(env, var):
    env.images("exta", {"acme/x": "2.0"})
    env.migration("exta", "0001_a")
    r = env.upgrade(**{var: str(5 * GIB - 1)})
    assert r.returncode == 1
    assert "5GB" in r.stderr
    assert "disk space" in r.stderr.lower()
    assert env.mig_events() == []
    assert env.events("docker pull") == []
    assert not any("prune" in l for l in env.events())
    assert env.names("db") == []
    assert env.option("version") == OLD_VERSION
    assert env.option("img_version:acme/x") is None


def test_exactly_5gib_is_enough(env):
    env.migration("exta", "0001_a")
    r = env.upgrade(APPCTL_DISK_FREE_ROOT_BYTES=str(5 * GIB),
                    APPCTL_DISK_FREE_RUNTIME_BYTES=str(5 * GIB))
    assert r.returncode == 0, r.stderr
    assert env.names("db") == ["exta/0001_a"]
