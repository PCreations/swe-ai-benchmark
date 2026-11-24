"""Acceptance tests: pagination, sorting, and response controls on GET /datasets/<id>."""
import urllib.parse

import pytest

from test_datagate import assert_error, ingest

# sortable.csv rows (rowid = 1-based source-file row number; the header is
# source row 1, so the first data row has rowid 2 -- confirmed by QA round 1):
#   rowid 2: [1, "Carol", 20]
#   rowid 3: [2, "Alice", 10]
#   rowid 4: [3, "Bob",   20]
#   rowid 5: [4, "Dave",   5]
#   rowid 6: [5, "Eve",   10]
SORTABLE = [
    [1, "Carol", 20],
    [2, "Alice", 10],
    [3, "Bob", 20],
    [4, "Dave", 5],
    [5, "Eve", 10],
]
MANY = [[n, "row%d" % n] for n in range(1, 151)]


@pytest.fixture
def sortable(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/sortable.csv")
    return endpoint


@pytest.fixture
def many(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/many.csv")
    return endpoint


def ok(resp):
    assert resp.status == 200, resp.body
    body = resp.json()
    assert body["ok"] is True
    return body


def raw_query(get, endpoint, pairs):
    """Issue a query with an explicit list of (key, value) pairs (allows repeats)."""
    return get(endpoint + "?" + urllib.parse.urlencode(pairs))


# ---------- total ----------

def test_total_default_present(get, sortable):
    body = ok(get(sortable))
    assert body["total"] == 5
    assert type(body["total"]) is int


def test_total_is_pre_pagination_count(get, many):
    body = ok(get(many))
    assert body["total"] == 150
    assert len(body["rows"]) == 100


def test_total_unchanged_by_size_and_offset(get, many):
    body = ok(get(many, {"_size": "7", "_offset": "140"}))
    assert body["total"] == 150
    assert len(body["rows"]) == 7


# ---------- pagination ----------

def test_default_size_100_and_offset_0(get, many):
    body = ok(get(many))
    assert body["rows"] == MANY[:100]


def test_size_limits_rows(get, many):
    body = ok(get(many, {"_size": "3"}))
    assert body["rows"] == MANY[:3]


def test_size_above_default(get, many):
    body = ok(get(many, {"_size": "120"}))
    assert body["rows"] == MANY[:120]


def test_size_exceeding_available_returns_all(get, many):
    body = ok(get(many, {"_size": "1000"}))
    assert body["rows"] == MANY


def test_offset_skips_rows(get, many):
    body = ok(get(many, {"_offset": "10", "_size": "5"}))
    assert body["rows"] == MANY[10:15]


def test_offset_with_default_size(get, many):
    body = ok(get(many, {"_offset": "120"}))
    assert body["rows"] == MANY[120:]


def test_offset_zero_explicit(get, sortable):
    body = ok(get(sortable, {"_offset": "0"}))
    assert body["rows"] == SORTABLE


def test_offset_beyond_end_returns_empty(get, sortable):
    body = ok(get(sortable, {"_offset": "50"}))
    assert body["rows"] == []
    assert body["total"] == 5


def test_size_one(get, sortable):
    body = ok(get(sortable, {"_size": "1", "_offset": "4"}))
    assert body["rows"] == [SORTABLE[4]]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", "", " ", "1e2"])
def test_invalid_size(get, sortable, value):
    assert_error(get(sortable, {"_size": value}), 400)


@pytest.mark.parametrize("value", ["-1", "abc", "2.0", "", "x1"])
def test_invalid_offset(get, sortable, value):
    assert_error(get(sortable, {"_offset": value}), 400)


# ---------- sorting ----------

def test_sort_ascending_numeric_stable(get, sortable):
    body = ok(get(sortable, {"_sort": "score"}))
    assert [r[0] for r in body["rows"]] == [4, 2, 5, 1, 3]


def test_sort_descending_numeric_stable(get, sortable):
    body = ok(get(sortable, {"_sort_desc": "score"}))
    assert [r[0] for r in body["rows"]] == [1, 3, 2, 5, 4]


def test_sort_ascending_text(get, sortable):
    body = ok(get(sortable, {"_sort": "name"}))
    assert [r[1] for r in body["rows"]] == ["Alice", "Bob", "Carol", "Dave", "Eve"]


def test_sort_descending_text(get, sortable):
    body = ok(get(sortable, {"_sort_desc": "name"}))
    assert [r[1] for r in body["rows"]] == ["Eve", "Dave", "Carol", "Bob", "Alice"]


def test_sort_rows_keep_full_content(get, sortable):
    body = ok(get(sortable, {"_sort": "name"}))
    assert body["rows"] == [SORTABLE[1], SORTABLE[2], SORTABLE[0], SORTABLE[3], SORTABLE[4]]
    assert body["columns"] == ["id", "name", "score"]


def test_sort_desc_wins_over_sort(get, sortable):
    body = ok(get(sortable, {"_sort": "name", "_sort_desc": "id"}))
    assert [r[0] for r in body["rows"]] == [5, 4, 3, 2, 1]


def test_sort_applied_before_pagination(get, many):
    body = ok(get(many, {"_sort_desc": "n", "_size": "3", "_offset": "1"}))
    assert body["rows"] == [[149, "row149"], [148, "row148"], [147, "row147"]]
    assert body["total"] == 150


def test_sort_numeric_not_lexicographic(get, many):
    body = ok(get(many, {"_sort": "n", "_size": "12"}))
    assert [r[0] for r in body["rows"]] == list(range(1, 13))


def test_sort_unknown_column(get, sortable):
    assert_error(get(sortable, {"_sort": "nope"}), 400)


def test_sort_desc_unknown_column(get, sortable):
    assert_error(get(sortable, {"_sort_desc": "nope"}), 400)


def test_sort_empty_value(get, sortable):
    assert_error(get(sortable, {"_sort": ""}), 400)


def test_sort_desc_empty_value(get, sortable):
    assert_error(get(sortable, {"_sort_desc": ""}), 400)


# ---------- shape ----------

def test_default_shape_is_lists(get, sortable):
    body = ok(get(sortable))
    assert body["rows"] == SORTABLE
    assert body["columns"] == ["id", "name", "score"]


def test_shape_lists_explicit(get, sortable):
    body = ok(get(sortable, {"_shape": "lists"}))
    assert body["rows"] == SORTABLE


def test_shape_objects(get, sortable):
    body = ok(get(sortable, {"_shape": "objects"}))
    assert body["columns"] == ["id", "name", "score"]
    assert "rowid" not in body["columns"]
    assert body["rows"] == [
        {"rowid": i + 2, "id": r[0], "name": r[1], "score": r[2]}
        for i, r in enumerate(SORTABLE)
    ]


def test_shape_objects_rowid_follows_source_after_sort(get, sortable):
    body = ok(get(sortable, {"_shape": "objects", "_sort": "name"}))
    assert [(r["rowid"], r["name"]) for r in body["rows"]] == [
        (3, "Alice"), (4, "Bob"), (2, "Carol"), (5, "Dave"), (6, "Eve"),
    ]


def test_shape_objects_rowid_with_offset(get, many):
    body = ok(get(many, {"_shape": "objects", "_offset": "100", "_size": "2"}))
    assert body["rows"] == [
        {"rowid": 102, "n": 101, "label": "row101"},
        {"rowid": 103, "n": 102, "label": "row102"},
    ]


@pytest.mark.parametrize("value", ["", "dicts", "Objects", "list"])
def test_invalid_shape(get, sortable, value):
    assert_error(get(sortable, {"_shape": value}), 400)


# ---------- visibility toggles ----------

def test_rowid_hide_objects(get, sortable):
    body = ok(get(sortable, {"_shape": "objects", "_rowid": "hide"}))
    assert body["rows"] == [
        {"id": r[0], "name": r[1], "score": r[2]} for r in SORTABLE
    ]


def test_rowid_hide_lists_accepted(get, sortable):
    body = ok(get(sortable, {"_rowid": "hide"}))
    assert body["rows"] == SORTABLE


def test_total_hide(get, sortable):
    body = ok(get(sortable, {"_total": "hide"}))
    assert "total" not in body
    assert body["rows"] == SORTABLE


def test_total_hide_objects(get, sortable):
    body = ok(get(sortable, {"_total": "hide", "_shape": "objects"}))
    assert "total" not in body
    assert body["rows"][0]["rowid"] == 2


@pytest.mark.parametrize("value", ["", "show", "HIDE", "1", "true"])
def test_invalid_rowid_value(get, sortable, value):
    assert_error(get(sortable, {"_rowid": value}), 400)


@pytest.mark.parametrize("value", ["", "show", "HIDE", "0", "false"])
def test_invalid_total_value(get, sortable, value):
    assert_error(get(sortable, {"_total": value}), 400)


# ---------- repeated control parameters ----------

@pytest.mark.parametrize(
    "pairs",
    [
        [("_size", "2"), ("_size", "2")],
        [("_size", "2"), ("_size", "3")],
        [("_offset", "1"), ("_offset", "1")],
        [("_shape", "lists"), ("_shape", "objects")],
        [("_shape", "objects"), ("_shape", "objects")],
        [("_sort", "id"), ("_sort", "name")],
        [("_sort_desc", "id"), ("_sort_desc", "id")],
        [("_rowid", "hide"), ("_rowid", "hide")],
        [("_total", "hide"), ("_total", "hide")],
    ],
)
def test_repeated_control_parameter(get, sortable, pairs):
    assert_error(raw_query(get, sortable, pairs), 400)


# ---------- combinations ----------

def test_all_controls_combined(get, sortable):
    body = ok(get(sortable, {
        "_sort_desc": "score",
        "_offset": "1",
        "_size": "3",
        "_shape": "objects",
    }))
    assert body["total"] == 5
    assert body["columns"] == ["id", "name", "score"]
    assert body["rows"] == [
        {"rowid": 4, "id": 3, "name": "Bob", "score": 20},
        {"rowid": 3, "id": 2, "name": "Alice", "score": 10},
        {"rowid": 6, "id": 5, "name": "Eve", "score": 10},
    ]


def test_query_ms_still_present_with_controls(get, sortable):
    body = ok(get(sortable, {"_size": "2", "_sort": "id"}))
    assert type(body["query_ms"]) in (int, float)
    assert body["query_ms"] >= 0
