"""QA round 2 (checkpoint: version upgrade infrastructure).

QA observed that in its environment *every* fresh invocation - including
``appctl help``, ``appctl`` without arguments, ``appctl cli version`` and an
unknown command - failed with::

    Error: Unable to pull nginx:stable-alpine. Please check logs for more details.
    Error: There was some error while migrating. Please check logs.

The tool treated "the runtime does not report the image" as "the image must
change" and pulled it. A fresh environment, or a runtime that cannot be
queried (CLI installed, daemon unreachable), has no installed image to
upgrade, so nothing needs to be pulled and the command must run as before
(checkpoint 1 behaviour).

QA also observed:
* no pull at all when its fake runtime reported (through the image listing)
  an older tag of a managed image while ``docker image inspect`` succeeds for
  any reference ("At least one image pull must occur", and the image pull
  failure scenario exiting 0);
* the disk space check never blocking the upgrade, even though free space
  as seen by the process (``shutil.disk_usage``) was below 5 GiB: the
  check relied on the ``df`` binary only.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_upgrade_infrastructure as base  # noqa: E402

GLOBAL_IMAGE = base.GLOBAL_IMAGE
PULL_ERR = f"Unable to pull {GLOBAL_IMAGE}. Please check logs for more details."

# A docker CLI whose daemon is unreachable: every command fails.
UNREACHABLE_DOCKER = r'''#!{python}
import os, sys
with open({log!r}, "a") as fh:
    fh.write(" ".join([os.path.basename(sys.argv[0])] + sys.argv[1:]) + "\n")
sys.stderr.write("Cannot connect to the Docker daemon. Is the docker daemon running?\n")
sys.exit(1)
'''

SITECUSTOMIZE = r'''
import os, shutil, collections
_low = os.environ.get("FAKE_DU_LOW_PATH")
_low_bytes = int(os.environ.get("FAKE_DU_LOW_BYTES", "0"))
_usage = collections.namedtuple("usage", "total used free")
def disk_usage(path):
    p = os.fspath(path)
    free = 100 * 1024 ** 3
    if _low and _low in str(p):
        free = _low_bytes
    return _usage(free * 2, free, free)
shutil.disk_usage = disk_usage
'''


@pytest.fixture
def fresh(tmp_path):
    e = base.Env(tmp_path)
    assert not e.db.exists()
    return e


def make_unreachable(e):
    for name in ("docker", "docker-compose"):
        p = e.bindir / name
        p.write_text(UNREACHABLE_DOCKER.format(python=sys.executable, log=str(e.calls)))
        p.chmod(0o755)


def no_pull_error(proc):
    assert "Unable to pull" not in proc.stderr, proc.stderr
    assert base.OVERALL_ERR not in proc.stderr, proc.stderr


# ---------------------------------------------------------------------------
# Checkpoint 1 behaviour in a fresh environment with an unreachable runtime
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("args", [(), ("help",)])
def test_unreachable_runtime_fresh_help_works(fresh, args):
    make_unreachable(fresh)
    proc = fresh.run(*args)
    no_pull_error(proc)
    assert proc.returncode == 0, proc.stderr
    assert "usage:" in proc.stdout.lower()


def test_unreachable_runtime_fresh_version_works(fresh):
    make_unreachable(fresh)
    proc = fresh.run("cli", "version")
    no_pull_error(proc)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().startswith("appctl ")


def test_unreachable_runtime_fresh_unknown_command_error(fresh):
    make_unreachable(fresh)
    proc = fresh.run("bogus-command")
    no_pull_error(proc)
    assert proc.returncode == 1
    assert "is not a registered appctl command" in proc.stderr


def test_unreachable_runtime_fresh_runs_migrations(fresh):
    make_unreachable(fresh)
    fresh.migration("alpha", "db", "001_init")
    proc = fresh.run()
    no_pull_error(proc)
    assert proc.returncode == 0, proc.stderr
    assert fresh.mig_events() == ["up alpha:db:001_init"]
    assert len(fresh.records("db")) == 1


# ---------------------------------------------------------------------------
# Image absent from the runtime (nothing installed yet) is not a change
# ---------------------------------------------------------------------------

ABSENT_DOCKER_PATCH = '''
if cmd == "image" and len(args) > 1 and args[1] == "inspect":
    sys.stderr.write("Error: No such image\\n")
    sys.exit(1)
if cmd == "pull":
    sys.stderr.write("Error response from daemon: pull failed\\n")
    sys.exit(1)
'''


def _patch_docker(e, marker, patch):
    p = e.bindir / "docker"
    text = p.read_text()
    assert marker in text
    p.write_text(text.replace(marker, patch + marker, 1))


@pytest.mark.parametrize("args", [(), ("help",), ("cli", "version")])
def test_image_absent_and_pull_failing_does_not_break_commands(fresh, args):
    _patch_docker(fresh, "if cmd == \"images\"", ABSENT_DOCKER_PATCH)
    fresh.migration("alpha", "db", "001_init")
    proc = fresh.run(*args)
    no_pull_error(proc)
    assert proc.returncode == 0, proc.stderr
    assert not any(l.startswith("docker pull") for l in fresh.call_lines())
    assert len(fresh.records("db")) == 1
    assert fresh.stored_version() == base.tool_version()


# ---------------------------------------------------------------------------
# An older tag reported by the image listing must be pulled, even when
# `docker image inspect` succeeds for every reference.
# ---------------------------------------------------------------------------

def test_older_listed_tag_is_pulled(fresh):
    fresh.compose(base.COMPOSE)
    proc = fresh.run(extra={"FAKE_RUNTIME_IMAGES": "nginx:1.20-alpine example/web:1.0.0"})
    assert proc.returncode == 0, proc.stderr
    calls = fresh.call_lines()
    pulls = [l for l in calls if l.startswith("docker pull")]
    assert any(GLOBAL_IMAGE in l for l in pulls), calls
    assert any("example/web:1.2.3" in l for l in pulls), calls
    assert not any("example/cache" in l for l in pulls), calls
    assert "CONCURRENT-PULL" not in calls


def test_older_listed_tag_pull_failure_reports_error(fresh):
    proc = fresh.run(extra={"FAKE_RUNTIME_IMAGES": "nginx:1.20-alpine",
                            "FAKE_PULL_FAIL": GLOBAL_IMAGE})
    assert proc.returncode == 1, proc.stdout
    assert PULL_ERR in proc.stderr
    assert base.OVERALL_ERR in proc.stderr
    assert fresh.stored_version() != base.tool_version()


def test_target_tag_already_listed_is_not_pulled(fresh):
    proc = fresh.run(extra={"FAKE_RUNTIME_IMAGES": f"nginx:1.20-alpine {GLOBAL_IMAGE}",
                            "FAKE_PULL_FAIL": GLOBAL_IMAGE})
    assert proc.returncode == 0, proc.stderr
    assert not any(l.startswith("docker pull") for l in fresh.call_lines())


def test_container_migration_failure_blocks_listed_tag_pull(fresh):
    fresh.migration("alpha", "container", "001_a")
    fresh.migration("beta", "container", "002_fails", fail=True)
    proc = fresh.run(extra={"FAKE_RUNTIME_IMAGES": "nginx:1.20-alpine"})
    assert proc.returncode == 1, proc.stdout
    assert fresh.mig_events() == [
        "up alpha:container:001_a",
        "up beta:container:002_fails",
        "down alpha:container:001_a",
    ]
    assert not any(l.startswith("docker pull") for l in fresh.call_lines())


# ---------------------------------------------------------------------------
# Disk space as seen by the process
# ---------------------------------------------------------------------------

def _sitecustomize(e):
    d = e.tmp / "sitecustom"
    d.mkdir(exist_ok=True)
    (d / "sitecustomize.py").write_text(SITECUSTOMIZE)
    return str(d)


@pytest.mark.parametrize("low", ["root", "docker-data"])
def test_low_disk_usage_blocks_upgrade(fresh, low):
    (fresh.tmp / "docker-data").mkdir(exist_ok=True)
    fresh.migration("alpha", "db", "001_a")
    proc = fresh.run(extra={"PYTHONPATH": _sitecustomize(fresh),
                            "FAKE_DU_LOW_PATH": str(fresh.tmp / low),
                            "FAKE_DU_LOW_BYTES": str(5 * 1024 ** 3 - 1),
                            "FAKE_RUNTIME_IMAGES": "nginx:1.20-alpine"})
    assert proc.returncode == 1, proc.stdout
    assert "minimum 5gb disk space" in proc.stderr.lower(), proc.stderr
    assert fresh.mig_events() == []
    assert fresh.records() == []
    calls = fresh.call_lines()
    assert not any(l.startswith("docker pull") for l in calls)
    assert not any(" prune" in l for l in calls)


def test_exact_5gib_disk_usage_allows_upgrade(fresh):
    (fresh.tmp / "docker-data").mkdir(exist_ok=True)
    fresh.migration("alpha", "db", "001_a")
    proc = fresh.run(extra={"PYTHONPATH": _sitecustomize(fresh),
                            "FAKE_DU_LOW_PATH": str(fresh.tmp),
                            "FAKE_DU_LOW_BYTES": str(5 * 1024 ** 3)})
    assert proc.returncode == 0, proc.stderr
    assert len(fresh.records("db")) == 1
