"""QA round 1: rowid is the 1-based source-file row number (header is row 1)."""

from test_datagate import load


def _objects(dg, endpoint, params=None):
    q = {"_shape": "objects"}
    q.update(params or {})
    status, _, body = dg.get(endpoint, q)
    assert status == 200, body
    assert body["ok"] is True
    return body


def test_shape_objects_includes_rowid_from_source_row(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/people.csv")
    body = _objects(dg, endpoint, {"_size": "1"})
    row = body["rows"][0]
    assert row["name"] == "Carol"
    assert row["rowid"] == 2
    assert "rowid" not in body["columns"]


def test_rowid_ignores_sort(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/people.csv")
    body = _objects(dg, endpoint, {"_sort": "name"})
    # Alice is the 2nd data row, i.e. source-file row 3
    assert body["rows"][0]["name"] == "Alice"
    assert body["rows"][0]["rowid"] == 3
    by_name = {r["name"]: r["rowid"] for r in body["rows"]}
    assert by_name == {"Carol": 2, "Alice": 3, "Bob": 4, "Dave": 5, "Eve": 6, "Frank": 7}


def test_rowid_sequential_all_rows(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/comma.csv")
    body = _objects(dg, endpoint)
    assert [r["rowid"] for r in body["rows"]] == [2, 3, 4]
