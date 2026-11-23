"""QA round 1 (checkpoint: process execution / cache / archives).

Reproductions of the four scenarios QA reported as failing:

1. `--debug help`: detailed command execution must be observable in the debug
   log -- the executed command, any output, and the *return code* are logged.
   QA's debug output contained no return-code line at all.
2. Re-dispatch JSON parse mode needs a command that emits JSON on stdout;
   QA ran `cli info --format=json` and got
   `Error: Parameter errors: unknown --format parameter`.
3. Exit code -1: when the process runs with SIGCHLD ignored, child exit
   statuses cannot be collected (PHP-style proc_close returns -1). QA ran
   `site list` in such an environment and expected the non-halting signal
   handling warning on STDERR; STDERR was empty.
4. Regression (checkpoint 3): complex values in CSV output must be JSON
   strings in compact JSON encoding (`["a","b"]`, `{"k":"v"}`), as produced
   by a standard JSON encoder without extra whitespace.
"""
import csv
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def _env(tmp_path):
    env = dict(os.environ)
    for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
              "APPCTL_PACKAGES_DIR", "APPCTL_CACHE_DIR"):
        env.pop(k, None)
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    env["APPCTL_ROOT_DIR"] = str(root)
    return env


def run(tmp_path, *args, preexec_fn=None, timeout=30):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(work), capture_output=True, text=True, timeout=timeout,
        env=_env(tmp_path), stdin=subprocess.DEVNULL, preexec_fn=preexec_fn,
    )


# 1 -------------------------------------------------------------------------

def test_debug_help_logs_external_command_return_code(tmp_path):
    r = run(tmp_path, "--debug", "help")
    assert r.returncode == 0, r.stderr
    assert "return code" in r.stderr.lower(), r.stderr


# 2 -------------------------------------------------------------------------

def test_cli_info_format_json_is_parseable(tmp_path):
    r = run(tmp_path, "cli", "info", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict) and data


# 3 -------------------------------------------------------------------------

def _ignore_sigchld():
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="POSIX only")
def test_site_list_with_sigchld_ignored_warns_about_signal_handling(tmp_path):
    r = run(tmp_path, "site", "list", preexec_fn=_ignore_sigchld)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr


# 4 -------------------------------------------------------------------------

SITES = [
    {"id": 1, "url": "example.test", "title": "Example", "tags": ["a", "b"], "meta": {"k": "v"}},
    {"id": 2, "url": "other.test", "title": "Other", "tags": [], "meta": {}},
]


def test_csv_complex_values_are_compact_json_strings(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "sites.json").write_text(json.dumps(SITES))
    r = run(tmp_path, "site", "list", "--format=csv", "--fields=id,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["id", "tags", "meta"]
    assert rows[1] == ["1", '["a","b"]', '{"k":"v"}']
    assert rows[2] == ["2", "[]", "{}"]
