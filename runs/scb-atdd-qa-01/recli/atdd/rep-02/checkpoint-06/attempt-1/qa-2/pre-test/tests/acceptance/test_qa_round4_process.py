"""Acceptance tests reproducing QA round 1 failures for the process-execution
checkpoint (plus one checkpoint-3 regression).

1. "detailed execution captures all fields": QA ran `site list` with debug
   enabled and found no return-code line in the debug output (only bootstrap
   lines). `site list` must perform its work through the detailed command
   execution path, which logs the command, non-empty stdout/stderr and then
   the return code at debug level.
2. "exit code negative 1 warning": QA ran `site list` with a signal handling
   configuration that makes the spawned process's exit status unobtainable
   (SIGCHLD ignored, which children inherit). The process result is then -1
   and a non-halting warning about signal handling must go to STDERR; the
   command still succeeds and prints its table.
3. Checkpoint 3 regression "csv serializes complex values as json strings":
   the `meta` column of the first `site list --format=csv` row must be the
   JSON string '{"owner": "ops"}'.
"""
import csv
import io
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"


@pytest.fixture
def run(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "appctl_root"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    gcfg = root / "config" / "config.yml"
    gcfg.parent.mkdir()

    def _run(*args, preexec_fn=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(home)
        env["APPCTL_ROOT_DIR"] = str(root)
        env["APPCTL_CONFIG_PATH"] = str(gcfg)
        env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
        return subprocess.run(
            [sys.executable, str(APP), *args],
            capture_output=True, text=True, timeout=30,
            cwd=str(project), env=env, stdin=subprocess.DEVNULL,
            preexec_fn=preexec_fn,
        )

    return _run


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


def test_debug_site_list_logs_command_execution_and_return_code(run):
    r = ok(run("--debug", "site", "list"))
    assert "Format: table" in r.stdout, r.stdout
    lines = r.stderr.splitlines()
    assert any(re.search(r"return code", l, re.I) for l in lines), r.stderr
    rc_lines = [l for l in lines if re.search(r"return code", l, re.I)]
    assert all(l.startswith("Debug") for l in rc_lines), r.stderr
    assert any(re.search(r"\b0\b", l) for l in rc_lines), r.stderr


def test_debug_site_list_logs_command_before_return_code(run):
    r = ok(run("--debug", "site", "list"))
    lower = r.stderr.lower()
    assert "return code" in lower, r.stderr
    rc_pos = lower.index("return code")
    # The executed command is logged (at debug level) before the return code.
    before = lower[:rc_pos]
    assert "running" in before or "command" in before, r.stderr


def _ignore_sigchld():
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="POSIX only")
def test_exit_code_minus_one_emits_signal_warning(run):
    r = run("site", "list", preexec_fn=_ignore_sigchld)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Format: table" in r.stdout, r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr
    assert "-1" in r.stderr, r.stderr


def test_csv_first_row_meta_serialized_as_json_string(run):
    r = ok(run("site", "list", "--format=csv"))
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert rows, r.stdout
    assert rows[0]["meta"] == '{"owner": "ops"}', r.stdout


def test_json_first_item_meta(run):
    data = json.loads(ok(run("site", "list", "--format=json")).stdout)
    assert data[0]["meta"] == {"owner": "ops"}, data
