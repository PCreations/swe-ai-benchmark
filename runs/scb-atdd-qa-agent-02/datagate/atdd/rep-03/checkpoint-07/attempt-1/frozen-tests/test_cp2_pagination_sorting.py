"""Checkpoint 2: pagination, sorting, and response controls on GET /datasets/<id>."""
import pytest

from test_datagate import assert_error, convert_ok

SORT_COLUMNS = ["name", "score", "city"]
SORT_ROWS = [
    ["carol", 3, "Paris"],
    ["alice", 1, "Lyon"],
    ["bob", 3, "Berlin"],
    ["dave", 2, "Paris"],
    ["erin", 1, "Oslo"],
]


def query(dg, endpoint, params):
    return dg.request(endpoint, params)


def query_ok(dg, endpoint, params):
    status, _, data = dg.request(endpoint, params)
    assert status == 200, (status, data)
    assert data["ok"] is True
    return data


@pytest.fixture
def sort_ep(dg, files_base):
    return convert_ok(dg, files_base + "/sort.csv")


@pytest.fixture
def many_ep(dg, files_base):
    return convert_ok(dg, files_base + "/many.csv")


# ---------- total ----------

def test_total_present_default(dg, sort_ep):
    data = query_ok(dg, sort_ep, [])
    assert data["total"] == 5
    assert isinstance(data["total"], int) and not isinstance(data["total"], bool)


def test_total_is_before_pagination(dg, many_ep):
    data = query_ok(dg, many_ep, [])
    assert data["total"] == 150
    assert len(data["rows"]) == 100


def test_total_unchanged_by_size_and_offset(dg, many_ep):
    data = query_ok(dg, many_ep, [("_size", "7"), ("_offset", "20")])
    assert data["total"] == 150
    assert len(data["rows"]) == 7


