"""Acceptance tests: pagination, sorting, and response controls."""
import pytest

SORTABLE_COLUMNS = ["name", "score", "city"]
SORTABLE_ROWS = [
    ["carol", 20, "Oslo"],
    ["alice", 10, "Bergen"],
    ["dave", 10, "Oslo"],
    ["bob", 30, "Bergen"],
    ["eve", 20, "Trondheim"],
]


def assert_error(status, body, expected_status=400):
    assert status == expected_status, body
    assert isinstance(body, dict), body
    assert body.get("ok") is False
    assert isinstance(body.get("error"), str) and body["error"]


def endpoint_for(client, source):
    status, _, body = client.convert(source)
    assert status == 200, body
    return body["endpoint"]


@pytest.fixture
def many(client, csv_base):
    return endpoint_for(client, csv_base + "/many.csv")


@pytest.fixture
def sortable(client, csv_base):
    return endpoint_for(client, csv_base + "/sortable.csv")


def ok(client, endpoint, params):
    status, _, body = client.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


# ---------------------------------------------------------------- total

def test_total_present_by_default(client, many):
    body = ok(client, many, None)
    assert body["total"] == 150
    assert isinstance(body["total"], int) and not isinstance(body["total"], bool)
    assert len(body["rows"]) == 100


def test_total_is_pre_pagination(client, many):
    body = ok(client, many, {"_size": "7", "_offset": "20"})
    assert body["total"] == 150
    assert len(body["rows"]) == 7


def test_total_small_dataset(client, sortable):
    body = ok(client, sortable, None)
    assert body["total"] == 5
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE_ROWS


# ---------------------------------------------------------------- pagination

def test_size_limits_rows(client, many):
    body = ok(client, many, {"_size": "10"})
    assert body["rows"] == [[i, i * i] for i in range(1, 11)]


def test_size_one(client, many):
    body = ok(client, many, {"_size": "1"})
    assert body["rows"] == [[1, 1]]


def test_size_larger_than_default(client, many):
    body = ok(client, many, {"_size": "150"})
    assert body["rows"] == [[i, i * i] for i in range(1, 151)]


def test_size_exceeds_available_returns_all(client, many):
    body = ok(client, many, {"_size": "1000"})
    assert body["rows"] == [[i, i * i] for i in range(1, 151)]
    assert body["total"] == 150


def test_offset_skips_rows(client, many):
    body = ok(client, many, {"_offset": "5", "_size": "3"})
    assert body["rows"] == [[6, 36], [7, 49], [8, 64]]


def test_offset_default_size(client, many):
    body = ok(client, many, {"_offset": "100"})
    assert body["rows"] == [[i, i * i] for i in range(101, 151)]


def test_offset_zero(client, many):
    body = ok(client, many, {"_offset": "0", "_size": "2"})
    assert body["rows"] == [[1, 1], [2, 4]]


def test_offset_past_end_returns_empty(client, many):
    body = ok(client, many, {"_offset": "500"})
    assert body["rows"] == []
    assert body["total"] == 150


def test_offset_exact_end_returns_empty(client, many):
    body = ok(client, many, {"_offset": "150"})
    assert body["rows"] == []


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "", "1.5", "10x"])
def test_invalid_size(client, many, bad):
    status, _, body = client.get(many, {"_size": bad})
    assert_error(status, body)


@pytest.mark.parametrize("bad", ["-1", "abc", "", "2.0", "x3"])
def test_invalid_offset(client, many, bad):
    status, _, body = client.get(many, {"_offset": bad})
    assert_error(status, body)


# ---------------------------------------------------------------- sorting

def test_sort_ascending_numeric_stable(client, sortable):
    body = ok(client, sortable, {"_sort": "score"})
    assert body["rows"] == [
        ["alice", 10, "Bergen"],
        ["dave", 10, "Oslo"],
        ["carol", 20, "Oslo"],
        ["eve", 20, "Trondheim"],
        ["bob", 30, "Bergen"],
    ]
    assert body["total"] == 5


def test_sort_ascending_text(client, sortable):
    body = ok(client, sortable, {"_sort": "name"})
    assert [r[0] for r in body["rows"]] == ["alice", "bob", "carol", "dave", "eve"]


def test_sort_desc_numeric_stable(client, sortable):
    body = ok(client, sortable, {"_sort_desc": "score"})
    assert body["rows"] == [
        ["bob", 30, "Bergen"],
        ["carol", 20, "Oslo"],
        ["eve", 20, "Trondheim"],
        ["alice", 10, "Bergen"],
        ["dave", 10, "Oslo"],
    ]


def test_sort_desc_text_stable(client, sortable):
    body = ok(client, sortable, {"_sort_desc": "city"})
    assert [r[0] for r in body["rows"]] == ["eve", "carol", "dave", "alice", "bob"]


def test_sort_numeric_not_lexicographic(client, many):
    body = ok(client, many, {"_sort_desc": "n", "_size": "3"})
    assert body["rows"] == [[150, 22500], [149, 22201], [148, 21904]]


def test_sort_desc_wins_over_sort(client, sortable):
    body = ok(client, sortable, [("_sort", "name"), ("_sort_desc", "name")])
    assert [r[0] for r in body["rows"]] == ["eve", "dave", "carol", "bob", "alice"]


def test_sort_desc_wins_regardless_of_order(client, sortable):
    body = ok(client, sortable, [("_sort_desc", "name"), ("_sort", "name")])
    assert [r[0] for r in body["rows"]] == ["eve", "dave", "carol", "bob", "alice"]


