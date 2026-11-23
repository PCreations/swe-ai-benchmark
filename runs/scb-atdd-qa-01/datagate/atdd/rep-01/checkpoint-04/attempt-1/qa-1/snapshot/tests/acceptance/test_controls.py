"""Acceptance tests for checkpoint 2: pagination, sorting and response controls."""

import pytest

from conftest import http_get
from test_datagate import assert_error, ingest

# people.csv (data rows with rowid = 1-based source-file row number;
# row 1 of the file is the header):
#   2 Dave,30,Paris
#   3 Bob,9,Lyon
#   4 Eve,20,Nice
#   5 Alice,20,Lyon
#   6 Carl,9,Paris
PEOPLE = [
    ["Dave", 30, "Paris"],
    ["Bob", 9, "Lyon"],
    ["Eve", 20, "Nice"],
    ["Alice", 20, "Lyon"],
    ["Carl", 9, "Paris"],
]


@pytest.fixture
def people(datagate, source_base):
    return ingest(datagate, f"{source_base}/people.csv")


@pytest.fixture
def rows150(datagate, source_base):
    return ingest(datagate, f"{source_base}/rows150.csv")


def get(datagate, endpoint, query=""):
    return http_get(datagate.base + endpoint + (f"?{query}" if query else ""))


def ok(datagate, endpoint, query=""):
    resp = get(datagate, endpoint, query)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    return body


def ids(body):
    return [r[0] for r in body["rows"]]


# --------------------------------------------------------------------------
# total
# --------------------------------------------------------------------------

def test_total_present_by_default(datagate, people):
    body = ok(datagate, people)
    assert body["total"] == 5
    assert type(body["total"]) is int
    assert body["rows"] == PEOPLE


def test_total_is_count_before_pagination(datagate, rows150):
    body = ok(datagate, rows150)
    assert body["total"] == 150
    assert len(body["rows"]) == 100


def test_total_unchanged_by_size_and_offset(datagate, rows150):
    body = ok(datagate, rows150, "_size=5&_offset=20")
    assert body["total"] == 150
    assert len(body["rows"]) == 5


# --------------------------------------------------------------------------
# Pagination
# --------------------------------------------------------------------------

def test_size_limits_rows(datagate, rows150):
    body = ok(datagate, rows150, "_size=3")
    assert body["rows"] == [[1, "row1"], [2, "row2"], [3, "row3"]]


def test_size_larger_than_default(datagate, rows150):
    body = ok(datagate, rows150, "_size=120")
    assert ids(body) == list(range(1, 121))


def test_size_exceeding_rows_returns_all(datagate, rows150):
    body = ok(datagate, rows150, "_size=1000")
    assert ids(body) == list(range(1, 151))


def test_offset_skips_rows(datagate, rows150):
    body = ok(datagate, rows150, "_offset=10&_size=2")
    assert body["rows"] == [[11, "row11"], [12, "row12"]]


def test_offset_with_default_size(datagate, rows150):
    body = ok(datagate, rows150, "_offset=60")
    assert ids(body) == list(range(61, 151))


def test_offset_zero(datagate, people):
    body = ok(datagate, people, "_offset=0")
    assert body["rows"] == PEOPLE


def test_offset_beyond_rows_returns_empty(datagate, people):
    body = ok(datagate, people, "_offset=10")
    assert body["rows"] == []
    assert body["total"] == 5


def test_offset_exactly_row_count_returns_empty(datagate, people):
    body = ok(datagate, people, "_offset=5")
    assert body["rows"] == []


def test_pages_cover_all_rows(datagate, rows150):
    seen = []
    for off in range(0, 150, 40):
        seen += ids(ok(datagate, rows150, f"_size=40&_offset={off}"))
    assert seen == list(range(1, 151))


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", "", "1e2", "%20"])
def test_invalid_size(datagate, people, value):
    assert_error(get(datagate, people, f"_size={value}"), 400)


@pytest.mark.parametrize("value", ["-1", "abc", "1.5", "", "%20"])
def test_invalid_offset(datagate, people, value):
    assert_error(get(datagate, people, f"_offset={value}"), 400)


# --------------------------------------------------------------------------
# Sorting
# --------------------------------------------------------------------------

def test_sort_ascending_numeric_and_stable(datagate, people):
    body = ok(datagate, people, "_sort=score")
    assert body["rows"] == [
        ["Bob", 9, "Lyon"],
        ["Carl", 9, "Paris"],
        ["Eve", 20, "Nice"],
        ["Alice", 20, "Lyon"],
        ["Dave", 30, "Paris"],
    ]


def test_sort_descending_numeric_and_stable(datagate, people):
    body = ok(datagate, people, "_sort_desc=score")
    assert body["rows"] == [
        ["Dave", 30, "Paris"],
        ["Eve", 20, "Nice"],
        ["Alice", 20, "Lyon"],
        ["Bob", 9, "Lyon"],
        ["Carl", 9, "Paris"],
    ]


def test_sort_ascending_text(datagate, people):
    body = ok(datagate, people, "_sort=name")
    assert ids(body) == ["Alice", "Bob", "Carl", "Dave", "Eve"]


def test_sort_descending_text(datagate, people):
    body = ok(datagate, people, "_sort_desc=name")
    assert ids(body) == ["Eve", "Dave", "Carl", "Bob", "Alice"]


