"""Acceptance tests for pagination, sorting and response-shape controls."""

import pytest

from test_datagate import assert_error, load

# people.csv, in source order (rowid, name, age, city)
PEOPLE = [
    (1, "Carol", 40, "Paris"),
    (2, "Alice", 30, "Lyon"),
    (3, "Bob", 25, "Paris"),
    (4, "Dave", 30, "Nice"),
    (5, "Eve", 22, "Lyon"),
    (6, "Frank", 30, "Paris"),
]
COLUMNS = ["name", "age", "city"]


def as_list(p):
    return [p[1], p[2], p[3]]


def by_ids(*ids):
    idx = {p[0]: p for p in PEOPLE}
    return [as_list(idx[i]) for i in ids]


@pytest.fixture(scope="module")
def people(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/people.csv")
    return endpoint


@pytest.fixture(scope="module")
def big(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/big.csv")
    return endpoint


def ok(dg, endpoint, params):
    status, _, body = dg.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


# ---------- total ----------

def test_total_present_default(dg, people):
    body = ok(dg, people, None)
    assert body["total"] == 6
    assert isinstance(body["total"], int) and not isinstance(body["total"], bool)


def test_total_is_pre_pagination_count(dg, big):
    body = ok(dg, big, {"_size": "10", "_offset": "5"})
    assert body["total"] == 150
    assert len(body["rows"]) == 10


def test_default_page_still_100_with_total(dg, big):
    body = ok(dg, big, None)
    assert len(body["rows"]) == 100
    assert body["total"] == 150
    assert body["rows"][0] == [1, 1, "t1"]


# ---------- pagination ----------

def test_size_limits_rows(dg, people):
    body = ok(dg, people, {"_size": "2"})
    assert body["rows"] == by_ids(1, 2)
    assert body["columns"] == COLUMNS


def test_size_larger_than_available_returns_all(dg, big):
    body = ok(dg, big, {"_size": "1000"})
    assert len(body["rows"]) == 150
    assert body["rows"][-1] == [150, 22500, "t150"]


def test_offset_skips_rows(dg, people):
    body = ok(dg, people, {"_offset": "4"})
    assert body["rows"] == by_ids(5, 6)
    assert body["total"] == 6


def test_size_and_offset(dg, big):
    body = ok(dg, big, {"_size": "3", "_offset": "120"})
    assert body["rows"] == [[121, 14641, "t121"], [122, 14884, "t122"], [123, 15129, "t123"]]


def test_offset_with_default_size(dg, big):
    body = ok(dg, big, {"_offset": "30"})
    assert len(body["rows"]) == 100
    assert body["rows"][0] == [31, 961, "t31"]


def test_offset_beyond_end_returns_empty(dg, people):
    body = ok(dg, people, {"_offset": "50"})
    assert body["rows"] == []
    assert body["total"] == 6


def test_offset_zero_is_valid(dg, people):
    body = ok(dg, people, {"_offset": "0"})
    assert body["rows"] == by_ids(1, 2, 3, 4, 5, 6)


@pytest.mark.parametrize("value", ["0", "-1", "abc", "", "1.5", " "])
def test_invalid_size(dg, people, value):
    status, _, body = dg.get(people, {"_size": value})
    assert_error(status, body, 400)


@pytest.mark.parametrize("value", ["-1", "abc", "", "2.0", " "])
def test_invalid_offset(dg, people, value):
    status, _, body = dg.get(people, {"_offset": value})
    assert_error(status, body, 400)


# ---------- sorting ----------

def test_sort_ascending_numeric_stable(dg, people):
    body = ok(dg, people, {"_sort": "age"})
    assert body["rows"] == by_ids(5, 3, 2, 4, 6, 1)


def test_sort_descending_numeric_stable(dg, people):
    body = ok(dg, people, {"_sort_desc": "age"})
    assert body["rows"] == by_ids(1, 2, 4, 6, 3, 5)


def test_sort_ascending_text_stable(dg, people):
    body = ok(dg, people, {"_sort": "city"})
    assert body["rows"] == by_ids(2, 5, 4, 1, 3, 6)


def test_sort_descending_text(dg, people):
    body = ok(dg, people, {"_sort_desc": "name"})
    assert body["rows"] == by_ids(6, 5, 4, 1, 3, 2)


def test_sort_desc_wins_over_sort(dg, people):
    body = ok(dg, people, [("_sort", "name"), ("_sort_desc", "age")])
    assert body["rows"] == by_ids(1, 2, 4, 6, 3, 5)


def test_sort_applied_before_pagination(dg, people):
    body = ok(dg, people, {"_sort": "age", "_size": "2", "_offset": "1"})
    assert body["rows"] == by_ids(3, 2)
    assert body["total"] == 6


def test_sort_numeric_not_lexicographic(dg, big):
    body = ok(dg, big, {"_sort_desc": "n", "_size": "3"})
    assert body["rows"] == [[150, 22500, "t150"], [149, 22201, "t149"], [148, 21904, "t148"]]


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
@pytest.mark.parametrize("value", ["", "nope", "Age"])
def test_sort_invalid_column(dg, people, param, value):
    status, _, body = dg.get(people, {param: value})
    assert_error(status, body, 400)


def test_sort_desc_invalid_even_with_valid_sort(dg, people):
    status, _, body = dg.get(people, [("_sort", "age"), ("_sort_desc", "nope")])
    assert_error(status, body, 400)


# ---------- shape ----------

def test_shape_lists_explicit(dg, people):
    body = ok(dg, people, {"_shape": "lists"})
    assert body["columns"] == COLUMNS
    assert body["rows"] == by_ids(1, 2, 3, 4, 5, 6)


def test_default_shape_lists_has_no_rowid(dg, people):
    body = ok(dg, people, None)
    assert all(isinstance(r, list) for r in body["rows"])
    assert "rowid" not in body["columns"]


def test_shape_objects(dg, people):
    body = ok(dg, people, {"_shape": "objects"})
    assert body["columns"] == COLUMNS
    assert "rowid" not in body["columns"]
    assert body["rows"] == [
        # rowid is the 1-based source-file row number; the header is row 1
        {"rowid": p[0] + 1, "name": p[1], "age": p[2], "city": p[3]} for p in PEOPLE
    ]
    assert body["total"] == 6


def test_shape_objects_rowid_follows_source_row_after_sort(dg, people):
    body = ok(dg, people, {"_shape": "objects", "_sort": "age", "_size": "3"})
    assert [r["rowid"] for r in body["rows"]] == [6, 4, 3]
    assert [r["name"] for r in body["rows"]] == ["Eve", "Bob", "Alice"]


def test_shape_objects_rowid_with_offset(dg, big):
    body = ok(dg, big, {"_shape": "objects", "_offset": "140", "_size": "2"})
    assert body["rows"] == [
        {"rowid": 142, "n": 141, "square": 19881, "tag": "t141"},
        {"rowid": 143, "n": 142, "square": 20164, "tag": "t142"},
    ]


@pytest.mark.parametrize("value", ["", "object", "OBJECTS", "arrays"])
def test_invalid_shape(dg, people, value):
    status, _, body = dg.get(people, {"_shape": value})
    assert_error(status, body, 400)


# ---------- visibility toggles ----------

def test_rowid_hide(dg, people):
    body = ok(dg, people, {"_shape": "objects", "_rowid": "hide"})
    assert body["rows"] == [
        {"name": p[1], "age": p[2], "city": p[3]} for p in PEOPLE
    ]
    assert body["total"] == 6


def test_total_hide(dg, people):
    body = ok(dg, people, {"_total": "hide"})
    assert "total" not in body
    assert body["rows"] == by_ids(1, 2, 3, 4, 5, 6)
    assert body["columns"] == COLUMNS


def test_both_toggles_hide(dg, people):
    body = ok(dg, people, {"_shape": "objects", "_rowid": "hide", "_total": "hide",
                           "_size": "1"})
    assert "total" not in body
    assert body["rows"] == [{"name": "Carol", "age": 40, "city": "Paris"}]


@pytest.mark.parametrize("param", ["_rowid", "_total"])
@pytest.mark.parametrize("value", ["", "show", "HIDE", "1"])
def test_invalid_toggle_value(dg, people, param, value):
    status, _, body = dg.get(people, {param: value})
    assert_error(status, body, 400)


# ---------- repeated control parameters ----------

@pytest.mark.parametrize("param,value", [
    ("_size", "2"),
    ("_offset", "1"),
    ("_shape", "objects"),
    ("_sort", "age"),
    ("_sort_desc", "age"),
    ("_rowid", "hide"),
    ("_total", "hide"),
])
def test_repeated_control_param(dg, people, param, value):
    status, _, body = dg.get(people, [(param, value), (param, value)])
    assert_error(status, body, 400)


def test_repeated_control_param_different_values(dg, people):
    status, _, body = dg.get(people, [("_size", "2"), ("_size", "3")])
    assert_error(status, body, 400)


def test_error_has_cors_header(dg, people):
    status, headers, body = dg.get(people, {"_size": "0"})
    assert_error(status, body, 400)
    assert headers.get("Access-Control-Allow-Origin") == "*"
