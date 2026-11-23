"""QA round 1 (output formatting checkpoint): the `site` commands.

QA's scenarios exercise output formatting, field selection, confirmation and
STDIN fallback through the `site` commands rather than `item`:

  appctl site list [--format=<format>] [--fields=<fields>] [--field=<field>]
  appctl site delete <site-name>... [--yes]
  appctl site create <site-name> --type=<type> [--format=<format>]

Site records are read from the site store `<APPCTL_ROOT_DIR>/sites.json`
(a JSON array of objects, `id` being the site ID). When the store is absent,
there are no sites. The tests seed the store directly so the data is known.
"""
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import mark_setup_done  # noqa: E402

SITES = [
    {"id": 1, "url": "example.test", "title": "Example", "tags": ["a", "b"], "meta": {"k": "v"}},
    {"id": 2, "url": "other.test", "title": 'Other, "quoted"', "tags": [], "meta": {}},
]


class SiteEnv:
    def __init__(self, tmp):
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.work = tmp / "work"
        self.work.mkdir()

    def seed(self, sites):
        (self.root_dir / "sites.json").write_text(json.dumps(sites))

    def run(self, *args, input=None, timeout=30):
        env = dict(os.environ)
        for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
                  "APPCTL_PACKAGES_DIR"):
            env.pop(k, None)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        mark_setup_done(self.root_dir)
        kwargs = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(self.work), capture_output=True, text=True,
            timeout=timeout, env=env, **kwargs,
        )


@pytest.fixture
def s(tmp_path):
    return SiteEnv(tmp_path)


# ---------------------------------------------------------------------------
# Formats on `site list`
# ---------------------------------------------------------------------------

def test_site_list_count_format_is_integer_without_sites(s):
    r = s.run("site", "list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().isdigit(), r.stdout
    assert r.stdout.strip() == "0"


def test_site_list_count_format_is_integer_with_sites(s):
    s.seed(SITES)
    r = s.run("site", "list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "2"


def test_site_list_json_format_without_sites(s):
    r = s.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []


def test_site_list_json_format_4_space_indent(s):
    s.seed(SITES)
    r = s.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data == SITES
    assert r.stdout.strip() == json.dumps(SITES, indent=4)
    assert [list(d.keys()) for d in data] == [["id", "url", "title", "tags", "meta"]] * 2


def test_site_list_formats_preserve_same_values(s):
    s.seed(SITES)
    as_json = json.loads(s.run("site", "list", "--format=json").stdout)
    as_yaml = yaml.safe_load(s.run("site", "list", "--format=yaml").stdout)
    rows = list(csv.reader(io.StringIO(s.run("site", "list", "--format=csv").stdout)))
    count = s.run("site", "list", "--format=count").stdout.strip()
    ids = s.run("site", "list", "--format=ids").stdout.strip()
    assert as_json == SITES
    assert as_yaml == SITES
    assert rows[0] == ["id", "url", "title", "tags", "meta"]
    assert [r[1] for r in rows[1:]] == [x["url"] for x in SITES]
    assert count == str(len(SITES))
    assert ids == "1 2"


def test_site_list_csv_serializes_complex_values_as_json(s):
    s.seed(SITES)
    r = s.run("site", "list", "--format=csv", "--fields=url,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["url", "tags", "meta"]
    assert json.loads(rows[1][1]) == ["a", "b"]
    assert json.loads(rows[1][2]) == {"k": "v"}
    assert json.loads(rows[2][1]) == []
    assert json.loads(rows[2][2]) == {}


# ---------------------------------------------------------------------------
# Field selection on `site list`
# ---------------------------------------------------------------------------

def test_site_list_field_single_value_raw(s):
    s.seed(SITES[:1])
    r = s.run("site", "list", "--field=url")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "example.test\n"


def test_site_list_fields_restricts_and_orders_columns(s):
    s.seed(SITES)
    r = s.run("site", "list", "--format=csv", "--fields=title,id")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows == [["title", "id"], ["Example", "1"], ['Other, "quoted"', "2"]]


def test_site_list_fields_order_in_table(s):
    s.seed(SITES)
    r = s.run("site", "list", "--fields=title,url")
    assert r.returncode == 0, r.stderr
    header = [l for l in r.stdout.splitlines() if "title" in l][0]
    assert header.index("title") < header.index("url")
    assert "tags" not in r.stdout


def test_site_list_fields_case_insensitive(s):
    s.seed(SITES)
    r = s.run("site", "list", "--format=csv", "--fields=URL,Id")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["url", "id"]
    assert rows[1] == ["example.test", "1"]


def test_site_list_invalid_field(s):
    s.seed(SITES)
    r = s.run("site", "list", "--field=nope")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid field: nope."
    assert r.stdout == ""


def test_site_list_invalid_fields_plural(s):
    s.seed(SITES)
    r = s.run("site", "list", "--fields=url,bogus")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid field: bogus."
    assert r.stdout == ""


# ---------------------------------------------------------------------------
# Confirmation on `site delete`
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("answer", ["\n", "n\n", "no\n", "yes\n", ""])
def test_site_delete_non_y_cancels(s, answer):
    r = s.run("site", "delete", "example.test", input=answer)
    assert r.returncode == 1
    assert "[y/n]" in r.stdout + r.stderr
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted site" not in r.stdout


def test_site_delete_y_confirms(s):
    r = s.run("site", "delete", "example.test", input=" Y \n")
    assert r.returncode == 0, r.stderr
    assert "Success: Deleted site 'example.test'." in r.stdout


def test_site_delete_yes_bypasses_prompt(s):
    r = s.run("site", "delete", "example.test", "--yes")
    assert r.returncode == 0, r.stderr
    assert "[y/n]" not in r.stdout + r.stderr
    assert "Success: Deleted site 'example.test'." in r.stdout


def test_quiet_suppresses_cancellation_warning(s):
    r = s.run("--quiet", "site", "delete", "example.test", input="\n")
    assert r.returncode == 1
    assert "Warning" not in r.stderr
    assert "Deleted site" not in r.stdout


# ---------------------------------------------------------------------------
# STDIN JSON fallback for a missing positional on `site` commands
# ---------------------------------------------------------------------------

def test_site_create_json_stdin_supplies_positional(s):
    r = s.run("site", "create", "--type=blog", "--format=json", input='"example.test"')
    assert r.returncode == 0, r.stderr
    assert "Created site 'example.test'" in r.stdout


def test_site_delete_json_stdin_supplies_positional(s):
    r = s.run("site", "delete", "--yes", "--format=json", input='"example.test"\n')
    assert r.returncode == 0, r.stderr
    assert "Deleted site 'example.test'" in r.stdout


def test_site_create_json_stdin_invalid(s):
    r = s.run("site", "create", "--type=blog", "--format=json", input="not-json")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid JSON: not-json"
