"""Acceptance tests: pagination, sorting, and response controls."""

import pytest

from conftest import http_get


def assert_error(resp, status=400):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


@pytest.fixture
def endpoint(server, convert, file_server):
    def _ep(name):
        r = convert(f"{file_server}/{name}")
        assert r.status == 200, r.body
        return server + r.json()["endpoint"]
    return _ep


@pytest.fixture
def q(endpoint):
    """Query a dataset with a raw query string."""
    def _q(name, qs=""):
        url = endpoint(name)
        if qs:
            url += "?" + qs
        return http_get(url)
    return _q


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def ids(body):
    return [r[0] for r in body["rows"]]


# ---------- total ----------

def test_total_present_default(q):
    b = ok(q("sortme.csv"))
    assert b["total"] == 5
    assert isinstance(b["total"], int) and not isinstance(b["total"], bool)


def test_total_is_pre_pagination_count(q):
    b = ok(q("big.csv"))
    assert b["total"] == 150
    assert len(b["rows"]) == 100


def test_total_unchanged_with_size_offset(q):
    b = ok(q("big.csv", "_size=10&_offset=145"))
    assert b["total"] == 150
    assert len(b["rows"]) == 5


# ---------- pagination ----------

def test_size_limits_rows(q):
    b = ok(q("big.csv", "_size=7"))
    assert [r[0] for r in b["rows"]] == [1, 2, 3, 4, 5, 6, 7]


def test_size_larger_than_rows_returns_all(q):
    b = ok(q("big.csv", "_size=1000"))
    assert len(b["rows"]) == 150
    assert b["rows"][-1] == [150, 22500, "row150"]


def test_offset_skips_rows(q):
    b = ok(q("big.csv", "_offset=10&_size=3"))
    assert [r[0] for r in b["rows"]] == [11, 12, 13]


def test_offset_default_size_100(q):
    b = ok(q("big.csv", "_offset=20"))
    assert len(b["rows"]) == 100
    assert b["rows"][0][0] == 21
    assert b["rows"][-1][0] == 120


def test_offset_zero_explicit(q):
    b = ok(q("sortme.csv", "_offset=0"))
    assert ids(b) == [1, 2, 3, 4, 5]


def test_offset_beyond_rows_empty(q):
    b = ok(q("sortme.csv", "_offset=50"))
    assert b["rows"] == []
    assert b["total"] == 5


def test_columns_unchanged_by_pagination(q):
    b = ok(q("sortme.csv", "_size=1"))
    assert b["columns"] == ["id", "name", "grp", "score"]
    assert b["rows"] == [[1, "delta", "b", 3.5]]


@pytest.mark.parametrize("val", ["0", "-1", "abc", "1.5", "", "1e2"])
def test_invalid_size(q, val):
    assert_error(q("sortme.csv", f"_size={val}"))


@pytest.mark.parametrize("val", ["-1", "abc", "2.0", ""])
def test_invalid_offset(q, val):
    assert_error(q("sortme.csv", f"_offset={val}"))


# ---------- sorting ----------

def test_sort_ascending_string(q):
    b = ok(q("sortme.csv", "_sort=name"))
    assert ids(b) == [2, 4, 3, 1, 5]


def test_sort_ascending_numeric(q):
    b = ok(q("sortme.csv", "_sort=score"))
    assert ids(b) == [5, 2, 3, 1, 4]


def test_sort_desc_numeric(q):
    b = ok(q("sortme.csv", "_sort_desc=score"))
    assert ids(b) == [4, 1, 3, 2, 5]


def test_sort_numeric_not_lexicographic(q):
    b = ok(q("big.csv", "_sort_desc=n&_size=3"))
    assert [r[0] for r in b["rows"]] == [150, 149, 148]


def test_sort_stable_ascending(q):
    b = ok(q("sortme.csv", "_sort=grp"))
    assert ids(b) == [2, 4, 1, 3, 5]


def test_sort_stable_descending(q):
    b = ok(q("sortme.csv", "_sort_desc=grp"))
    assert ids(b) == [1, 3, 5, 2, 4]


def test_sort_desc_wins_over_sort(q):
    b = ok(q("sortme.csv", "_sort=name&_sort_desc=score"))
    assert ids(b) == [4, 1, 3, 2, 5]
    b = ok(q("sortme.csv", "_sort_desc=score&_sort=name"))
    assert ids(b) == [4, 1, 3, 2, 5]


