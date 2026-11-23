"""QA round 3 (process execution).

QA still observed, for `site list` launched through an intermediate launcher
(`uv run`), (1) no return-code line in the debug output and (2) no signal
handling warning when the spawned process yields exit code -1. Ignoring
SIGCHLD in the launcher does not survive QA's launcher, so QA's -1 comes from
the spawned helper process itself: the helper is resolved through PATH (as an
external command is) and terminates with status -1 (killed by SIGHUP).

These tests place such helpers (`python3` / `python`) first on PATH and
require that `site list` really executes the external command found on PATH
through the detailed execution path, logging the command, its non-empty
STDERR and the return code (-1) at debug level, and emitting the non-halting
signal handling warning on STDERR.
"""
import os
import re
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"

HELPER = """#!/bin/sh
echo "helper-stderr-marker" 1>&2
kill -HUP $$
exit 3
"""


def _env(tmp_path):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    for name in ("python3", "python"):
        p = fakebin / name
        p.write_text(HELPER)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(root / "config" / "config.yml")
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    return env


def _run(tmp_path, *args):
    return subprocess.run([sys.executable, str(APP), *args],
                          capture_output=True, text=True, timeout=30,
                          cwd=str(tmp_path), env=_env(tmp_path),
                          stdin=subprocess.DEVNULL)


pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGHUP"),
                                reason="POSIX only")


def test_site_list_warns_when_path_helper_exits_minus_one(tmp_path):
    r = _run(tmp_path, "site", "list")
    # Non-halting: the table is still printed.
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Format: table" in r.stdout, r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr


def test_debug_site_list_logs_detailed_execution_of_path_helper(tmp_path):
    r = _run(tmp_path, "--debug", "site", "list")
    assert r.returncode == 0, (r.stdout, r.stderr)
    lower = r.stderr.lower()
    assert re.search(r"return code: -1\b", lower), r.stderr
    rc_pos = lower.index("return code: -1")
    before = lower[:rc_pos]
    # The command is logged before running, its stderr after, then the code.
    assert "helper-stderr-marker" in before, r.stderr
    assert before.index("running command") < before.index(
        "helper-stderr-marker"), r.stderr
    assert "warning" in lower[rc_pos:], r.stderr
