"""Acceptance tests reproducing the QA round 2 failure for the output-formatting
checkpoint.

QA's scenario "csv serializes complex values as json strings" runs
`site list --format=csv` selecting a `meta` field and got
`Error: Invalid field: meta.` (exit 1). The site result items must expose a
complex-valued `meta` field (an object/array), which `table` and `csv` output
must serialize as a JSON string.
"""
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"


@pytest.fixture
def run(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    gcfg = tmp_path / "global" / "config.yml"
    gcfg.parent.mkdir()

    def _run(*args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(home)
        env["APPCTL_ROOT_DIR"] = str(root)
        env["APPCTL_CONFIG_PATH"] = str(gcfg)
        return subprocess.run(
            [sys.executable, str(APP), *args],
            capture_output=True, text=True, timeout=30,
            cwd=str(project), env=env, stdin=subprocess.DEVNULL,
        )

    return _run


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


def test_site_list_json_items_have_complex_meta(run):
    data = json.loads(ok(run("site", "list", "--format=json")).stdout)
    assert data
    for item in data:
        assert "meta" in item, item
        assert isinstance(item["meta"], (list, dict)), item


def test_site_list_csv_serializes_meta_as_json_string(run):
    r = ok(run("site", "list", "--format=csv", "--fields=name,meta"))
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["name", "meta"], r.stdout
    assert len(rows) > 1
    data = json.loads(ok(run("site", "list", "--format=json")).stdout)
    by_name = {i["name"]: i for i in data}
    for name, meta in rows[1:]:
        assert json.loads(meta) == by_name[name]["meta"], r.stdout


def test_site_list_csv_default_columns_include_meta_as_json(run):
    r = ok(run("site", "list", "--format=csv"))
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert rows
    for row in rows:
        assert "meta" in row, r.stdout
        assert isinstance(json.loads(row["meta"]), (list, dict))


def test_site_list_table_serializes_meta_as_json_string(run):
    data = json.loads(ok(run("site", "list", "--format=json")).stdout)
    r = ok(run("site", "list", "--fields=name,meta"))
    for item in data:
        assert json.dumps(item["meta"]) in r.stdout, r.stdout


def test_site_list_single_field_meta(run):
    r = ok(run("site", "list", "--format=csv", "--field=meta"))
    assert r.stdout.strip()
