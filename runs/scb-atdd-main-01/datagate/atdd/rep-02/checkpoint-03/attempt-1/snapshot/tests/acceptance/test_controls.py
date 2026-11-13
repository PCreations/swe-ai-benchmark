"""Acceptance tests: pagination, sorting, and response controls on GET /datasets/<id>."""

import pytest


def endpoint_for(dg, file_server, name):
    status, data, _ = dg.get("/convert", {"source": f"{file_server}/{name}"})
    assert status == 200, data
    return data["endpoint"]


def query(dg, file_server, name, params):
    return dg.get(endpoint_for(dg, file_server, name), params)


def ok(dg, file_server, name, params):
    status, data, _ = query(dg, file_server, name, params)
    assert status == 200, data
    assert data["ok"] is True
    return data


def assert_400(status, data):
    assert status == 400
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


def ids(data):
    return [r[0] for r in data["rows"]]


# ---------------------------------------------------------------- total

def test_total_is_full_count_by_default(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [])
    assert data["total"] == 150
    assert isinstance(data["total"], int) and not isinstance(data["total"], bool)
    assert len(data["rows"]) == 100


def test_total_small_dataset(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv", [])
    assert data["total"] == 3


def test_total_unaffected_by_pagination(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_size", "5"), ("_offset", "10")])
    assert data["total"] == 150
    assert len(data["rows"]) == 5


def test_total_hide(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_total", "hide")])
    assert "total" not in data
    assert len(data["rows"]) == 100


# ---------------------------------------------------------------- pagination

def test_size_limits_rows(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_size", "7")])
    assert ids(data) == [1, 2, 3, 4, 5, 6, 7]
    assert data["columns"] == ["n", "square", "word"]


def test_size_one(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_size", "1")])
    assert data["rows"] == [[1, 1, "w1"]]


def test_size_above_default_returns_more(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_size", "120")])
    assert ids(data) == list(range(1, 121))


def test_size_exceeding_rows_returns_all(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_size", "1000")])
    assert ids(data) == list(range(1, 151))
    data = ok(datagate, file_server, "comma.csv", [("_size", "50")])
    assert len(data["rows"]) == 3


def test_offset_skips_rows(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_offset", "140")])
    assert ids(data) == list(range(141, 151))


def test_offset_zero(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_offset", "0"), ("_size", "3")])
    assert ids(data) == [1, 2, 3]


def test_offset_and_size(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_offset", "20"), ("_size", "5")])
    assert data["rows"] == [[21, 441, "w21"], [22, 484, "w22"], [23, 529, "w23"],
                            [24, 576, "w24"], [25, 625, "w25"]]


def test_offset_beyond_end_returns_empty(datagate, file_server):
    data = ok(datagate, file_server, "many.csv", [("_offset", "500")])
    assert data["rows"] == []
    assert data["total"] == 150


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", "", " "])
def test_invalid_size(datagate, file_server, value):
    status, data, _ = query(datagate, file_server, "many.csv", [("_size", value)])
    assert_400(status, data)


@pytest.mark.parametrize("value", ["-1", "abc", "2.0", "", " "])
def test_invalid_offset(datagate, file_server, value):
    status, data, _ = query(datagate, file_server, "many.csv", [("_offset", value)])
    assert_400(status, data)


# ---------------------------------------------------------------- sorting

def test_sort_ascending_numeric(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort", "score")])
    assert ids(data) == [1, 3, 5, 2, 4]
    assert data["total"] == 5


def test_sort_ascending_text_is_stable(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort", "grp")])
    assert ids(data) == [2, 4, 1, 3, 5]


def test_sort_ascending_text_unique(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort", "name")])
    assert [r[2] for r in data["rows"]] == ["Ann", "Bob", "Cid", "Dan", "Eve"]


def test_sort_descending_numeric_is_stable(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort_desc", "score")])
    assert ids(data) == [2, 4, 3, 5, 1]


def test_sort_descending_text_is_stable(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort_desc", "grp")])
    assert ids(data) == [5, 1, 3, 2, 4]


def test_sort_desc_wins_over_sort(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort", "name"), ("_sort_desc", "id")])
    assert ids(data) == [5, 4, 3, 2, 1]
    data = ok(datagate, file_server, "sortable.csv", [("_sort_desc", "id"), ("_sort", "name")])
    assert ids(data) == [5, 4, 3, 2, 1]


def test_sort_applied_before_pagination(datagate, file_server):
    data = ok(datagate, file_server, "many.csv",
              [("_sort_desc", "n"), ("_size", "3"), ("_offset", "2")])
    assert ids(data) == [148, 147, 146]
    assert data["total"] == 150
    data = ok(datagate, file_server, "sortable.csv",
              [("_sort", "score"), ("_size", "2"), ("_offset", "1")])
    assert ids(data) == [3, 5]


def test_sort_does_not_alter_columns(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_sort", "score")])
    assert data["columns"] == ["id", "grp", "name", "score"]
    assert data["rows"][0] == [1, "b", "Eve", 10]


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
def test_sort_unknown_column(datagate, file_server, param):
    status, data, _ = query(datagate, file_server, "sortable.csv", [(param, "nope")])
    assert_400(status, data)


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
def test_sort_empty_value(datagate, file_server, param):
    status, data, _ = query(datagate, file_server, "sortable.csv", [(param, "")])
    assert_400(status, data)


# ---------------------------------------------------------------- shape

def test_shape_lists_explicit(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv", [("_shape", "lists")])
    assert data["columns"] == ["name", "age", "score"]
    assert data["rows"] == [["Alice", 30, 88.5], ["Bob", 25, 92.25], ["Carol", 41, 70]]


def test_shape_lists_default_has_array_rows(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv", [])
    assert all(isinstance(r, list) for r in data["rows"])


def test_shape_objects(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv", [("_shape", "objects")])
    assert data["columns"] == ["name", "age", "score"]
    assert "rowid" not in data["columns"]
    assert data["rows"] == [
        {"rowid": 1, "name": "Alice", "age": 30, "score": 88.5},
        {"rowid": 2, "name": "Bob", "age": 25, "score": 92.25},
        {"rowid": 3, "name": "Carol", "age": 41, "score": 70},
    ]
    assert data["total"] == 3


def test_shape_objects_rowid_follows_source_row_when_sorted(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [("_shape", "objects"), ("_sort", "name")])
    assert [(r["rowid"], r["name"]) for r in data["rows"]] == [
        (3, "Ann"), (2, "Bob"), (5, "Cid"), (4, "Dan"), (1, "Eve")]


def test_shape_objects_rowid_with_offset(datagate, file_server):
    data = ok(datagate, file_server, "many.csv",
              [("_shape", "objects"), ("_offset", "120"), ("_size", "2")])
    assert data["rows"] == [
        {"rowid": 121, "n": 121, "square": 14641, "word": "w121"},
        {"rowid": 122, "n": 122, "square": 14884, "word": "w122"},
    ]


def test_shape_objects_rowid_hide(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv", [("_shape", "objects"), ("_rowid", "hide")])
    assert data["rows"] == [
        {"name": "Alice", "age": 30, "score": 88.5},
        {"name": "Bob", "age": 25, "score": 92.25},
        {"name": "Carol", "age": 41, "score": 70},
    ]
    assert "rowid" not in data["columns"]


def test_rowid_hide_with_lists(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv", [("_rowid", "hide")])
    assert data["columns"] == ["name", "age", "score"]
    assert data["rows"] == [["Alice", 30, 88.5], ["Bob", 25, 92.25], ["Carol", 41, 70]]


def test_both_toggles_hide(datagate, file_server):
    data = ok(datagate, file_server, "comma.csv",
              [("_shape", "objects"), ("_rowid", "hide"), ("_total", "hide")])
    assert "total" not in data
    assert data["rows"][0] == {"name": "Alice", "age": 30, "score": 88.5}


@pytest.mark.parametrize("value", ["", "array", "object", "LISTS", "dicts"])
def test_invalid_shape(datagate, file_server, value):
    status, data, _ = query(datagate, file_server, "comma.csv", [("_shape", value)])
    assert_400(status, data)


@pytest.mark.parametrize("param", ["_rowid", "_total"])
@pytest.mark.parametrize("value", ["", "show", "HIDE", "true", "1"])
def test_invalid_toggle_value(datagate, file_server, param, value):
    status, data, _ = query(datagate, file_server, "comma.csv", [(param, value)])
    assert_400(status, data)


# ---------------------------------------------------------------- repetition

@pytest.mark.parametrize("param,value", [
    ("_size", "5"),
    ("_offset", "1"),
    ("_shape", "objects"),
    ("_sort", "score"),
    ("_sort_desc", "score"),
    ("_rowid", "hide"),
    ("_total", "hide"),
])
def test_repeated_control_parameter(datagate, file_server, param, value):
    status, data, _ = query(datagate, file_server, "sortable.csv", [(param, value), (param, value)])
    assert_400(status, data)


def test_repeated_control_parameter_different_values(datagate, file_server):
    status, data, _ = query(datagate, file_server, "sortable.csv", [("_size", "1"), ("_size", "2")])
    assert_400(status, data)


def test_error_on_dataset_keeps_cors(datagate, file_server):
    status, _, headers = query(datagate, file_server, "sortable.csv", [("_size", "0")])
    assert status == 400
    assert headers.get("Access-Control-Allow-Origin") in ("*", "http://example.test")


def test_combined_controls(datagate, file_server):
    data = ok(datagate, file_server, "sortable.csv", [
        ("_sort_desc", "grp"), ("_offset", "1"), ("_size", "3"), ("_shape", "objects")])
    assert data["total"] == 5
    assert data["rows"] == [
        {"rowid": 1, "id": 1, "grp": "b", "name": "Eve", "score": 10},
        {"rowid": 3, "id": 3, "grp": "b", "name": "Ann", "score": 20},
        {"rowid": 2, "id": 2, "grp": "a", "name": "Bob", "score": 30},
    ]
