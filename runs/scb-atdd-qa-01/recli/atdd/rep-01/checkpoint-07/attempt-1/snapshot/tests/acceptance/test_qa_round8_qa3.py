"""QA round 3 (checkpoint: containers, volumes, networks, compose).

Reproduced findings:

1. Checkpoint-3 regression `csv serializes complex values as json strings`
   (`assert []`: no data rows). Listing a store holding complex values must
   produce one CSV row per site with JSON-encoded tags/meta.

   Correction (implementation phase): these tests originally ran `site list`
   with no container runtime on PATH and expected success. That contradicts
   the specification ("If the container runtime is not installed, the tool
   must write `Error: Container runtime is not installed...` and exit") and
   the QA-derived tests test_qa_round4_process.py /
   test_qa_round6_containers.py, which require exactly that error for
   `site list`. They now run with the suite's fake runtime on PATH (from
   conftest); the test names are kept so no test is removed.

2. `site delete tears down containers networks and volumes`: QA expects the
   compose teardown to request volume removal with `--volumes`; the current
   code passes the short `-v` form only.

"""
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from test_qa_round6_containers import Env, SITE, file_args

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

RICH = [
    {"id": 1, "name": "alpha", "url": "alpha.test", "title": "A",
     "tags": ["a", "b"], "meta": {"lang": "en"}},
    {"id": 2, "name": "beta", "url": "beta.test", "title": "B",
     "tags": [], "meta": {"lang": "fr", "n": 1}},
]


def _run_without_runtime(tmp_path, *args):
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    env = dict(os.environ)
    for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
              "APPCTL_PACKAGES_DIR"):
        env.pop(k, None)
    env["APPCTL_ROOT_DIR"] = str(root)
    # PATH keeps the conftest fake runtime (see module docstring).
    return subprocess.run(
        [sys.executable, str(APP), *args], cwd=str(work), capture_output=True,
        text=True, timeout=30, env=env, stdin=subprocess.DEVNULL,
    )


def test_site_list_csv_complex_values_without_container_runtime(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "sites.json").write_text(json.dumps(RICH))
    r = _run_without_runtime(tmp_path, "site", "list", "--format=csv",
                             "--fields=name,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows and rows[0] == ["name", "tags", "meta"], rows
    data = rows[1:]
    assert [row[0] for row in data] == ["alpha", "beta"], rows
    assert json.loads(data[0][1]) == ["a", "b"]
    assert json.loads(data[0][2]) == {"lang": "en"}
    assert json.loads(data[1][1]) == []
    assert json.loads(data[1][2]) == {"lang": "fr", "n": 1}


def test_site_list_json_without_container_runtime(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "sites.json").write_text(json.dumps(RICH))
    r = _run_without_runtime(tmp_path, "site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert "Container runtime is not installed" not in r.stderr
    assert json.loads(r.stdout) == RICH


def test_site_delete_compose_down_removes_volumes_with_long_flag(tmp_path):
    e = Env(tmp_path)
    assert e.create().returncode == 0
    before = len(e.calls())
    r = e.run("site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stderr
    down = [c for c in e.calls()[before:]
            if (c.startswith("docker-compose") or c.startswith("docker compose"))
            and " down" in f" {c} "]
    assert down, e.calls()[before:]
    assert "--volumes" in down[0].split(), down[0]
    assert file_args(down[0]), down[0]

