"""Acceptance tests: version upgrade infrastructure.

Conventions pinned by these tests (the specification leaves them to the
implementation):

* Upgrade trigger: the persistent state database (``<root>/db/appctl.sqlite``)
  holds an ``options`` row ``version``. When that stored value exists and
  differs from the tool version (``appctl cli version`` -> ``appctl <X>``),
  the next command invocation (here ``site list``) runs the upgrade before the
  command itself. When it equals the tool version, nothing happens.
* Migration artifacts are Python files defining ``up()`` and optionally
  ``down()`` (the undo action):
    - the tool:      ``<dir of appctl.py>/migrations/{db,container}/*.py``
    - extensions:    ``<APPCTL_PACKAGES_DIR>/<ext>/migrations/{db,container}/*.py``
  Ordering is ascending by file name (stem); records in the ``migrations``
  table carry the source name in the ``migration`` column so that
  same-named migrations from different sources stay distinct, and the type
  ``db`` or ``container``.
* Disk space is queried with ``df -Pk <path>`` (POSIX format, 4th column =
  available 1K blocks) for the root directory and for the runtime data root
  reported by ``docker info --format {{.DockerRootDir}}``.
* An image "needs to change" when the runtime reports an *older* tag of the
  same repository (``docker images`` / ``docker image ls`` listing) and not
  the target tag (exact string comparison). ``FAKE_MISSING_IMAGES`` makes the
  fake runtime list ``<repo>:0.0.0-old`` for those images and fail
  ``docker image inspect`` on the target tag. An image whose repository the
  runtime does not have at all (nothing installed yet), or a runtime that
  cannot be queried, is *not* a change (QA round 2: such a fresh environment
  must not trigger pulls). Managed images are the global container image and
  the images of the compose services.

The fake ``docker`` / ``docker-compose`` / ``df`` binaries placed on PATH log
every invocation to ``calls.log``.
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
GLOBAL_CONTAINER = "appctl_global_proxy"
GLOBAL_IMAGE = "nginx:stable-alpine"
OVERALL_ERR = "Error: There was some error while migrating. Please check logs."

FAKE_DOCKER = r'''#!{python}
import os, sys, time
log = {log!r}
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join([prog] + args) + "\n")
missing = os.environ.get("FAKE_MISSING_IMAGES", "").split()
pull_fail = os.environ.get("FAKE_PULL_FAIL", "").split()
prune_fail = os.environ.get("FAKE_PRUNE_FAIL") == "1"
if prog == "docker" and args and args[0] == "compose":
    args = args[1:]
    prog = "docker-compose"
if prog == "docker-compose":
    if args and args[0] in ("version", "--version"):
        print("2.99.0")
    sys.exit(0)
if not args:
    sys.exit(0)
cmd = args[0]
if cmd == "info":
    print(os.environ.get("FAKE_DATA_ROOT", "/fake/docker-data"))
    sys.exit(0)
if cmd == "ps":
    print("CONTAINER ID   IMAGE   COMMAND   CREATED   STATUS   PORTS   NAMES")
    sys.exit(0)
if cmd == "images" or (cmd == "image" and len(args) > 1 and args[1] in ("ls", "list")):
    listed = []
    for img in missing:
        last = img.rsplit("/", 1)[-1]
        repo = img.rsplit(":", 1)[0] if ":" in last else img
        listed.append((repo, "0.0.0-old"))
    listed += [tuple(i.rsplit(":", 1)) for i in os.environ.get("FAKE_RUNTIME_IMAGES", "").split()]
    fmt = None
    for i, a in enumerate(args):
        if a in ("--format", "-f") and i + 1 < len(args):
            fmt = args[i + 1]
        elif a.startswith("--format="):
            fmt = a.split("=", 1)[1]
    if fmt is None or fmt.startswith("table"):
        print("REPOSITORY   TAG   IMAGE ID   CREATED   SIZE")
        for n, (repo, tag) in enumerate(listed):
            print("%s   %s   %012d   1 day ago   10MB" % (repo, tag, n + 1))
    else:
        import json as _json
        for n, (repo, tag) in enumerate(listed):
            out = fmt.replace("{{{{json .}}}}", _json.dumps(
                {{"Repository": repo, "Tag": tag, "ID": "%012d" % (n + 1)}}))
            out = out.replace("{{{{.Repository}}}}", repo).replace("{{{{.Tag}}}}", tag)
            out = out.replace("{{{{.ID}}}}", "%012d" % (n + 1))
            print(out)
    sys.exit(0)
if cmd == "image" and len(args) > 1 and args[1] == "inspect":
    if any(a in missing for a in args[2:]):
        sys.stderr.write("Error: No such image\n")
        sys.exit(1)
    print("[{{}}]")
    sys.exit(0)
if cmd == "pull":
    lock = log + ".pull-lock"
    if os.path.exists(lock):
        with open(log, "a") as fh:
            fh.write("CONCURRENT-PULL\n")
    open(lock, "w").close()
    time.sleep(0.2)
    os.remove(lock)
    if any(a in pull_fail for a in args[1:]):
        sys.stderr.write("Error response from daemon: pull failed\n")
        sys.exit(1)
    sys.exit(0)
if cmd in ("image", "network") and len(args) > 1 and args[1] == "prune":
    sys.exit(1 if prune_fail else 0)
if cmd in ("inspect", "container"):
    print("running")
    sys.exit(0)
sys.exit(0)
'''

FAKE_DF = r'''#!{python}
import os, sys
log = {log!r}
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join(["df"] + args) + "\n")
low = os.environ.get("FAKE_DF_LOW", "").split()
paths = [a for a in args if not a.startswith("-")]
path = paths[-1] if paths else "/"
avail = 100 * 1024 * 1024  # 100 GiB in 1K blocks
if any(l in path for l in low):
    avail = 1024 * 1024  # 1 GiB
print("Filesystem 1024-blocks Used Available Capacity Mounted on")
print("/dev/fake %d %d %d 50%% /" % (avail * 2, avail, avail))
'''

MIGRATION = '''\
import os


def _log(word):
    with open(os.environ["MIG_LOG"], "a") as fh:
        fh.write(word + " {tag}\\n")


def up():
    _log("up")
{up_fail}
'''

DOWN = '''

def down():
    _log("down")
{down_fail}
'''


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.root = tmp_path / "root"
        self.root.mkdir()
        self.packages = tmp_path / "packages"
        self.packages.mkdir()
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        self.calls = tmp_path / "calls.log"
        self.calls.write_text("")
        self.miglog = tmp_path / "mig.log"
        self.miglog.write_text("")
        self.app = APP
        for name in ("docker", "docker-compose"):
            p = self.bindir / name
            p.write_text(FAKE_DOCKER.format(python=sys.executable, log=str(self.calls)))
            p.chmod(0o755)
        p = self.bindir / "df"
        p.write_text(FAKE_DF.format(python=sys.executable, log=str(self.calls)))
        p.chmod(0o755)

    # -- state -----------------------------------------------------------
    @property
    def db(self):
        return self.root / "db" / "appctl.sqlite"

    def connect(self):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db))
        conn.execute("CREATE TABLE IF NOT EXISTS options ("
                     " key VARCHAR NOT NULL PRIMARY KEY, value VARCHAR NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS migrations ("
                     " migration VARCHAR NOT NULL, type VARCHAR NOT NULL,"
                     " timestamp DATETIME NOT NULL, PRIMARY KEY (migration, type))")
        return conn

    def set_version(self, value):
        conn = self.connect()
        with conn:
            conn.execute("INSERT OR REPLACE INTO options (key, value) VALUES ('version', ?)",
                         (value,))
        conn.close()

    def stored_version(self):
        conn = self.connect()
        row = conn.execute("SELECT value FROM options WHERE key='version'").fetchone()
        conn.close()
        return row[0] if row else None

    def options(self):
        conn = self.connect()
        rows = conn.execute("SELECT key, value FROM options").fetchall()
        conn.close()
        return dict(rows)

    def records(self, mtype=None):
        conn = self.connect()
        rows = conn.execute("SELECT migration, type, timestamp FROM migrations").fetchall()
        conn.close()
        return [r for r in rows if mtype is None or r[1] == mtype]

    # -- artifacts -------------------------------------------------------
    def migration(self, source, mtype, name, fail=False, has_down=True, down_fail=False,
                  base=None):
        base = base or (self.packages / source)
        d = Path(base) / "migrations" / mtype
        d.mkdir(parents=True, exist_ok=True)
        tag = f"{source}:{mtype}:{name}"
        text = MIGRATION.format(
            tag=tag, up_fail='    raise RuntimeError("boom")' if fail else "    pass")
        if has_down:
            text += DOWN.format(
                down_fail='    raise RuntimeError("undo boom")' if down_fail else "    pass")
        (d / f"{name}.py").write_text(text)

    def compose(self, text):
        d = self.root / "services"
        d.mkdir(parents=True, exist_ok=True)
        (d / "docker-compose.yml").write_text(text)

    def sites(self, *names):
        import json
        data = [{"id": i + 1, "name": n, "url": n, "title": n, "type": "html",
                 "status": "active", "tags": [], "meta": {}} for i, n in enumerate(names)]
        (self.root / "sites.json").write_text(json.dumps(data))

    # -- running ---------------------------------------------------------
    def run(self, *args, extra=None, timeout=50):
        env = dict(os.environ)
        for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_CACHE_DIR",
                  "FAKE_MISSING_IMAGES", "FAKE_PULL_FAIL", "FAKE_PRUNE_FAIL", "FAKE_DF_LOW", "FAKE_RUNTIME_IMAGES"):
            env.pop(k, None)
        env["APPCTL_ROOT_DIR"] = str(self.root)
        env["APPCTL_PACKAGES_DIR"] = str(self.packages)
        env["MIG_LOG"] = str(self.miglog)
        env["FAKE_DATA_ROOT"] = str(self.tmp / "docker-data")
        env["PATH"] = str(self.bindir) + os.pathsep + env.get("PATH", "")
        if extra:
            env.update(extra)
        return subprocess.run([sys.executable, str(self.app), *args], cwd=str(self.tmp),
                              capture_output=True, text=True, timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL)

    def mig_events(self):
        return [l for l in self.miglog.read_text().splitlines() if l.strip()]

    def call_lines(self):
        return [l for l in self.calls.read_text().splitlines() if l.strip()]


def tool_version():
    with_env = dict(os.environ)
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        with_env["APPCTL_ROOT_DIR"] = d
        proc = subprocess.run([sys.executable, str(APP), "cli", "version"], capture_output=True,
                              text=True, timeout=30, env=with_env, stdin=subprocess.DEVNULL)
    return proc.stdout.strip().split()[-1]


OLD = "0.0.1-old"


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.set_version(OLD)
    return e


# ---------------------------------------------------------------------------
# Database migrations
# ---------------------------------------------------------------------------

def test_db_migrations_run_in_ascending_order_and_are_recorded(env):
    env.migration("beta", "db", "20240102_second")
    env.migration("alpha", "db", "20240103_third")
    env.migration("alpha", "db", "20240101_first")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert env.mig_events() == [
        "up alpha:db:20240101_first",
        "up beta:db:20240102_second",
        "up alpha:db:20240103_third",
    ]
    recs = env.records("db")
    assert len(recs) == 3
    for stem, src in (("20240101_first", "alpha"), ("20240102_second", "beta"),
                      ("20240103_third", "alpha")):
        match = [r for r in recs if stem in r[0]]
        assert len(match) == 1, recs
        assert src in match[0][0]
        assert match[0][2]
    assert env.stored_version() == tool_version()


def test_same_named_migrations_from_different_sources_are_distinct(env):
    env.migration("alpha", "db", "001_init")
    env.migration("beta", "db", "001_init")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert sorted(env.mig_events()) == ["up alpha:db:001_init", "up beta:db:001_init"]
    recs = env.records("db")
    assert len(recs) == 2
    names = sorted(r[0] for r in recs)
    assert names[0] != names[1]
    assert any("alpha" in n for n in names) and any("beta" in n for n in names)


def test_already_applied_migrations_are_not_rerun(env):
    env.migration("alpha", "db", "001_one")
    assert env.run("site", "list").returncode == 0
    env.set_version(OLD)
    env.migration("alpha", "db", "002_two")
    env.miglog.write_text("")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert env.mig_events() == ["up alpha:db:002_two"]
    assert len(env.records("db")) == 2


def test_no_migration_when_version_unchanged(env):
    env.set_version(tool_version())
    env.migration("alpha", "db", "001_one")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert env.mig_events() == []
    assert env.records() == []
    calls = env.call_lines()
    assert not any(l.startswith("docker pull") for l in calls)
    assert not any(" prune" in l for l in calls)


def test_no_pending_migrations_continue_silently(env):
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert env.stored_version() == tool_version()


def test_failed_migration_rolls_back_batch_in_reverse_order(env):
    env.migration("alpha", "db", "001_previous")
    assert env.run("site", "list").returncode == 0
    env.set_version(OLD)
    env.miglog.write_text("")
    env.migration("alpha", "db", "002_a")
    env.migration("beta", "db", "003_b")
    env.migration("alpha", "db", "004_fails", fail=True)
    env.migration("alpha", "db", "005_never")
    proc = env.run("site", "list")
    assert proc.returncode == 1
    assert "Error" in proc.stderr
    assert env.mig_events() == [
        "up alpha:db:002_a",
        "up beta:db:003_b",
        "up alpha:db:004_fails",
        "down beta:db:003_b",
        "down alpha:db:002_a",
    ]
    names = [r[0] for r in env.records()]
    assert len(names) == 1 and "001_previous" in names[0]
    assert env.stored_version() == OLD


def test_undo_failure_is_logged_and_rollback_continues(env):
    env.migration("alpha", "db", "001_a")
    env.migration("alpha", "db", "002_b", down_fail=True)
    env.migration("alpha", "db", "003_c", fail=True)
    proc = env.run("site", "list")
    assert proc.returncode == 1
    assert env.mig_events() == [
        "up alpha:db:001_a",
        "up alpha:db:002_b",
        "up alpha:db:003_c",
        "down alpha:db:002_b",
        "down alpha:db:001_a",
    ]
    assert env.records() == []


def test_migration_without_undo_is_skipped_during_rollback(env):
    env.migration("alpha", "db", "001_a")
    env.migration("alpha", "db", "002_no_undo", has_down=False)
    env.migration("alpha", "db", "003_c", fail=True)
    proc = env.run("site", "list")
    assert proc.returncode == 1
    assert env.mig_events() == [
        "up alpha:db:001_a",
        "up alpha:db:002_no_undo",
        "up alpha:db:003_c",
        "down alpha:db:001_a",
    ]
    assert env.records() == []
    assert "Traceback" not in proc.stderr


def test_tool_level_migrations_are_discovered(env, tmp_path):
    tooldir = tmp_path / "tool"
    tooldir.mkdir()
    (tooldir / "appctl.py").write_text(APP.read_text())
    env.app = tooldir / "appctl.py"
    env.migration("appctl", "db", "001_core", base=tooldir)
    env.migration("ext", "db", "001_core")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert sorted(env.mig_events()) == ["up appctl:db:001_core", "up ext:db:001_core"]
    names = [r[0] for r in env.records("db")]
    assert len(names) == 2 and names[0] != names[1]


# ---------------------------------------------------------------------------
# Container migrations
# ---------------------------------------------------------------------------

def test_container_migrations_run_after_db_migrations(env):
    env.migration("alpha", "container", "001_c")
    env.migration("alpha", "db", "009_d")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert env.mig_events() == ["up alpha:db:009_d", "up alpha:container:001_c"]
    assert len(env.records("db")) == 1
    assert len(env.records("container")) == 1


def test_container_migrations_run_before_image_pulls(env):
    env.migration("alpha", "container", "001_c")
    proc = env.run("site", "list", extra={"FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 0, proc.stderr
    assert env.mig_events() == ["up alpha:container:001_c"]
    assert any(l.startswith("docker pull") and GLOBAL_IMAGE in l for l in env.call_lines())


def test_container_migration_failure_rolls_back_batch(env):
    env.migration("alpha", "container", "001_a")
    env.migration("beta", "container", "002_b", fail=True)
    proc = env.run("site", "list")
    assert proc.returncode == 1
    assert "Error" in proc.stderr
    assert env.mig_events() == [
        "up alpha:container:001_a",
        "up beta:container:002_b",
        "down alpha:container:001_a",
    ]
    assert env.records("container") == []
    assert env.stored_version() == OLD


# ---------------------------------------------------------------------------
# Disk space
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("low", ["root", "docker-data"])
def test_insufficient_disk_space_aborts_before_mutation(env, low):
    env.migration("alpha", "db", "001_a")
    env.migration("alpha", "container", "001_c")
    proc = env.run("site", "list", extra={"FAKE_DF_LOW": str(env.tmp / low),
                                          "FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 1
    assert "5GB" in proc.stderr
    assert env.mig_events() == []
    assert env.records() == []
    assert env.stored_version() == OLD
    calls = env.call_lines()
    assert any(l.startswith("df") for l in calls)
    assert not any(l.startswith("docker pull") for l in calls)
    assert not any(" prune" in l for l in calls)


def test_sufficient_disk_space_checks_both_filesystems(env):
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    df_calls = [l for l in env.call_lines() if l.startswith("df")]
    assert any(str(env.root) in l for l in df_calls)
    assert any(str(env.tmp / "docker-data") in l for l in df_calls)


# ---------------------------------------------------------------------------
# Images, containers and finalization
# ---------------------------------------------------------------------------

COMPOSE = """\
services:
  web:
    image: example/web:1.2.3
  cache:
    image: example/cache:7
