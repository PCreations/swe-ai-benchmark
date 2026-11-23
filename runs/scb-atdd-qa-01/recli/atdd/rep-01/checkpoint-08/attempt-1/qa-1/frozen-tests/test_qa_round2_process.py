"""QA round 2 (checkpoint: process execution / cache / archives).

1. Exit code -1 warning. QA runs the tool through a launcher (`uv run`), so
   an ignored SIGCHLD in the test process is not what makes an external
   process report -1 for QA. In Python, an external process that is
   killed by signal 1 (SIGHUP) reports return code -1. `site list` detects the
   terminal width with the standard terminal probes (`tput cols` /
   `stty size`) found on PATH. When such a probe reports exit code -1, the
   tool must print the non-halting signal-handling warning on STDERR and
   still list the sites normally.

2. Regression (checkpoint 3): CSV must serialize complex site values (`tags`,
   `meta`) as JSON strings. QA's CSV output had no data rows (`assert []`):
   sites created with `site create` were not listed by `site list`.
   A created site must be saved in the site store, with the standard site
   fields, so it can be listed. Its complex fields are serialized as JSON in
   CSV.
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

FAKE_PROBE = "#!/bin/sh\nkill -HUP $$\nexit 0\n"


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


def _fake_bin(tmp_path):
    d = tmp_path / "fakebin"
    d.mkdir()
    for name in ("tput", "stty"):
        p = d / name
        p.write_text(FAKE_PROBE)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


# 1 -------------------------------------------------------------------------

@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX only")
def test_site_list_warns_when_external_probe_exits_minus_one(tmp_path):
    fake = _fake_bin(tmp_path)
    r = run(tmp_path, "site", "list", path_prefix=fake)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX only")
def test_minus_one_warning_is_non_halting_with_debug(tmp_path):
    fake = _fake_bin(tmp_path)
    r = run(tmp_path, "--debug", "site", "list", path_prefix=fake)
    assert r.returncode == 0, r.stderr
    assert "No sites found" in r.stdout
    assert "Warning" in r.stderr and "signal" in r.stderr.lower(), r.stderr
    assert "-1" in r.stderr, r.stderr


# 2 -------------------------------------------------------------------------

def test_created_sites_csv_serializes_complex_values_as_json(tmp_path):
    for name in ("alpha", "beta"):
        c = run(tmp_path, "site", "create", name, "--type=basic")
        assert c.returncode == 0, c.stderr
    r = run(tmp_path, "site", "list", "--format=csv", "--fields=name,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows and rows[0] == ["name", "tags", "meta"], r.stdout
    data = [row for row in rows[1:] if row]
    assert [row[0] for row in data] == ["alpha", "beta"], r.stdout
    for row in data:
        assert isinstance(json.loads(row[1]), list), row
        assert isinstance(json.loads(row[2]), dict), row
