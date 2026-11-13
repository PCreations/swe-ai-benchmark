"""Acceptance tests: version upgrade infrastructure.

Contract assumed by these tests (the spec defines no explicit CLI):

* Trigger: on bootstrap of every invocation (e.g. `cli version`), when the
  `options` table holds a `version` value that differs from the current tool
  version (last token of `cli version` output), the upgrade runs before the
  command. When versions are equal nothing happens.  After a successful
  upgrade the `version` option holds the current version.
* Extension migrations live in
  `<APPCTL_PACKAGES_DIR>/<vendor>/<package>/migrations/db/*.py` (database
  migrations) and `.../migrations/container/*.py` (container migrations).
  Each file is a Python module with `up()` and `down()` functions; an
  exception raised from `up()` means failure.  Order is ascending by file
  name.  Successful migrations are recorded in the `migrations` table with
  type `db` / `container`; the `migration` column contains the file stem
  and differs between same-named files from different packages.
* Target image versions are read from the JSON file named by
  `APPCTL_IMAGE_VERSIONS_FILE` (`{"<repo>": "<tag>"}`), replacing the built-in
  list.  An image is considered present in the runtime when
  `docker image inspect <repo>:<tag>` succeeds; otherwise it is pulled with
  `docker pull <repo>:<tag>`.
* Free disk space may be overridden with `APPCTL_DISK_FREE_BYTES`, a JSON
  object mapping a directory path to its free bytes.  The runtime data root
  is what `docker info` reports as `DockerRootDir`.
"""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
GIB = 1024 ** 3
OLD_VERSION = "0.0.1-old"

FAKE_DOCKER = r'''#!__PY__
import json, os, sys
args = sys.argv[1:]
prog = os.path.basename(sys.argv[0])
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(json.dumps([prog] + args) + "\n")
images = [i for i in os.environ.get("FAKE_DOCKER_IMAGES", "").split(",") if i]
pull_fail = [i for i in os.environ.get("FAKE_DOCKER_PULL_FAIL", "").split(",") if i]
if prog == "docker-compose" or args[:1] == ["compose"]:
    if "version" in args or "--version" in args:
        print("Docker Compose version v99.0.0")
    sys.exit(0)
if args[:1] in (["--version"], ["version"]):
    print("Docker version 99.0.0, build fake")
    sys.exit(0)
if args[:1] == ["info"]:
    print(os.environ["FAKE_DOCKER_ROOT"])
    sys.exit(0)
if args[:2] == ["image", "inspect"] or args[:1] == ["inspect"]:
    refs = [a for a in args[1:] if not a.startswith("-") and a != "inspect"]
    sys.exit(0 if refs and all(r in images for r in refs) else 1)
if args[:1] == ["pull"] or args[:2] == ["image", "pull"]:
    ref = args[-1]
    sys.exit(1 if ref in pull_fail else 0)
if "prune" in args:
    sys.exit(1 if os.environ.get("FAKE_DOCKER_PRUNE_FAIL") else 0)
sys.exit(0)
'''


