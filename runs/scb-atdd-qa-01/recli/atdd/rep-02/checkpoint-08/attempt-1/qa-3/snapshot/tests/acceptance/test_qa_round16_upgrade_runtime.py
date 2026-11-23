"""QA round 16: upgrade (checkpoint 7) regressions.

QA's upgrade scenarios run `appctl` (root help) and observed no image pull
(a failing pull did not turn into exit code 1) and a low-space runtime data
root not blocking the upgrade: the runtime state was not observed. Only a
daemon connection error proves the runtime unreachable; a client that does
not support the `info --format` query must still be treated as reachable,
with its data root read from the plain `info` report.
"""
import stat

from test_qa_round13_upgrade import (_setup, _with_disk_patch, _run,
                                     _add_root, _history, GiB, DISK_MSG)
from test_upgrade_infrastructure import _pulls, _calls

PLAIN_INFO_ONLY = r'''#!/bin/sh
base="$(cd "$(dirname "$0")/.." && pwd)"
echo "$(basename "$0") $*" >> "$base/docker_calls.log"
if [ "$(basename "$0")" = "docker-compose" ]; then
  case "$*" in *version*) echo "2.99.0" ;; esac
  exit 0
fi
case "$1" in
  --version) echo "Docker version 99.0.0, build fake"; exit 0 ;;
  info)
    if [ "$#" -gt 1 ]; then echo "unknown flag: --format" >&2; exit 125; fi
    echo "Server:"
    echo " Docker Root Dir: ${FAKE_DATA_ROOT:-$base}"
    exit 0 ;;
  image|inspect) echo "Error: No such image" >&2; exit 1 ;;
  pull)
    if [ "$FAKE_FAIL_PULL" = "1" ]; then echo "pull failed" >&2; exit 1; fi
    exit 0 ;;
esac
exit 0
'''


def _plain_setup(tmp_path):
    root, work, env = _setup(tmp_path)
    for name in ("docker", "docker-compose"):
        p = tmp_path / "fakebin" / name
        p.write_text(PLAIN_INFO_ONLY)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return root, work, _with_disk_patch(tmp_path, env)


def test_images_pulled_when_info_format_unsupported(tmp_path):
    root, work, env = _plain_setup(tmp_path)
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _pulls(_calls(tmp_path)), _calls(tmp_path)


def test_pull_failure_errors_when_info_format_unsupported(tmp_path):
    root, work, env = _plain_setup(tmp_path)
    r = _run(work, env, FAKE_FAIL_PULL="1")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Unable to pull" in r.stderr


def test_low_runtime_data_root_blocks_upgrade(tmp_path):
    root, work, env = _plain_setup(tmp_path)
    data_root = tmp_path / "runtime_data"
    data_root.mkdir()
    _add_root(root, "db", "001_blocked", tmp_path / "mig.log")
    r = _run(work, env, FAKE_DATA_ROOT=str(data_root),
             FAKE_LOW_PATHS=str(data_root), FAKE_FREE_BYTES=str(GiB))
    assert r.returncode == 1, r.stdout + r.stderr
    assert DISK_MSG in r.stderr
    assert not (tmp_path / "mig.log").exists()


def test_root_migration_recorded_when_info_format_unsupported(tmp_path):
    root, work, env = _plain_setup(tmp_path)
    _add_root(root, "db", "001_a", tmp_path / "mig.log")
    r = _run(work, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert ("root:001_a", "db") in _history(root)