def test_total_hide(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_total", "hide")])
    assert "total" not in data
    assert data["rows"] == SORT_ROWS


# ---------- pagination ----------

def test_size_limits_rows(dg, many_ep):
    data = query_ok(dg, many_ep, [("_size", "3")])
    assert data["rows"] == [[1, "item1"], [2, "item2"], [3, "item3"]]


def test_size_larger_than_available_returns_all(dg, many_ep):
    data = query_ok(dg, many_ep, [("_size", "500")])
    assert len(data["rows"]) == 150
    assert data["rows"][0] == [1, "item1"]
    assert data["rows"][-1] == [150, "item150"]


def test_size_default_100(dg, many_ep):
    data = query_ok(dg, many_ep, [])
    assert len(data["rows"]) == 100
    assert data["rows"][-1] == [100, "item100"]


def test_offset_skips_rows(dg, many_ep):
    data = query_ok(dg, many_ep, [("_offset", "10"), ("_size", "2")])
    assert data["rows"] == [[11, "item11"], [12, "item12"]]


def test_offset_with_default_size(dg, many_ep):
    data = query_ok(dg, many_ep, [("_offset", "100")])
    assert len(data["rows"]) == 50
    assert data["rows"][0] == [101, "item101"]
    assert data["rows"][-1] == [150, "item150"]


def test_offset_zero_explicit(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_offset", "0")])
    assert data["rows"] == SORT_ROWS


def test_offset_beyond_end_returns_empty(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_offset", "50")])
    assert data["rows"] == []
    assert data["total"] == 5
    assert data["columns"] == SORT_COLUMNS


def test_offset_near_end_partial_page(dg, many_ep):
    data = query_ok(dg, many_ep, [("_offset", "148"), ("_size", "5")])
    assert data["rows"] == [[149, "item149"], [150, "item150"]]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", "", " ", "1e2"])
def test_invalid_size_400(dg, sort_ep, value):
    status, _, data = query(dg, sort_ep, [("_size", value)])
    assert_error(status, data, 400)


@pytest.mark.parametrize("value", ["-1", "abc", "2.0", "", " "])
def test_invalid_offset_400(dg, sort_ep, value):
    status, _, data = query(dg, sort_ep, [("_offset", value)])
    assert_error(status, data, 400)


# ---------- sorting ----------

def test_sort_ascending_numeric_stable(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort", "score")])
    assert data["rows"] == [
        ["alice", 1, "Lyon"],
        ["erin", 1, "Oslo"],
        ["dave", 2, "Paris"],
        ["carol", 3, "Paris"],
        ["bob", 3, "Berlin"],
    ]


def test_sort_descending_numeric_stable(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort_desc", "score")])
    assert data["rows"] == [
        ["carol", 3, "Paris"],
        ["bob", 3, "Berlin"],
        ["dave", 2, "Paris"],
        ["alice", 1, "Lyon"],
        ["erin", 1, "Oslo"],
    ]


def test_sort_ascending_text(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort", "name")])
    assert [r[0] for r in data["rows"]] == ["alice", "bob", "carol", "dave", "erin"]


def test_sort_descending_text(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort_desc", "name")])
    assert [r[0] for r in data["rows"]] == ["erin", "dave", "carol", "bob", "alice"]


def test_sort_text_ties_stable(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort", "city")])
    assert data["rows"] == [
        ["bob", 3, "Berlin"],
        ["alice", 1, "Lyon"],
        ["erin", 1, "Oslo"],
        ["carol", 3, "Paris"],
        ["dave", 2, "Paris"],
    ]


def test_sort_desc_wins_over_sort(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort", "name"), ("_sort_desc", "name")])
    assert [r[0] for r in data["rows"]] == ["erin", "dave", "carol", "bob", "alice"]


def test_sort_desc_wins_over_sort_other_column(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort_desc", "name"), ("_sort", "score")])
    assert [r[0] for r in data["rows"]] == ["erin", "dave", "carol", "bob", "alice"]


def test_sort_applied_before_pagination(dg, many_ep):
    data = query_ok(dg, many_ep, [("_sort_desc", "n"), ("_size", "3")])
    assert data["rows"] == [[150, "item150"], [149, "item149"], [148, "item148"]]
    assert data["total"] == 150


def test_sort_with_offset(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_sort", "name"), ("_offset", "1"), ("_size", "2")])
    assert [r[0] for r in data["rows"]] == ["bob", "carol"]
    assert data["total"] == 5


def test_sort_numeric_not_lexicographic(dg, many_ep):
    data = query_ok(dg, many_ep, [("_sort", "n"), ("_offset", "8"), ("_size", "3")])
    assert [r[0] for r in data["rows"]] == [9, 10, 11]


def test_sort_column_with_whitespace_name(dg, files_base):
    ep = convert_ok(dg, files_base + "/wsheader.csv")
    data = query_ok(dg, ep, [("_sort_desc", " name ")])
    assert [r[0] for r in data["rows"]] == ["Bob", "Alice"]


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
@pytest.mark.parametrize("value", ["", "nope", "NAME", " name"])
def test_sort_invalid_column_400(dg, sort_ep, param, value):
    status, _, data = query(dg, sort_ep, [(param, value)])
    assert_error(status, data, 400)


def test_sort_rowid_is_not_a_column(dg, sort_ep):
    status, _, data = query(dg, sort_ep, [("_sort", "rowid")])
    assert_error(status, data, 400)


# ---------- response shape ----------

def test_shape_lists_default(dg, sort_ep):
    data = query_ok(dg, sort_ep, [])
    assert data["columns"] == SORT_COLUMNS
    assert data["rows"] == SORT_ROWS


def test_shape_lists_explicit(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_shape", "lists")])
    assert data["columns"] == SORT_COLUMNS
    assert data["rows"] == SORT_ROWS


def test_shape_objects(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_shape", "objects")])
    assert data["columns"] == SORT_COLUMNS
    assert "rowid" not in data["columns"]
    expected = [
        # rowid is the source-file row number; the header is row 1.
        {"rowid": i + 2, **dict(zip(SORT_COLUMNS, row))}
        for i, row in enumerate(SORT_ROWS)
    ]
    assert data["rows"] == expected
    assert data["total"] == 5


def test_shape_objects_rowid_follows_row_after_sort(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_shape", "objects"), ("_sort", "name")])
    assert [(r["name"], r["rowid"]) for r in data["rows"]] == [
        ("alice", 3), ("bob", 4), ("carol", 2), ("dave", 5), ("erin", 6),
    ]


def test_shape_objects_rowid_with_pagination(dg, many_ep):
    data = query_ok(dg, many_ep, [("_shape", "objects"), ("_offset", "120"), ("_size", "2")])
    assert data["rows"] == [
        {"rowid": 122, "n": 121, "label": "item121"},
        {"rowid": 123, "n": 122, "label": "item122"},
    ]


def test_shape_objects_rowid_hide(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_shape", "objects"), ("_rowid", "hide")])
    assert data["rows"] == [dict(zip(SORT_COLUMNS, row)) for row in SORT_ROWS]
    assert data["columns"] == SORT_COLUMNS


def test_shape_lists_rowid_hide_ok(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_rowid", "hide")])
    assert data["rows"] == SORT_ROWS
    assert data["columns"] == SORT_COLUMNS


def test_all_hide_toggles_together(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_shape", "objects"), ("_rowid", "hide"), ("_total", "hide"),
                                  ("_sort_desc", "score"), ("_size", "1")])
    assert data["rows"] == [{"name": "carol", "score": 3, "city": "Paris"}]
    assert "total" not in data


@pytest.mark.parametrize("value", ["", "dicts", "OBJECTS", "list", "array"])
def test_invalid_shape_400(dg, sort_ep, value):
    status, _, data = query(dg, sort_ep, [("_shape", value)])
    assert_error(status, data, 400)


@pytest.mark.parametrize("param", ["_rowid", "_total"])
@pytest.mark.parametrize("value", ["", "show", "HIDE", "true", "1"])
def test_invalid_toggle_400(dg, sort_ep, param, value):
    status, _, data = query(dg, sort_ep, [(param, value)])
    assert_error(status, data, 400)


# ---------- repeated control parameters ----------

@pytest.mark.parametrize("param,value", [
    ("_size", "2"),
    ("_offset", "1"),
    ("_shape", "objects"),
    ("_sort", "name"),
    ("_sort_desc", "name"),
    ("_rowid", "hide"),
    ("_total", "hide"),
])
def test_repeated_control_param_400(dg, sort_ep, param, value):
    status, _, data = query(dg, sort_ep, [(param, value), (param, value)])
    assert_error(status, data, 400)


def test_repeated_param_different_values_400(dg, sort_ep):
    status, _, data = query(dg, sort_ep, [("_size", "2"), ("_size", "3")])
    assert_error(status, data, 400)


# ---------- unaffected behaviour ----------

def test_query_ms_still_present_with_controls(dg, sort_ep):
    data = query_ok(dg, sort_ep, [("_size", "1"), ("_sort", "score")])
    assert isinstance(data["query_ms"], (int, float)) and data["query_ms"] >= 0


def test_unknown_dataset_with_controls_404(dg):
    status, _, data = query(dg, "/datasets/doesnotexist", [("_size", "5")])
    assert_error(status, data, 404)
