"""QA round 13: upgrade infrastructure with an unreachable container runtime.

QA's report shows that its scenarios (including every checkpoint-1
regression: help, `--version`, unknown command errors...) failed with
`Unable to pull appctl/mariadb:v1.0.0` + exit 1 on a first run. In QA's
environment a `docker` executable is on PATH but cannot reach a daemon:
every runtime command except the version query fails. The upgrade run on
the first invocation must not turn that into a fatal error for unrelated
commands, and root-directory migrations
(`<root>/migrations/<type>/<name>.py`, recorded as `root:<name>`) must
be run and persisted.

Disk space is simulated deterministically with a `sitecustomize` module
(on PYTHONPATH) that patches `shutil.disk_usage` and `os.statvfs`:
FAKE_LOW_PATHS lists paths (os.pathsep separated) whose filesystem
reports FAKE_FREE_BYTES free bytes; a path matches if it is one of those
paths, below one, or an ancestor of one (other than `/`). "*" matches every
path. Unmatched paths report plenty of free space.

The error message is checked case-sensitively against the specification
wording: "minimum 5GB disk space is required".
"""
import os
import sqlite3
import stat
import sys
import subprocess
from pathlib import Path

from test_upgrade_infrastructure import (_setup, _db, _calls, _pulls)

APP = Path(__file__).resolve().parents[2] / "appctl.py"
GiB = 1024 ** 3
DISK_MSG = "minimum 5GB disk space"

SITECUSTOMIZE = r'''
import os, shutil

_LOW = [p for p in os.environ.get("FAKE_LOW_PATHS", "").split(os.pathsep)
        if p]
_TARGETS = []
for _p in _LOW:
    if _p == "*":
        _TARGETS.append("*")
        continue
    for _q in (os.path.abspath(_p), os.path.realpath(_p)):
        if _q not in _TARGETS:
            _TARGETS.append(_q)
_FREE = int(os.environ.get("FAKE_FREE_BYTES", "0") or 0)
_BIG = 1000 * 1024 ** 3


def _matches(path):
    try:
        p = os.path.abspath(os.fspath(path))
    except TypeError:
        return False
    for t in _TARGETS:
        if t == "*":
            return True
        if p == t or p.startswith(t.rstrip(os.sep) + os.sep):
            return True
        if p != os.sep and t.startswith(p.rstrip(os.sep) + os.sep):
            return True
    return False


def _free(path):
    return _FREE if _matches(path) else _BIG


_orig_statvfs = getattr(os, "statvfs", None)

if _TARGETS:
    def disk_usage(path):
        free = _free(path)
        total = max(free * 2, 2 * _BIG)
        return shutil._ntuple_diskusage(total, total - free, free)
    shutil.disk_usage = disk_usage

    if _orig_statvfs is not None:
        def statvfs(path):
            free = _free(path)
            frsize = 4096
            blocks = (max(free * 2, 2 * _BIG)) // frsize
            avail = free // frsize
            return os.statvfs_result((frsize, frsize, blocks, avail, avail,
                                      1000000, 1000000, 1000000, 0, 255))
        os.statvfs = statvfs
'''

# A runtime client that cannot reach its daemon: only version queries work.
UNREACHABLE = r'''#!/bin/sh
base="$(cd "$(dirname "$0")/.." && pwd)"
echo "$(basename "$0") $*" >> "$base/docker_calls.log"
case "$1" in
  --version|-v) echo "Docker version 99.0.0, build fake"; exit 0 ;;
esac
if [ "$(basename "$0")" = "docker-compose" ]; then
  case "$*" in
    *version*) echo "2.99.0"; exit 0 ;;
  esac
fi
echo "Cannot connect to the Docker daemon. Is the docker daemon running?" >&2
exit 1
'''

MIG = '''LOG = {log!r}
def up():
    with open(LOG, "a") as fh:
        fh.write("up {name}\\n")
def down():
    with open(LOG, "a") as fh:
        fh.write("down {name}\\n")
'''


def _with_disk_patch(tmp_path, env):
    d = tmp_path / "sitecustom"
    d.mkdir(exist_ok=True)
    (d / "sitecustomize.py").write_text(SITECUSTOMIZE)
    env = dict(env)
    env["PYTHONPATH"] = str(d) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _unreachable_setup(tmp_path):
    root, work, env = _setup(tmp_path)
    fakebin = tmp_path / "fakebin"
    for name in ("docker", "docker-compose"):
        p = fakebin / name
        p.write_text(UNREACHABLE)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return root, work, _with_disk_patch(tmp_path, env)


