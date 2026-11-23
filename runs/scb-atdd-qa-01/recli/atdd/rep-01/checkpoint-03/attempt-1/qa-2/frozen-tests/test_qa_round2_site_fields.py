"""QA round 2: field selection on `site list` must accept the standard site
fields (notably `status` and `tags`) whether or not the site store holds
records exposing them.

QA ran `site list --field=status`, `site list --fields=...status...` and
`site list --format=csv --fields=...tags...` and got
`Error: Invalid field: status.` / `Error: Invalid field: tags.` with exit 1.
Site fields are part of the site command's field set (the command handler's
field order), not discovered only from whatever data happens to be stored.
"""
import csv
import io


from test_qa_round1_output import SiteEnv  # noqa: F401
import pytest


@pytest.fixture
def s(tmp_path):
    return SiteEnv(tmp_path)


def _csv(out):
    return list(csv.reader(io.StringIO(out)))


# --- without a site store ---------------------------------------------------

def test_field_status_raw_output_without_store(s):
    r = s.run("site", "list", "--field=status")
    assert r.returncode == 0, r.stderr
    assert "Invalid field" not in r.stderr


def test_fields_restricts_and_orders_status_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=status,id")
    assert r.returncode == 0, r.stderr
    assert _csv(r.stdout)[0] == ["status", "id"]


def test_fields_case_insensitive_status_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=STATUS,Url")
    assert r.returncode == 0, r.stderr
    assert _csv(r.stdout)[0] == ["status", "url"]


def test_csv_tags_field_accepted_without_store(s):
    r = s.run("site", "list", "--format=csv", "--fields=url,tags")
    assert r.returncode == 0, r.stderr
    assert _csv(r.stdout)[0] == ["url", "tags"]


# --- with a store whose records lack status/tags ------------------------------

PLAIN = [
    {"id": 1, "url": "example.test", "title": "Example"},
    {"id": 2, "url": "other.test", "title": "Other"},
]


def test_field_status_accepted_when_records_lack_it(s):
    s.seed(PLAIN[:1])
    r = s.run("site", "list", "--field=status")
    assert r.returncode == 0, r.stderr
    assert "Invalid field" not in r.stderr


def test_fields_status_ordered_when_records_lack_it(s):
    s.seed(PLAIN)
    r = s.run("site", "list", "--format=csv", "--fields=Status,ID,url")
    assert r.returncode == 0, r.stderr
    rows = _csv(r.stdout)
    assert rows[0] == ["status", "id", "url"]
    assert [row[1:] for row in rows[1:]] == [["1", "example.test"], ["2", "other.test"]]
