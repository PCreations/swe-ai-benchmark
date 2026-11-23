"""QA round 4 (QA round 2 of the persistent-state checkpoint).

Two regressions from earlier checkpoints are still reported:

1. [checkpoint 4] Exit code -1 warning. QA runs plain `site list` with no
   `docker` installed in its environment, and STDOUT was
   `No sites found (format: table).` with an empty STDERR. Earlier rounds
   covered SIGCHLD being ignored and probes killed by SIGHUP. A case none of
   them covered: the container-engine requirement check (`docker ps`) cannot
   be spawned because the executable does not exist. In that case the
   process runner returns exit code -1 (no exit status could be collected).
   The tool must then print the non-halting signal-handling warning on
   STDERR, and `site list` must still succeed.

2. [checkpoint 3] CSV serializes complex values as JSON strings. QA got no
   data rows (`assert []`), so `site list` printed no rows for the sites in
   the store. This test checks one more store shape: a JSON object keyed by
   site name, where each value holds the record. Its sites must be listed,
   and their complex values must appear in CSV as JSON strings.
"""
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def run(tmp_path, *args, path=None, timeout=30):
    env = dict(os.environ)
    for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
              "APPCTL_PACKAGES_DIR", "APPCTL_CACHE_DIR"):
        env.pop(k, None)
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    env["APPCTL_ROOT_DIR"] = str(root)
    if path is not None:
        env["PATH"] = str(path)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(work), capture_output=True, text=True, timeout=timeout,
        env=env, stdin=subprocess.DEVNULL,
    )


# 1 -------------------------------------------------------------------------

def test_site_list_errors_when_docker_is_missing(tmp_path):
    # Corrected (container-operations checkpoint, QA round 1): the spec now
    # requires "Error: Container runtime is not installed. ..." on STDERR and
    # an exit when the runtime is absent; QA rejected the former
    # "warn with -1 and exit 0" behaviour this test used to assert.
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    r = run(tmp_path, "site", "list", path=empty_bin)
    assert r.returncode == 1, r.stderr
    assert ("Error: Container runtime is not installed. Please install the container "
            "runtime to run AppCtl.") in r.stderr, r.stderr


# 2 -------------------------------------------------------------------------

def test_csv_complex_values_from_name_keyed_store(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "sites.json").write_text(json.dumps({
        "example.test": {"id": 1, "url": "example.test", "title": "Example",
                         "tags": ["a", "b"], "meta": {"k": "v"}},
    }))
    r = run(tmp_path, "site", "list", "--format=csv", "--fields=url,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows and rows[0] == ["url", "tags", "meta"], r.stdout
    data = [row for row in rows[1:] if row and row[0] == "example.test"]
    assert data, r.stdout
    assert json.loads(data[0][1]) == ["a", "b"]
    assert json.loads(data[0][2]) == {"k": "v"}
