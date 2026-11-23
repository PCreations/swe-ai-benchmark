"""QA round 3: `site list` field selection must accept the site's `name` and
`meta` fields.

QA ran `site list --fields=...name...` (plain and mixed-case) and
`site list --format=csv --fields=...meta...` and got
`Error: Invalid field: name.` / `Error: Invalid field: meta.` with exit 1.
Sites are identified by name (`site create <site-name>`), and `meta` is the
site's complex (object) field that must be JSON-serialized in table/csv.
Both belong to the site command's field set, so they must be accepted
regardless of what the site store currently holds.
"""
import csv
import io
import json

import pytest

from test_qa_round1_output import SiteEnv  # noqa: F401


@pytest.fixture
def s(tmp_path):
    return SiteEnv(tmp_path)


def _csv(out):
    return list(csv.reader(io.StringIO(out)))


# --- without a site store ---------------------------------------------------

def test_fields_restricts_and_orders_name_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=name,url")
    assert r.returncode == 0, r.stderr
    assert "Invalid field" not in r.stderr
    assert _csv(r.stdout)[0] == ["name", "url"]


def test_fields_case_insensitive_name_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=URL,Name")
    assert r.returncode == 0, r.stderr
    assert _csv(r.stdout)[0] == ["url", "name"]


def test_fields_lowercase_name_table_without_store(s):
    r = s.run("site", "list", "--fields=name,url")
    assert r.returncode == 0, r.stderr
    assert "Invalid field" not in r.stderr


def test_csv_meta_field_accepted_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=name,meta")
    assert r.returncode == 0, r.stderr
    assert _csv(r.stdout)[0] == ["name", "meta"]


def test_field_name_raw_output_without_store(s):
    r = s.run("site", "list", "--field=name")
    assert r.returncode == 0, r.stderr
    assert "Invalid field" not in r.stderr


# --- with a store whose records lack name/meta --------------------------------

PLAIN = [
    {"id": 1, "url": "example.test", "title": "Example"},
    {"id": 2, "url": "other.test", "title": "Other"},
]


def test_fields_name_meta_accepted_when_records_lack_them(s):
    s.seed(PLAIN)
    r = s.run("site", "list", "--format=csv", "--fields=Name,ID,meta")
    assert r.returncode == 0, r.stderr
    rows = _csv(r.stdout)
    assert rows[0] == ["name", "id", "meta"]
    assert [row[1] for row in rows[1:]] == ["1", "2"]


# --- with a store whose records carry name/meta (regression guard) ------------

RICH = [
    {"id": 1, "name": "alpha", "url": "alpha.test",
     "meta": {"lang": "en", "tags": ["a", "b"]}},
    {"id": 2, "name": "beta", "url": "beta.test", "meta": {"lang": "fr"}},
]


def test_csv_serializes_meta_as_json_string(s):
    s.seed(RICH)
    r = s.run("site", "list", "--format=csv", "--fields=name,meta")
    assert r.returncode == 0, r.stderr
    rows = _csv(r.stdout)
    assert rows[0] == ["name", "meta"]
    assert rows[1][0] == "alpha"
    assert json.loads(rows[1][1]) == {"lang": "en", "tags": ["a", "b"]}
    assert json.loads(rows[2][1]) == {"lang": "fr"}


def test_csv_meta_alone_accepted_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=url,meta")
    assert r.returncode == 0, r.stderr
    assert _csv(r.stdout)[0] == ["url", "meta"]
