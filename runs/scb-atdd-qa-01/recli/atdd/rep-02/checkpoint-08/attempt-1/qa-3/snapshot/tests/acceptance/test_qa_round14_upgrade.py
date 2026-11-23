"""QA round 14 (QA report round 3): upgrade with partially working runtimes.

QA's report shows every checkpoint-1 regression scenario (help,
`--version`, unknown command errors...) and the migration scenarios
failing on a first run with `Unable to pull appctl/mariadb:v1.0.0` +
exit 1, after migrations were run (`Running db migration: root:...`).
So in QA's environment the runtime looks reachable to the tool (its
`info` query exits 0) while pulls fail. Round 13 only covered a client
whose `info` query fails. Covered here:

* A client that cannot reach its daemon but whose `info` command still
  exits 0 (older docker CLIs do this: the connection error is printed on
  stderr, stdout is empty / client-only). Every other runtime command
  fails with the daemon connection error. Unrelated commands must keep
  working and migrations must be run and persisted.
* The runtime reports its data root only as part of its human readable
  `info` output (" Docker Root Dir: <path>") or as JSON, whatever the
  arguments. The low-disk check on that data root must still apply
  (QA: "runtime disk space failure blocks upgrade mutations" got the pull
  error instead of the disk-space error).
* Target images already present in the runtime (observed runtime image
  state equals the target versions) do not need to change: nothing is
  pulled, even on a first run, and a failing registry does not matter.

Disk space is simulated with the `sitecustomize` patch of round 13.
"""
import stat

import pytest

from test_upgrade_infrastructure import _setup, _calls, _pulls
from test_qa_round13_upgrade import (_with_disk_patch, _run, _add_root,
                                     _history, DISK_MSG, GiB)

TARGET_IMAGES = ["appctl/nginx-proxy:v1.0.0", "appctl/mariadb:v1.0.0",
                 "appctl/redis:v1.0.0", "appctl/php:v1.0.0",
                 "appctl/nginx:v1.0.0"]

# Daemon unreachable, but `info` exits 0 (error on stderr only).
INFO_ZERO_UNREACHABLE = r'''#!/bin/sh
base="$(cd "$(dirname "$0")/.." && pwd)"
echo "$(basename "$0") $*" >> "$base/docker_calls.log"
case "$1" in
  --version|-v) echo "Docker version 19.03.0, build fake"; exit 0 ;;
esac
if [ "$(basename "$0")" = "docker-compose" ]; then
  case "$*" in
    *version*) echo "2.99.0"; exit 0 ;;
  esac
fi
if [ "$1" = "info" ]; then
  case "$*" in
    *--format*|*-f*) echo "" ;;
    *) printf 'Client:\n Debug Mode: false\n\nServer:\n' ;;
  esac
  echo "ERROR: Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?" >&2
  echo "errors pretty printing info" >&2
  exit 0
fi
echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?" >&2
exit 1
'''

# Reachable runtime; `info` ignores its arguments and prints the data root
# in the given style. Everything else succeeds.
INFO_STYLE = r'''#!/bin/sh
base="$(cd "$(dirname "$0")/.." && pwd)"
echo "$(basename "$0") $*" >> "$base/docker_calls.log"
case "$1" in
  --version|-v) echo "Docker version 99.0.0, build fake"; exit 0 ;;
esac
if [ "$(basename "$0")" = "docker-compose" ]; then
  case "$*" in
    *version*) echo "2.99.0"; exit 0 ;;
  esac
  exit 0
fi
if [ "$1" = "info" ] || [ "$1 $2" = "system info" ]; then
  %s
  exit 0
fi
case "$1 $2" in
  "image inspect"|"inspect "*) echo "Error: No such object" >&2; exit 1 ;;
esac
exit 0
'''

TEXT_INFO = (
    "printf 'Client:\\n Debug Mode: false\\n\\nServer:\\n Containers: 0\\n"
    " Server Version: 99.0.0\\n Storage Driver: overlay2\\n"
    " Docker Root Dir: %s\\n Debug Mode: false\\n'")
JSON_INFO = ("printf '{\"ServerVersion\": \"99.0.0\", "
             "\"DockerRootDir\": \"%s\", \"Driver\": \"overlay2\"}\\n'")

# Reachable runtime that already has every target image; pulls fail.
IMAGES_PRESENT = r'''#!/bin/sh
base="$(cd "$(dirname "$0")/.." && pwd)"
echo "$(basename "$0") $*" >> "$base/docker_calls.log"
IMAGES="%s"
case "$1" in
  --version|-v) echo "Docker version 99.0.0, build fake"; exit 0 ;;
esac
if [ "$(basename "$0")" = "docker-compose" ]; then
  case "$*" in
    *version*) echo "2.99.0"; exit 0 ;;
  esac
  exit 0
fi
case "$1" in
  info) echo "$base/docker-data"; exit 0 ;;
  pull) echo "Error response from daemon: pull access denied" >&2; exit 1 ;;
  images)
    for i in $IMAGES; do echo "$i"; done; exit 0 ;;
esac
case "$1 $2" in
  "image pull") echo "Error response from daemon: pull access denied" >&2
                exit 1 ;;
  "image ls"|"image list")
    for i in $IMAGES; do echo "$i"; done; exit 0 ;;
esac
if [ "$1 $2" = "image inspect" ] || [ "$1" = "inspect" ]; then
  last=""
  for a in "$@"; do last="$a"; done
  for i in $IMAGES; do
    if [ "$i" = "$last" ]; then echo "sha256:0123456789abcdef"; exit 0; fi
  done
  echo "Error: No such image: $last" >&2
  exit 1
fi
exit 0
'''