def _current_version(env):
    r = subprocess.run([sys.executable, str(APP), "cli", "version"], env=env,
                       capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL, cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().split()[-1]


class Env:
    def __init__(self, tmp):
        self.tmp = tmp
        self.root = tmp / "approot"
        self.root.mkdir()
        self.packages = tmp / "packages"
        self.packages.mkdir()
        self.docker_root = tmp / "dockerroot"
        self.docker_root.mkdir()
        self.home = tmp / "home"
        self.home.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.docker_log = tmp / "docker.log"
        self.docker_log.write_text("")
        self.mig_log = tmp / "mig.log"
        self.mig_log.write_text("")
        self.images_file = tmp / "images.json"
        self.images_file.write_text("{}")
        script = FAKE_DOCKER.replace("__PY__", sys.executable)
        for name in ("docker", "docker-compose"):
            p = self.bin / name
            p.write_text(script)
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        e = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        e.update({
            "APPCTL_ROOT_DIR": str(self.root),
            "APPCTL_CACHE_DIR": str(tmp / "cache"),
            "APPCTL_PACKAGES_DIR": str(self.packages),
            "APPCTL_IMAGE_VERSIONS_FILE": str(self.images_file),
            "HOME": str(self.home),
            "PATH": str(self.bin) + os.pathsep + e.get("PATH", ""),
            "FAKE_DOCKER_LOG": str(self.docker_log),
            "FAKE_DOCKER_ROOT": str(self.docker_root),
            "MIG_LOG": str(self.mig_log),
        })
        self.env = e
        self.set_disk(100 * GIB, 100 * GIB)
        # First invocation initialises the store; then pin an old version.
        self.current = _current_version(self.env)
        self.set_option("version", OLD_VERSION)
        self.docker_log.write_text("")

    def set_disk(self, root_free, docker_free):
        m = {}
        for p, v in ((self.root, root_free), (self.docker_root, docker_free)):
            m[str(p)] = v
            m[os.path.realpath(str(p))] = v
        self.env["APPCTL_DISK_FREE_BYTES"] = json.dumps(m)

    @property
    def db(self):
        d = self.root / "db"
        for p in sorted(d.iterdir()):
            if p.is_file():
                with open(p, "rb") as fh:
                    if fh.read(16) == b"SQLite format 3\x00":
                        return p
        raise AssertionError("no sqlite store")

    def query(self, sql, params=()):
        con = sqlite3.connect(str(self.db))
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()

    def set_option(self, key, value):
        con = sqlite3.connect(str(self.db))
        try:
            with con:
                con.execute("INSERT INTO options (key, value, modified_on) VALUES (?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, value, "2000-01-01T00:00:00Z"))
        finally:
            con.close()

    def version(self):
        rows = self.query("SELECT value FROM options WHERE key = 'version'")
        return rows[0][0] if rows else None

    def migrations(self, mtype=None):
        if mtype:
            return sorted(r[0] for r in self.query(
                "SELECT migration FROM migrations WHERE type = ?", (mtype,)))
        return sorted(tuple(r) for r in self.query("SELECT migration, type FROM migrations"))

    def add_migration(self, package, kind, name, fail=False):
        d = self.packages / package / "migrations" / kind
        d.mkdir(parents=True, exist_ok=True)
        tag = f"{package}:{kind}:{name}"
        body = (
            "import os\n"
            "def _log(msg):\n"
            "    with open(os.environ['MIG_LOG'], 'a') as fh:\n"
            "        fh.write(msg + '\\n')\n"
            "def up():\n"
            f"    _log('up {tag}')\n"
            + ("    raise RuntimeError('boom')\n" if fail else "")
            + "def down():\n"
            f"    _log('down {tag}')\n"
        )
        (d / f"{name}.py").write_text(body)

    def log(self):
        return [l for l in self.mig_log.read_text().splitlines() if l]

    def docker_calls(self):
        return [json.loads(l) for l in self.docker_log.read_text().splitlines() if l]

    def pulls(self):
        return [c[-1] for c in self.docker_calls()
                if c[0] == "docker" and (c[1:2] == ["pull"] or c[1:3] == ["image", "pull"])]

    def run(self, *args):
        return subprocess.run([sys.executable, str(APP), *(args or ("cli", "version"))],
                              env=self.env, capture_output=True, text=True, timeout=45,
                              stdin=subprocess.DEVNULL, cwd=str(self.tmp))


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# -- version trigger ---------------------------------------------------------

def test_no_version_change_runs_nothing(env):
    env.set_option("version", env.current)
    env.add_migration("acme/ext", "db", "20200101000000_first")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.log() == []
    assert env.migrations() == []
    assert env.pulls() == []


def test_version_change_updates_stored_version(env):
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.version() == env.current
    assert env.current in r.stdout


# -- database migrations -----------------------------------------------------

def test_db_migrations_run_in_ascending_order_and_are_recorded(env):
    env.add_migration("acme/ext", "db", "20200103000000_third")
    env.add_migration("acme/ext", "db", "20200101000000_first")
    env.add_migration("zeta/other", "db", "20200102000000_second")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.log() == [
        "up acme/ext:db:20200101000000_first",
        "up zeta/other:db:20200102000000_second",
        "up acme/ext:db:20200103000000_third",
    ]
    recorded = env.migrations("db")
    for stem in ("20200101000000_first", "20200102000000_second", "20200103000000_third"):
        assert sum(stem in m for m in recorded) == 1, recorded
    stamps = env.query("SELECT timestamp FROM migrations WHERE type = 'db'")
    assert all(s[0] for s in stamps)


def test_applied_migrations_are_not_rerun(env):
    env.add_migration("acme/ext", "db", "20200101000000_first")
    assert env.run().returncode == 0
    env.set_option("version", OLD_VERSION)
    env.add_migration("acme/ext", "db", "20200102000000_second")
    env.mig_log.write_text("")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.log() == ["up acme/ext:db:20200102000000_second"]
    assert len(env.migrations("db")) == 2


def test_same_named_migrations_from_different_sources_are_distinct(env):
    env.add_migration("acme/ext", "db", "20200101000000_init")
    env.add_migration("zeta/other", "db", "20200101000000_init")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert sorted(env.log()) == [
        "up acme/ext:db:20200101000000_init",
        "up zeta/other:db:20200101000000_init",
    ]
    recorded = env.migrations("db")
    assert len(recorded) == 2 and len(set(recorded)) == 2
    assert all("20200101000000_init" in m for m in recorded)


def test_failed_migration_rolls_back_batch_in_reverse(env):
    env.add_migration("acme/ext", "db", "20200101000000_a")
    env.add_migration("acme/ext", "db", "20200102000000_b")
    env.add_migration("acme/ext", "db", "20200103000000_c", fail=True)
    env.add_migration("acme/ext", "db", "20200104000000_d")
    r = env.run()
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert env.log() == [
        "up acme/ext:db:20200101000000_a",
        "up acme/ext:db:20200102000000_b",
        "up acme/ext:db:20200103000000_c",
        "down acme/ext:db:20200102000000_b",
        "down acme/ext:db:20200101000000_a",
    ]
    assert env.migrations() == []
    assert env.version() == OLD_VERSION


def test_failed_migration_keeps_previous_batches(env):
    env.add_migration("acme/ext", "db", "20200101000000_a")
    assert env.run().returncode == 0
    env.set_option("version", OLD_VERSION)
    env.add_migration("acme/ext", "db", "20200102000000_b")
    env.add_migration("acme/ext", "db", "20200103000000_c", fail=True)
    env.mig_log.write_text("")
    r = env.run()
    assert r.returncode == 1
    assert env.log() == [
        "up acme/ext:db:20200102000000_b",
        "up acme/ext:db:20200103000000_c",
        "down acme/ext:db:20200102000000_b",
    ]
    recorded = env.migrations("db")
    assert len(recorded) == 1 and "20200101000000_a" in recorded[0]


def test_failure_after_retry_is_repeatable(env):
    env.add_migration("acme/ext", "db", "20200101000000_a")
    env.add_migration("acme/ext", "db", "20200102000000_b", fail=True)
    first = env.run()
    log1 = env.log()
    env.mig_log.write_text("")
    second = env.run()
    assert first.returncode == second.returncode == 1
    assert env.log() == log1
    assert env.migrations() == []


# -- container migrations ----------------------------------------------------

def test_container_migrations_run_after_db_migrations(env):
    env.add_migration("acme/ext", "container", "20200101000000_cont")
    env.add_migration("acme/ext", "db", "20200105000000_db")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.log() == [
        "up acme/ext:db:20200105000000_db",
        "up acme/ext:container:20200101000000_cont",
    ]
    assert len(env.migrations("container")) == 1
    assert "20200101000000_cont" in env.migrations("container")[0]
    assert len(env.migrations("db")) == 1


def test_container_migration_failure_rolls_back_container_batch(env):
    env.add_migration("acme/ext", "container", "20200101000000_x")
    env.add_migration("acme/ext", "container", "20200102000000_y", fail=True)
    r = env.run()
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert env.log() == [
        "up acme/ext:container:20200101000000_x",
        "up acme/ext:container:20200102000000_y",
        "down acme/ext:container:20200101000000_x",
    ]
    assert env.migrations("container") == []
    assert env.version() == OLD_VERSION


# -- disk space --------------------------------------------------------------

@pytest.mark.parametrize("which", ["root", "runtime"])
def test_insufficient_disk_space_aborts_before_mutation(env, which):
    low = 5 * GIB - 1
    if which == "root":
        env.set_disk(low, 100 * GIB)
    else:
        env.set_disk(100 * GIB, low)
    env.add_migration("acme/ext", "db", "20200101000000_a")
    env.images_file.write_text(json.dumps({"acme/web": "v2"}))
    r = env.run()
    assert r.returncode == 1
    assert "5GB" in r.stderr
    assert env.log() == []
    assert env.migrations() == []
    assert env.pulls() == []
    assert env.version() == OLD_VERSION


def test_exactly_five_gib_is_enough(env):
    env.set_disk(5 * GIB, 5 * GIB)
    env.add_migration("acme/ext", "db", "20200101000000_a")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.log() == ["up acme/ext:db:20200101000000_a"]


# -- images ------------------------------------------------------------------

def test_changed_images_are_pulled_unchanged_are_not(env):
    env.images_file.write_text(json.dumps({"acme/web": "v2", "acme/db": "v1"}))
    env.env["FAKE_DOCKER_IMAGES"] = "acme/db:v1"
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.pulls() == ["acme/web:v2"]
    assert env.version() == env.current


def test_image_pull_failure_reports_and_aborts(env):
    env.images_file.write_text(json.dumps({"acme/web": "v2"}))
    env.env["FAKE_DOCKER_PULL_FAIL"] = "acme/web:v2"
    r = env.run()
    assert r.returncode == 1
    assert "Unable to pull acme/web:v2. Please check logs for more details." in r.stderr
    assert env.version() == OLD_VERSION


def test_pull_failure_rolls_back_migrations(env):
    env.add_migration("acme/ext", "db", "20200101000000_a")
    env.images_file.write_text(json.dumps({"acme/web": "v2"}))
    env.env["FAKE_DOCKER_PULL_FAIL"] = "acme/web:v2"
    r = env.run()
    assert r.returncode == 1
    assert "There was some error while migrating. Please check logs." in r.stderr
    assert env.log() == ["up acme/ext:db:20200101000000_a",
                         "down acme/ext:db:20200101000000_a"]
    assert env.migrations() == []


# -- finalization ------------------------------------------------------------

def test_prune_failures_are_not_fatal(env):
    env.env["FAKE_DOCKER_PRUNE_FAIL"] = "1"
    env.add_migration("acme/ext", "db", "20200101000000_a")
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert env.version() == env.current
    assert len(env.migrations("db")) == 1
    calls = env.docker_calls()
    assert any("prune" in c and "image" in c for c in calls)
    assert any("prune" in c and "network" in c for c in calls)
