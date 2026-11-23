"""QA round 3 (checkpoint: process execution / cache / archives).

1. Exit code -1 warning. Rounds 1 and 2 covered SIGCHLD being ignored and the
   terminal-width probes (`tput` / `stty`). QA still saw no warning with
   `site list`. The site commands check their runtime requirements before
   they run: they call the container engine (`docker ps`, and the
   `docker-compose` presence check) through the success-only exec path,
   which logs the command and its result. The check does not halt.
   When that external process exits with code -1 (in Python, a process
   killed by SIGHUP reports -1), the tool must print the signal-handling
   warning on STDERR and still list the sites normally.

2. Regression (checkpoint 3): CSV must serialize complex site values as JSON
   strings. QA's CSV output had no matching rows (`assert []`). Complex values
   set on a site through `site update <name> --<field>=<value>` must be saved
   in the store, so `site list --format=csv` shows them as JSON strings.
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

FAKE_SIGHUP = "#!/bin/sh\nkill -HUP $$\nexit 0\n"


def _env(tmp_path, path_prefix=None):
    env = dict(os.environ)
    for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
              "APPCTL_PACKAGES_DIR", "APPCTL_CACHE_DIR"):
        env.pop(k, None)
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    env["APPCTL_ROOT_DIR"] = str(root)
    if path_prefix:
        env["PATH"] = str(path_prefix) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    return env


def run(tmp_path, *args, path_prefix=None, timeout=30):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(work), capture_output=True, text=True, timeout=timeout,
        env=_env(tmp_path, path_prefix), stdin=subprocess.DEVNULL,
    )


def _fake_docker(tmp_path):
    d = tmp_path / "fakebin"
    d.mkdir()
    for name in ("docker", "docker-compose"):
        p = d / name
        p.write_text(FAKE_SIGHUP)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


# 1 -------------------------------------------------------------------------

@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX only")
def test_site_list_warns_when_docker_check_exits_minus_one(tmp_path):
    fake = _fake_docker(tmp_path)
    r = run(tmp_path, "site", "list", path_prefix=fake)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX only")
def test_docker_check_is_logged_at_debug_level(tmp_path):
    fake = _fake_docker(tmp_path)
    r = run(tmp_path, "--debug", "site", "list", path_prefix=fake)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "docker" in r.stderr, r.stderr
    assert "Warning" in r.stderr and "-1" in r.stderr, r.stderr


# 2 -------------------------------------------------------------------------

def test_site_update_complex_values_listed_as_json_in_csv(tmp_path):
    c = run(tmp_path, "site", "create", "alpha", "--type=basic")
    assert c.returncode == 0, c.stderr
    u = run(tmp_path, "site", "update", "alpha", "--title=Alpha",
            '--tags=["a","b"]', '--meta={"k":"v"}')
    assert u.returncode == 0, u.stderr
    r = run(tmp_path, "site", "list", "--format=csv", "--fields=name,title,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows and rows[0] == ["name", "title", "tags", "meta"], r.stdout
    data = [row for row in rows[1:] if row and row[0] == "alpha"]
    assert data, r.stdout
    assert data[0][1] == "Alpha", r.stdout
    assert json.loads(data[0][2]) == ["a", "b"], r.stdout
    assert json.loads(data[0][3]) == {"k": "v"}, r.stdout