def _install_fake(tmp_path, script):
    root, work, env = _setup(tmp_path)
    fakebin = tmp_path / "fakebin"
    for name in ("docker", "docker-compose"):
        p = fakebin / name
        p.write_text(script)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    (tmp_path / "docker-data").mkdir(exist_ok=True)
    return root, work, _with_disk_patch(tmp_path, env)


# --------------------------------------------------------------------------
# `info` exits 0 although the daemon is unreachable
# --------------------------------------------------------------------------

@pytest.mark.parametrize("args", [(), ("--version",), ("cli", "--help"),
                                  ("help", "cli", "version")])
def test_info_zero_unreachable_cp1_commands_succeed(tmp_path, args):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
    r = _run(work, env, *args)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip(), r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr
    assert "error while migrating" not in r.stderr, r.stderr


def test_info_zero_unreachable_unknown_command_error(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
    r = _run(work, env, "zzzbogus")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "is not a registered appctl command" in r.stderr, r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr


def test_info_zero_unreachable_unknown_parameter_error(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
    r = _run(work, env, "cli", "version", "--zzzzz")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "unknown --zzzzz parameter" in r.stderr, r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr


def test_info_zero_unreachable_migrations_sorted_and_persisted(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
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


def test_info_zero_unreachable_container_migrations_after_db(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
    log = tmp_path / "mig.log"
    _add_root(root, "container", "001_core_container_mig", log)
    _add_root(root, "db", "001_core_db_mig", log)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().splitlines() == [
        "up 001_core_db_mig", "up 001_core_container_mig"]
    assert sorted(h[1] for h in _history(root)) == ["container", "db"]


def test_info_zero_unreachable_no_pending_no_duplicates(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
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


def test_info_zero_unreachable_exact_threshold_allows_upgrade(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_core_exact_threshold", log)
    r = _run(work, env, FAKE_LOW_PATHS="*", FAKE_FREE_BYTES=str(5 * GiB))
    assert r.returncode == 0, r.stdout + r.stderr
    assert DISK_MSG not in r.stderr
    assert log.read_text().splitlines() == ["up 001_core_exact_threshold"]


def test_info_zero_unreachable_low_default_data_root_blocks(tmp_path):
    root, work, env = _install_fake(tmp_path, INFO_ZERO_UNREACHABLE)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_a", log)
    r = _run(work, env, FAKE_LOW_PATHS="/var/lib/docker",
             FAKE_FREE_BYTES=str(GiB))
    assert r.returncode == 1, r.stdout + r.stderr
    assert DISK_MSG in r.stderr, r.stderr
    assert not log.exists()
    assert _history(root) == []


# --------------------------------------------------------------------------
# Runtime data root reported in human readable / JSON `info` output
# --------------------------------------------------------------------------

@pytest.mark.parametrize("style", [TEXT_INFO, JSON_INFO],
                         ids=["text", "json"])
def test_runtime_data_root_low_disk_blocks_upgrade(tmp_path, style):
    data = tmp_path / "docker-data"
    script = INFO_STYLE % (style % str(data))
    root, work, env = _install_fake(tmp_path, script)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_core_runtime_disk", log)
    r = _run(work, env, FAKE_LOW_PATHS=str(data), FAKE_FREE_BYTES=str(GiB))
    assert r.returncode == 1, r.stdout + r.stderr
    assert DISK_MSG in r.stderr, r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr
    assert not log.exists()
    assert _history(root) == []
    assert _pulls(_calls(tmp_path)) == [], _calls(tmp_path)


@pytest.mark.parametrize("style", [TEXT_INFO, JSON_INFO],
                         ids=["text", "json"])
def test_runtime_data_root_enough_disk_allows_upgrade(tmp_path, style):
    data = tmp_path / "docker-data"
    script = INFO_STYLE % (style % str(data))
    root, work, env = _install_fake(tmp_path, script)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_core_runtime_disk", log)
    r = _run(work, env, FAKE_LOW_PATHS=str(data),
             FAKE_FREE_BYTES=str(5 * GiB))
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().splitlines() == ["up 001_core_runtime_disk"]


# --------------------------------------------------------------------------
# Images already at their target versions are not pulled
# --------------------------------------------------------------------------

def test_present_target_images_not_pulled_on_first_run(tmp_path):
    script = IMAGES_PRESENT % " ".join(TARGET_IMAGES)
    root, work, env = _install_fake(tmp_path, script)
    log = tmp_path / "mig.log"
    _add_root(root, "db", "001_core_db_mig", log)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr
    assert _pulls(_calls(tmp_path)) == [], _calls(tmp_path)
    assert log.read_text().splitlines() == ["up 001_core_db_mig"]
    assert len(_history(root)) == 1


def test_missing_target_image_still_pulled(tmp_path):
    """Only images whose observed state differs are pulled."""
    present = [i for i in TARGET_IMAGES if i != "appctl/mariadb:v1.0.0"]
    script = IMAGES_PRESENT % " ".join(present)
    root, work, env = _install_fake(tmp_path, script)
    r = _run(work, env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert ("Unable to pull appctl/mariadb:v1.0.0. Please check logs for "
            "more details.") in r.stderr, r.stderr
    pulled = [c[-1] for c in _pulls(_calls(tmp_path))]
    assert pulled == ["appctl/mariadb:v1.0.0"], _calls(tmp_path)
