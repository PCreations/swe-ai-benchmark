"""QA round 5 (QA round 3 of the persistent-state checkpoint).

Two regressions from earlier checkpoints are still reported:

1. [checkpoint 4] Exit code -1 warning. QA's plain `site list` printed
   `No sites found (format: table).` with an empty STDERR. Earlier rounds
   covered SIGCHLD being ignored, probes killed by SIGHUP (Python's -1) and a
   missing `docker` executable. These cases were not covered yet:
   - On POSIX, a process that calls `exit(-1)` (shell `exit -1` in bash,
     `sys.exit(-1)` in Python) is seen by its parent with exit status 255, the
     8-bit form of -1. A container-engine check that exits like this exited
     with code -1, so the tool must print the signal-handling warning.
   - A check process killed by a signal (no normal exit status can be
     collected) must also be reported as -1 with the warning.
   In both cases the warning does not halt the command: `site list` still
   succeeds.

2. [checkpoint 3] CSV serializes complex values as JSON strings. QA's
   assertion was `assert []`: the CSV output had no rows at all, so stdout was
   empty. This means `site list` failed, not that it listed nothing. One store
   shape still fails: a JSON object that wraps the site array,
   `{"sites": [...]}`. Its sites must be listed, and their complex values must
   appear in CSV as JSON strings.
"""
import csv
import io
import json
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def run(tmp_path, *args, path_prefix=None, timeout=30):
    env = dict(os.environ)
    for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
              "APPCTL_PACKAGES_DIR", "APPCTL_CACHE_DIR"):
        env.pop(k, None)
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    env["APPCTL_ROOT_DIR"] = str(root)
    if path_prefix is not None:
        env["PATH"] = str(path_prefix) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(work), capture_output=True, text=True, timeout=timeout,
        env=env, stdin=subprocess.DEVNULL,
    )


def _fake_docker(tmp_path, body):
    d = tmp_path / "fakebin"
    d.mkdir()
    p = d / "docker"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


# 1 -------------------------------------------------------------------------

@pytest.mark.skipif(os.name != "posix", reason="POSIX only")
def test_site_list_warns_when_docker_check_exits_minus_one_as_255(tmp_path):
    fake = _fake_docker(tmp_path, "exit 255")
    r = run(tmp_path, "site", "list", path_prefix=fake)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "-1" in r.stderr, r.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX only")
def test_site_list_warns_when_docker_check_is_killed_by_signal(tmp_path):
    fake = _fake_docker(tmp_path, "kill -KILL $$\nexit 0")
    r = run(tmp_path, "site", "list", path_prefix=fake)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "-1" in r.stderr, r.stderr


# 2 -------------------------------------------------------------------------

def test_csv_complex_values_from_wrapped_sites_store(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "sites.json").write_text(json.dumps({"sites": [
        {"id": 1, "url": "example.test", "title": "Example",
         "tags": ["a", "b"], "meta": {"k": "v"}},
        {"id": 2, "url": "other.test", "title": "Other", "tags": [], "meta": {}},
    ]}))
    r = run(tmp_path, "site", "list", "--format=csv", "--fields=url,tags,meta")
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows, r.stderr
    assert r.returncode == 0, r.stderr
    assert rows[0] == ["url", "tags", "meta"], r.stdout
    assert rows[1:] == [["example.test", '["a","b"]', '{"k":"v"}'],
                        ["other.test", "[]", "{}"]], r.stdout