def test_sort_text_stable(datagate, people):
    body = ok(datagate, people, "_sort=city")
    assert ids(body) == ["Bob", "Alice", "Eve", "Dave", "Carl"]


def test_sort_desc_wins_over_sort(datagate, people):
    body = ok(datagate, people, "_sort=name&_sort_desc=score")
    assert ids(body) == ["Dave", "Eve", "Alice", "Bob", "Carl"]
    body = ok(datagate, people, "_sort_desc=score&_sort=name")
    assert ids(body) == ["Dave", "Eve", "Alice", "Bob", "Carl"]


def test_sort_applied_before_pagination(datagate, people):
    body = ok(datagate, people, "_sort=name&_size=2&_offset=1")
    assert ids(body) == ["Bob", "Carl"]
    assert body["total"] == 5


def test_sort_desc_numeric_large_dataset(datagate, rows150):
    body = ok(datagate, rows150, "_sort_desc=id&_size=3")
    assert body["rows"] == [[150, "row150"], [149, "row149"], [148, "row148"]]
    assert body["total"] == 150


def test_sort_does_not_change_columns(datagate, people):
    body = ok(datagate, people, "_sort=score")
    assert body["columns"] == ["name", "score", "city"]


def test_sort_does_not_alter_stored_order(datagate, people):
    ok(datagate, people, "_sort_desc=name")
    assert ok(datagate, people)["rows"] == PEOPLE


@pytest.mark.parametrize("query", [
    "_sort=",
    "_sort_desc=",
    "_sort=nope",
    "_sort_desc=nope",
    "_sort=Name",
    "_sort=name&_sort_desc=",
])
def test_invalid_sort(datagate, people, query):
    assert_error(get(datagate, people, query), 400)


# --------------------------------------------------------------------------
# Shape
# --------------------------------------------------------------------------

def test_shape_lists_default(datagate, people):
    body = ok(datagate, people, "_shape=lists")
    assert body["rows"] == PEOPLE
    assert body["columns"] == ["name", "score", "city"]


def test_shape_objects(datagate, people):
    body = ok(datagate, people, "_shape=objects")
    assert body["columns"] == ["name", "score", "city"]
    assert body["rows"] == [
        {"rowid": i + 2, "name": r[0], "score": r[1], "city": r[2]}
        for i, r in enumerate(PEOPLE)
    ]
    assert body["total"] == 5


def test_shape_objects_rowid_follows_source_after_sort(datagate, people):
    body = ok(datagate, people, "_shape=objects&_sort=name")
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("Alice", 5), ("Bob", 3), ("Carl", 6), ("Dave", 2), ("Eve", 4),
    ]


def test_shape_objects_rowid_with_pagination(datagate, rows150):
    body = ok(datagate, rows150, "_shape=objects&_offset=120&_size=2")
    assert body["rows"] == [
        {"rowid": 122, "id": 121, "label": "row121"},
        {"rowid": 123, "id": 122, "label": "row122"},
    ]


def test_shape_objects_rowid_hidden(datagate, people):
    body = ok(datagate, people, "_shape=objects&_rowid=hide")
    assert body["rows"] == [
        {"name": r[0], "score": r[1], "city": r[2]} for r in PEOPLE
    ]
    assert body["columns"] == ["name", "score", "city"]


def test_rowid_hide_with_lists_shape(datagate, people):
    body = ok(datagate, people, "_rowid=hide")
    assert body["rows"] == PEOPLE


@pytest.mark.parametrize("value", ["", "list", "object", "OBJECTS", "arrays"])
def test_invalid_shape(datagate, people, value):
    assert_error(get(datagate, people, f"_shape={value}"), 400)


# --------------------------------------------------------------------------
# Visibility toggles
# --------------------------------------------------------------------------

def test_total_hidden(datagate, people):
    body = ok(datagate, people, "_total=hide")
    assert "total" not in body
    assert body["rows"] == PEOPLE


def test_total_and_rowid_hidden_together(datagate, people):
    body = ok(datagate, people, "_shape=objects&_total=hide&_rowid=hide&_size=1")
    assert "total" not in body
    assert body["rows"] == [{"name": "Dave", "score": 30, "city": "Paris"}]


@pytest.mark.parametrize("param", ["_rowid", "_total"])
@pytest.mark.parametrize("value", ["", "show", "HIDE", "true", "1"])
def test_invalid_toggle_value(datagate, people, param, value):
    assert_error(get(datagate, people, f"{param}={value}"), 400)


# --------------------------------------------------------------------------
# Repeated control parameters
# --------------------------------------------------------------------------

@pytest.mark.parametrize("query", [
    "_size=2&_size=2",
    "_size=2&_size=3",
    "_offset=0&_offset=0",
    "_shape=objects&_shape=objects",
    "_shape=lists&_shape=objects",
    "_sort=name&_sort=name",
    "_sort_desc=name&_sort_desc=score",
    "_rowid=hide&_rowid=hide",
    "_total=hide&_total=hide",
])
def test_repeated_control_parameter(datagate, people, query):
    assert_error(get(datagate, people, query), 400)


def test_errors_keep_cors(datagate, people):
    resp = get(datagate, people, "_size=0")
    assert resp.status == 400
    assert resp.headers.get("Access-Control-Allow-Origin") == "*"