def test_sort_applied_before_pagination(client, many):
    body = ok(client, many, {"_sort_desc": "n", "_offset": "10", "_size": "2"})
    assert body["rows"] == [[140, 19600], [139, 19321]]
    assert body["total"] == 150


def test_sort_with_pagination_small(client, sortable):
    body = ok(client, sortable, {"_sort": "score", "_offset": "1", "_size": "2"})
    assert body["rows"] == [["dave", 10, "Oslo"], ["carol", 20, "Oslo"]]


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
def test_sort_unknown_column(client, sortable, param):
    status, _, body = client.get(sortable, {param: "nope"})
    assert_error(status, body)


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
def test_sort_empty_value(client, sortable, param):
    status, _, body = client.get(sortable, {param: ""})
    assert_error(status, body)


def test_sort_column_case_sensitive(client, sortable):
    status, _, body = client.get(sortable, {"_sort": "NAME"})
    assert_error(status, body)


def test_sort_does_not_mutate_dataset(client, sortable):
    ok(client, sortable, {"_sort_desc": "name"})
    body = ok(client, sortable, None)
    assert body["rows"] == SORTABLE_ROWS


# ---------------------------------------------------------------- shape

def test_shape_lists_explicit(client, sortable):
    body = ok(client, sortable, {"_shape": "lists"})
    assert body["columns"] == SORTABLE_COLUMNS
    assert body["rows"] == SORTABLE_ROWS


def test_shape_default_lists_no_rowid(client, sortable):
    body = ok(client, sortable, None)
    assert all(isinstance(r, list) for r in body["rows"])
    assert "rowid" not in body["columns"]


def test_shape_objects(client, sortable):
    body = ok(client, sortable, {"_shape": "objects"})
    assert body["columns"] == SORTABLE_COLUMNS
    assert "rowid" not in body["columns"]
    assert body["total"] == 5
    expected = [
        # rowid is the 1-based source-file row number; the header is row 1.
        dict(zip(SORTABLE_COLUMNS, row), rowid=i + 2)
        for i, row in enumerate(SORTABLE_ROWS)
    ]
    assert body["rows"] == expected


def test_shape_objects_rowid_follows_source_after_sort(client, sortable):
    body = ok(client, sortable, {"_shape": "objects", "_sort": "score"})
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("alice", 3), ("dave", 4), ("carol", 2), ("eve", 6), ("bob", 5),
    ]


def test_shape_objects_rowid_with_offset(client, many):
    body = ok(client, many, {"_shape": "objects", "_offset": "120", "_size": "2"})
    assert body["rows"] == [
        {"rowid": 122, "n": 121, "square": 14641},
        {"rowid": 123, "n": 122, "square": 14884},
    ]


@pytest.mark.parametrize("bad", ["", "dicts", "OBJECTS", "list", "object"])
def test_shape_invalid(client, sortable, bad):
    status, _, body = client.get(sortable, {"_shape": bad})
    assert_error(status, body)


# ---------------------------------------------------------------- toggles

def test_rowid_hide_objects(client, sortable):
    body = ok(client, sortable, {"_shape": "objects", "_rowid": "hide"})
    assert body["rows"] == [dict(zip(SORTABLE_COLUMNS, r)) for r in SORTABLE_ROWS]
    assert body["columns"] == SORTABLE_COLUMNS


def test_rowid_hide_lists(client, sortable):
    body = ok(client, sortable, {"_rowid": "hide"})
    assert body["rows"] == SORTABLE_ROWS
    assert body["columns"] == SORTABLE_COLUMNS


def test_total_hide(client, sortable):
    body = ok(client, sortable, {"_total": "hide"})
    assert "total" not in body
    assert body["rows"] == SORTABLE_ROWS


def test_total_and_rowid_hide_together(client, sortable):
    body = ok(client, sortable,
              {"_total": "hide", "_rowid": "hide", "_shape": "objects", "_size": "1"})
    assert "total" not in body
    assert body["rows"] == [{"name": "carol", "score": 20, "city": "Oslo"}]


@pytest.mark.parametrize("param", ["_rowid", "_total"])
@pytest.mark.parametrize("bad", ["", "show", "HIDE", "true", "1", "hidden"])
def test_toggle_invalid_value(client, sortable, param, bad):
    status, _, body = client.get(sortable, {param: bad})
    assert_error(status, body)


# ---------------------------------------------------------------- repeats

@pytest.mark.parametrize("pairs", [
    [("_size", "1"), ("_size", "2")],
    [("_size", "1"), ("_size", "1")],
    [("_offset", "0"), ("_offset", "1")],
    [("_shape", "lists"), ("_shape", "lists")],
    [("_shape", "objects"), ("_shape", "lists")],
    [("_sort", "name"), ("_sort", "name")],
    [("_sort_desc", "score"), ("_sort_desc", "name")],
    [("_rowid", "hide"), ("_rowid", "hide")],
    [("_total", "hide"), ("_total", "hide")],
])
def test_repeated_control_parameter(client, sortable, pairs):
    status, _, body = client.get(sortable, pairs)
    assert_error(status, body)


# ---------------------------------------------------------------- envelope

def test_envelope_keeps_existing_fields(client, sortable):
    body = ok(client, sortable, {"_size": "2", "_sort": "name", "_shape": "objects"})
    assert body["ok"] is True
    assert isinstance(body["query_ms"], (int, float)) and body["query_ms"] >= 0
    assert body["columns"] == SORTABLE_COLUMNS
    assert [r["name"] for r in body["rows"]] == ["alice", "bob"]
    assert body["total"] == 5


def test_controls_on_unknown_dataset_still_404(client):
    status, _, body = client.get("/datasets/definitely-unknown-id-12345",
                                 {"_size": "5"})
    assert_error(status, body, 404)