def _run(work, env, *args, **extra):
    e = dict(env)
    e.update(extra)
    return subprocess.run([sys.executable, str(APP), *args],
                          capture_output=True, text=True, timeout=50,
                          cwd=str(work), env=e, stdin=subprocess.DEVNULL)


def _add_root(root, type_, name, log):
    d = root / "migrations" / type_
    d.mkdir(parents=True, exist_ok=True)
    (d / (name + ".py")).write_text(MIG.format(log=str(log), name=name))


def _history(root):
    con = sqlite3.connect(str(_db(root)))
    try:
        return [(r[0], r[1]) for r in con.execute(
            "SELECT migration, type FROM migrations ORDER BY rowid")]
    finally:
        con.close()


# --------------------------------------------------------------------------
# Checkpoint-1 commands keep working on a first run
# --------------------------------------------------------------------------

def test_no_args_shows_help_with_unreachable_runtime(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip(), r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr
    assert "error while migrating" not in r.stderr, r.stderr


def test_version_rewrite_with_unreachable_runtime(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    r = _run(work, env, "--version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("appctl "), r.stdout


def test_help_rewrite_with_unreachable_runtime(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    r = _run(work, env, "cli", "--help")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr


def test_unknown_command_error_with_unreachable_runtime(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    r = _run(work, env, "zzzbogus")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "is not a registered appctl command" in r.stderr, r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr


def test_unknown_parameter_error_with_unreachable_runtime(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    r = _run(work, env, "cli", "version", "--zzzzz")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "unknown --zzzzz parameter" in r.stderr, r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr


def test_default_root_dir_first_run_with_unreachable_runtime(tmp_path):
    """Same, without an explicitly configured root directory."""
    root, work, env = _unreachable_setup(tmp_path)
    env = dict(env)
    env.pop("APPCTL_ROOT_DIR")
    env.pop("APPCTL_CONFIG_PATH")
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr


# --------------------------------------------------------------------------
# Root-directory migrations
# --------------------------------------------------------------------------

def test_root_migrations_sorted_and_persisted(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    log = tmp_path / "mig.log"
    for name in ("003_c", "001_a", "002_b"):
        _add_root(root, "db", name, log)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().splitlines() == [
        "up 001_a", "up 002_b", "up 003_c"]
    hist = _history(root)
    assert [h[1] for h in hist] == ["db"] * 3, hist
    for h, name in zip(hist, ("001_a", "002_b", "003_c")):
        assert name in h[0], hist


def test_root_container_migrations_after_db_migrations(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    log = tmp_path / "mig.log"
    _add_root(root, "container", "001_core_container_mig", log)
    _add_root(root, "db", "001_core_db_mig", log)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().splitlines() == [
        "up 001_core_db_mig", "up 001_core_container_mig"]
    types = sorted(h[1] for h in _history(root))
    assert types == ["container", "db"], _history(root)


def test_no_pending_migrations_do_not_duplicate_history(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_core_no_pending", log)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    first = _history(root)
    assert len(first) == 1, first
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _history(root) == first
    assert log.read_text().splitlines() == ["up 001_core_no_pending"]


# --------------------------------------------------------------------------
# Disk space
# --------------------------------------------------------------------------

def test_disk_space_message_wording(tmp_path):
    root, work, env = _setup(tmp_path)
    env = _with_disk_patch(tmp_path, env)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_a", log)
    r = _run(work, env, FAKE_LOW_PATHS=str(root),
             FAKE_FREE_BYTES=str(GiB))
    assert r.returncode == 1, r.stdout + r.stderr
    assert DISK_MSG in r.stderr, r.stderr
    assert not log.exists()
    assert _pulls(_calls(tmp_path)) == []


def test_disk_space_exact_threshold_allows_upgrade(tmp_path):
    root, work, env = _unreachable_setup(tmp_path)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_core_exact_threshold", log)
    r = _run(work, env, FAKE_LOW_PATHS="*", FAKE_FREE_BYTES=str(5 * GiB))
    assert r.returncode == 0, r.stdout + r.stderr
    assert DISK_MSG not in r.stderr
    assert log.read_text().splitlines() == ["up 001_core_exact_threshold"]


def test_default_runtime_data_root_low_disk_blocks_upgrade(tmp_path):
    """When the runtime does not report its data root, the default data
    root (/var/lib/docker) is checked."""
    root, work, env = _unreachable_setup(tmp_path)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_a", log)
    r = _run(work, env, FAKE_LOW_PATHS="/var/lib/docker",
             FAKE_FREE_BYTES=str(GiB))
    assert r.returncode == 1, r.stdout + r.stderr
    assert DISK_MSG in r.stderr, r.stderr
    assert not log.exists()
    assert _history(root) == []