def test_sort_before_pagination(q):
    b = ok(q("sortme.csv", "_sort=name&_size=2&_offset=1"))
    assert ids(b) == [4, 3]
    assert b["total"] == 5


def test_sort_does_not_change_columns(q):
    b = ok(q("sortme.csv", "_sort=name"))
    assert b["columns"] == ["id", "name", "grp", "score"]
    assert b["rows"][0] == [2, "alpha", "a", 1.0]


@pytest.mark.parametrize("qs", [
    "_sort=nope", "_sort_desc=nope", "_sort=", "_sort_desc=",
    "_sort=rowid_x", "_sort=Name",
])
def test_sort_invalid(q, qs):
    assert_error(q("sortme.csv", qs))


# ---------- shape ----------

def test_shape_lists_default(q):
    b = ok(q("sortme.csv"))
    assert all(isinstance(r, list) for r in b["rows"])
    assert b["rows"][0] == [1, "delta", "b", 3.5]


def test_shape_lists_explicit(q):
    b = ok(q("sortme.csv", "_shape=lists"))
    assert b["rows"][0] == [1, "delta", "b", 3.5]
    assert b["columns"] == ["id", "name", "grp", "score"]


def test_shape_objects(q):
    b = ok(q("sortme.csv", "_shape=objects"))
    assert b["columns"] == ["id", "name", "grp", "score"]
    assert "rowid" not in b["columns"]
    assert b["rows"][0] == {"rowid": 1, "id": 1, "name": "delta", "grp": "b", "score": 3.5}
    assert [r["rowid"] for r in b["rows"]] == [1, 2, 3, 4, 5]
    assert b["total"] == 5


def test_shape_objects_rowid_follows_sort(q):
    b = ok(q("sortme.csv", "_shape=objects&_sort=name"))
    assert [r["rowid"] for r in b["rows"]] == [2, 4, 3, 1, 5]
    assert [r["name"] for r in b["rows"]] == ["alpha", "bravo", "charlie", "delta", "echo"]


def test_shape_objects_rowid_with_offset(q):
    b = ok(q("big.csv", "_shape=objects&_offset=40&_size=2"))
    assert [r["rowid"] for r in b["rows"]] == [41, 42]
    assert b["rows"][0]["n"] == 41


@pytest.mark.parametrize("val", ["", "array", "Objects", "dict"])
def test_shape_invalid(q, val):
    assert_error(q("sortme.csv", f"_shape={val}"))


# ---------- visibility toggles ----------

def test_rowid_hide_objects(q):
    b = ok(q("sortme.csv", "_shape=objects&_rowid=hide"))
    assert b["rows"][0] == {"id": 1, "name": "delta", "grp": "b", "score": 3.5}
    assert all("rowid" not in r for r in b["rows"])


def test_rowid_hide_lists_ok(q):
    b = ok(q("sortme.csv", "_rowid=hide"))
    assert b["rows"][0] == [1, "delta", "b", 3.5]


def test_total_hide(q):
    b = ok(q("sortme.csv", "_total=hide"))
    assert "total" not in b
    assert len(b["rows"]) == 5


def test_total_hide_with_objects(q):
    b = ok(q("sortme.csv", "_total=hide&_shape=objects"))
    assert "total" not in b
    assert b["rows"][0]["rowid"] == 1


@pytest.mark.parametrize("qs", [
    "_rowid=show", "_rowid=", "_rowid=HIDE",
    "_total=show", "_total=", "_total=1",
])
def test_toggle_invalid(q, qs):
    assert_error(q("sortme.csv", qs))


# ---------- repeated control parameters ----------

@pytest.mark.parametrize("qs", [
    "_size=2&_size=2",
    "_offset=0&_offset=1",
    "_shape=lists&_shape=lists",
    "_sort=name&_sort=name",
    "_sort_desc=id&_sort_desc=name",
    "_rowid=hide&_rowid=hide",
    "_total=hide&_total=hide",
])
def test_repeated_control_param(q, qs):
    assert_error(q("sortme.csv", qs))


def test_error_response_is_json(q):
    r = q("sortme.csv", "_size=0")
    assert r.status == 400
    assert r.headers.get("Content-Type", "").startswith("application/json")
