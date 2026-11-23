"""Acceptance tests reproducing the QA round 3 failure for the output-formatting
checkpoint.

QA's scenario "csv serializes complex values as json strings" reads the
`tags` column of the first `site list --format=csv` result row and expects the
JSON string '["prod", "blue"]'; the current program yields
'["production", "blog"]'. The first listed site must therefore carry the
list-valued tags ["prod", "blue"], serialized in CSV as a JSON string.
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
EXPECTED_TAGS = '["prod", "blue"]'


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


def test_csv_first_row_tags_serialized_as_json_string(run):
    r = ok(run("site", "list", "--format=csv"))
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert rows, r.stdout
    assert rows[0]["tags"] == EXPECTED_TAGS, r.stdout


def test_csv_fields_name_tags_first_row(run):
    r = ok(run("site", "list", "--format=csv", "--fields=name,tags"))
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["name", "tags"], r.stdout
    assert rows[1][1] == EXPECTED_TAGS, r.stdout


def test_json_first_item_tags_is_list(run):
    data = json.loads(ok(run("site", "list", "--format=json")).stdout)
    assert data[0]["tags"] == ["prod", "blue"], data