"""


def test_only_changed_images_are_pulled_sequentially(env):
    env.compose(COMPOSE)
    proc = env.run("site", "list",
                   extra={"FAKE_MISSING_IMAGES": f"{GLOBAL_IMAGE} example/web:1.2.3"})
    assert proc.returncode == 0, proc.stderr
    calls = env.call_lines()
    pulls = [l for l in calls if l.startswith("docker pull")]
    assert len(pulls) == 2
    assert any(GLOBAL_IMAGE in l for l in pulls)
    assert any("example/web:1.2.3" in l for l in pulls)
    assert "CONCURRENT-PULL" not in calls


def test_pull_failure_reports_error_and_does_not_finalize(env):
    env.compose(COMPOSE)
    proc = env.run("site", "list", extra={"FAKE_MISSING_IMAGES": "example/web:1.2.3",
                                          "FAKE_PULL_FAIL": "example/web:1.2.3"})
    assert proc.returncode == 1
    assert "Unable to pull example/web:1.2.3. Please check logs for more details." in proc.stderr
    assert OVERALL_ERR in proc.stderr
    assert env.stored_version() == OLD
    assert not any(" prune" in l for l in env.call_lines())


def test_unchanged_global_container_is_left_running(env):
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    for l in env.call_lines():
        if GLOBAL_CONTAINER in l:
            words = l.split()
            assert not any(w in ("stop", "rm", "run", "kill", "rename") for w in words), l


def test_changed_global_container_is_recreated_after_pull(env):
    proc = env.run("site", "list", extra={"FAKE_MISSING_IMAGES": GLOBAL_IMAGE})
    assert proc.returncode == 0, proc.stderr
    calls = env.call_lines()
    pull_idx = [i for i, l in enumerate(calls)
                if l.startswith("docker pull") and GLOBAL_IMAGE in l]
    run_idx = [i for i, l in enumerate(calls)
               if l.startswith("docker run") and GLOBAL_CONTAINER in l]
    assert pull_idx and run_idx
    assert max(run_idx) > min(pull_idx)


def test_projects_with_changed_images_are_recreated_others_skipped(env):
    env.compose(COMPOSE)
    env.sites("site-one.test")
    proc = env.run("site", "list")
    assert proc.returncode == 0, proc.stderr
    assert not any("-p siteonetest" in l and " up" in l for l in env.call_lines())

    env.set_version(OLD)
    env.calls.write_text("")
    proc = env.run("site", "list", extra={"FAKE_MISSING_IMAGES": "example/cache:7"})
    assert proc.returncode == 0, proc.stderr
    ups = [l for l in env.call_lines() if "-p siteonetest" in l and " up" in l]
    assert ups


def test_finalization_writes_versions_and_prunes(env):
    env.compose(COMPOSE)
    proc = env.run("site", "list", extra={"FAKE_MISSING_IMAGES": "example/web:1.2.3"})
    assert proc.returncode == 0, proc.stderr
    assert env.stored_version() == tool_version()
    opts = env.options()
    assert any("example/web" in k + v or "1.2.3" in v
               for k, v in opts.items() if k != "version"), opts
    calls = env.call_lines()
    img = [l for l in calls if l.startswith("docker image prune")]
    net = [l for l in calls if l.startswith("docker network prune")]
    assert img and net
    assert all("io.appctl" in l for l in img + net)


def test_prune_failure_is_not_fatal(env):
    env.migration("alpha", "db", "001_a")
    proc = env.run("site", "list", extra={"FAKE_PRUNE_FAIL": "1"})
    assert proc.returncode == 0, proc.stderr
    assert env.stored_version() == tool_version()
    assert env.mig_events() == ["up alpha:db:001_a"]
    assert len(env.records("db")) == 1
