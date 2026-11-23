"""Acceptance tests reproducing QA round 1 failures for the output-formatting
checkpoint.

QA's scenarios use `site list` as a real result-producing command: its output
under --format/--fields/--field must be the rendered result items (fields
include at least `name`, `status` and the complex-valued `tags`), not an echo
of the received parameters.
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


class Env:
    def __init__(self, tmp):
        self.project = tmp / "project"
        self.project.mkdir()
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.global_cfg = tmp / "global" / "config.yml"
        self.global_cfg.parent.mkdir()
        self.home = tmp / "home"
        self.home.mkdir()

    def log(self):
        p = self.root_dir / "logs" / "appctl.log"
        return p.read_text() if p.exists() else ""

    def run(self, *args, input=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.global_cfg)
        kw = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(
            [sys.executable, str(APP), *args],
            capture_output=True, text=True, timeout=30,
            cwd=str(self.project), env=env, **kw,
        )


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


def site_json(e):
    r = ok(e.run("site", "list", "--format=json"))
    return r, json.loads(r.stdout)


# ------------------------------------------------------------ formats

def test_site_list_json_is_pure_json_with_4_space_indent(e):
    r, data = site_json(e)
    assert isinstance(data, list)
    assert len(data) >= 1
    assert all(isinstance(i, dict) for i in data)
    assert r.stdout.rstrip("\n") == json.dumps(data, indent=4)


def test_site_list_count_format_is_single_integer(e):
    r = ok(e.run("site", "list", "--format=count"))
    assert r.stdout.strip().isdigit(), r.stdout
    _, data = site_json(e)
    assert int(r.stdout.strip()) == len(data)


def test_site_list_csv_serializes_complex_values_as_json(e):
    r = ok(e.run("site", "list", "--format=csv"))
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert rows, r.stdout
    for row in rows:
        assert "tags" in row, r.stdout
        assert isinstance(json.loads(row["tags"]), (list, dict))


def test_site_list_fields_restricts_and_orders_csv_columns(e):
    r = ok(e.run("site", "list", "--fields=status,name", "--format=csv"))
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["status", "name"], r.stdout
    assert all(len(row) == 2 for row in rows)


def test_site_list_fields_case_insensitive(e):
    a = ok(e.run("site", "list", "--fields=status,name", "--format=csv"))
    b = ok(e.run("site", "list", "--fields=Status,NAME", "--format=csv"))
    assert a.stdout == b.stdout
    assert "Filter:" not in b.stdout


def test_site_list_formats_preserve_same_values(e):
    _, data = site_json(e)
    r = ok(e.run("site", "list", "--format=csv"))
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert len(rows) == len(data)
    for item, row in zip(data, rows):
        assert row["name"] == str(item["name"])
        assert row["status"] == str(item["status"])
        assert json.loads(row["tags"]) == item["tags"]


def test_site_list_invalid_field_errors(e):
    r = e.run("site", "list", "--field=nonexistent")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error: Invalid field: nonexistent." in r.stderr


def test_site_list_invalid_field_in_fields_errors(e):
    r = e.run("site", "list", "--fields=name,nonexistent")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error: Invalid field: nonexistent." in r.stderr


# ------------------------------------------------------------ confirmation

def test_blank_confirmation_response_cancels_with_exit_1(e):
    r = e.run("site", "delete", "example.test", input="\n")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted" not in r.stdout


def test_quiet_cancelled_confirmation_exits_1(e):
    r = e.run("site", "delete", "example.test", "--quiet", input="n\n")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Deleted" not in r.stdout


# ------------------------------------------------------------ STDIN JSON

def test_json_stdin_supplies_missing_positional(e):
    r = ok(e.run("site", "create", "--type=blog", "--format=json",
                 input='"example.test"'))
    assert "example.test" in r.stdout


def test_json_stdin_invalid_json_for_site_create(e):
    r = e.run("site", "create", "--type=blog", "--format=json", input="{bad")
    assert r.returncode == 1
    assert "Error: Invalid JSON: {bad" in r.stderr


# ------------------------------------------------------------ sensitive data

def test_sensitive_password_not_logged_on_error(e):
    r = e.run("site", "create", "example.test", "--password=super-secret")
    assert r.returncode == 1
    assert "Error:" in r.stderr
    assert e.log(), "invocation should still be logged"
    assert "super-secret" not in e.log()


def test_sensitive_password_not_logged_with_type(e):
    e.run("site", "create", "example.test", "--type=blog",
          "--password=super-secret")
    assert "super-secret" not in e.log()
