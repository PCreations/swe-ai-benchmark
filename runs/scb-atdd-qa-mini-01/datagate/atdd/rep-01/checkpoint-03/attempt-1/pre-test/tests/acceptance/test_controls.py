"""Acceptance tests: pagination, sorting, and response controls on /datasets/<id>."""
import urllib.parse

import pytest

from test_datagate import assert_error

SORT_ROWS = [
    [1, "delta", "b", 30],
    [2, "alpha", "a", 10],
    [3, "charlie", "b", 20],
    [4, "bravo", "a", 10],
    [5, "echo", "c", 40],
]
SORT_COLS = ["id", "name", "grp", "score"]


def endpoint(server, source):
    r = server.convert(source=source)
    assert r.status == 200, r.body
    return r.json()["endpoint"]


@pytest.fixture
def big(server, file_server):
    return endpoint(server, f"{file_server}/big.csv")


@pytest.fixture
def srt(server, file_server):
    return endpoint(server, f"{file_server}/sortme.csv")


def q(server, ep, pairs):
    """GET with an ordered list of (key, value) pairs (allows repeats)."""
    return server.request(ep + "?" + urllib.parse.urlencode(pairs))


def ok(server, ep, pairs=()):
    r = q(server, ep, list(pairs))
    assert r.status == 200, (r.status, r.body)
    body = r.json()
    assert body["ok"] is True
    return body


# ---------- total ----------

def test_total_default(server, big):
    body = ok(server, big)
    assert body["total"] == 150
    assert isinstance(body["total"], int) and not isinstance(body["total"], bool)
    assert len(body["rows"]) == 100


def test_total_small_dataset(server, srt):
    body = ok(server, srt)
    assert body["total"] == 5
    assert body["columns"] == SORT_COLS
    assert body["rows"] == SORT_ROWS


def test_total_unaffected_by_pagination(server, big):
    body = ok(server, big, [("_size", "7"), ("_offset", "20")])
    assert body["total"] == 150
    assert len(body["rows"]) == 7


def test_total_hide(server, big):
    body = ok(server, big, [("_total", "hide")])
    assert "total" not in body
    assert len(body["rows"]) == 100


# ---------- pagination ----------

def test_size_limits_rows(server, big):
    body = ok(server, big, [("_size", "5")])
    assert body["rows"] == [[i, f"row{i}"] for i in range(1, 6)]


def test_size_one(server, big):
    body = ok(server, big, [("_size", "1")])
    assert body["rows"] == [[1, "row1"]]


def test_size_above_default(server, big):
    body = ok(server, big, [("_size", "120")])
    assert body["rows"] == [[i, f"row{i}"] for i in range(1, 121)]


def test_size_exceeds_available_returns_all(server, big):
    body = ok(server, big, [("_size", "1000")])
    assert body["rows"] == [[i, f"row{i}"] for i in range(1, 151)]
    assert body["total"] == 150


def test_offset_skips_rows(server, big):
    body = ok(server, big, [("_offset", "10")])
    assert body["rows"] == [[i, f"row{i}"] for i in range(11, 111)]


def test_offset_zero(server, big):
    body = ok(server, big, [("_offset", "0"), ("_size", "3")])
    assert body["rows"] == [[1, "row1"], [2, "row2"], [3, "row3"]]


def test_offset_and_size(server, big):
    body = ok(server, big, [("_size", "3"), ("_offset", "147")])
    assert body["rows"] == [[148, "row148"], [149, "row149"], [150, "row150"]]


def test_offset_near_end_returns_remaining(server, big):
    body = ok(server, big, [("_size", "10"), ("_offset", "145")])
    assert body["rows"] == [[i, f"row{i}"] for i in range(146, 151)]


def test_offset_beyond_end_returns_empty(server, big):
    body = ok(server, big, [("_offset", "500")])
    assert body["rows"] == []
    assert body["total"] == 150
    assert body["columns"] == ["n", "label"]


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5", "", " ", "1e2"])
def test_invalid_size_400(server, big, value):
    assert_error(q(server, big, [("_size", value)]), 400)


@pytest.mark.parametrize("value", ["-1", "abc", "1.5", "", " ", "-0.5"])
def test_invalid_offset_400(server, big, value):
    assert_error(q(server, big, [("_offset", value)]), 400)


# ---------- sorting ----------

def test_sort_ascending_numeric(server, srt):
    body = ok(server, srt, [("_sort", "score")])
    # stable: ids 2 and 4 tie on score 10 and keep source order
    assert [r[0] for r in body["rows"]] == [2, 4, 3, 1, 5]


def test_sort_ascending_text(server, srt):
    body = ok(server, srt, [("_sort", "name")])
    assert [r[1] for r in body["rows"]] == ["alpha", "bravo", "charlie", "delta", "echo"]


def test_sort_descending_text(server, srt):
    body = ok(server, srt, [("_sort_desc", "name")])
    assert [r[1] for r in body["rows"]] == ["echo", "delta", "charlie", "bravo", "alpha"]


def test_sort_descending_numeric(server, srt):
    body = ok(server, srt, [("_sort_desc", "id")])
    assert body["rows"] == list(reversed(SORT_ROWS))


def test_sort_is_stable(server, srt):
    body = ok(server, srt, [("_sort", "grp")])
    assert [r[0] for r in body["rows"]] == [2, 4, 1, 3, 5]


def test_sort_desc_is_stable(server, srt):
    body = ok(server, srt, [("_sort_desc", "grp")])
    assert [r[0] for r in body["rows"]] == [5, 1, 3, 2, 4]


def test_sort_desc_wins_over_sort(server, srt):
    body = ok(server, srt, [("_sort", "name"), ("_sort_desc", "id")])
    assert [r[0] for r in body["rows"]] == [5, 4, 3, 2, 1]
    body = ok(server, srt, [("_sort_desc", "id"), ("_sort", "name")])
    assert [r[0] for r in body["rows"]] == [5, 4, 3, 2, 1]


def test_sort_before_pagination(server, big):
    body = ok(server, big, [("_sort_desc", "n"), ("_size", "3"), ("_offset", "1")])
    assert body["rows"] == [[149, "row149"], [148, "row148"], [147, "row147"]]
    assert body["total"] == 150


def test_sort_does_not_mutate_dataset(server, srt):
    ok(server, srt, [("_sort_desc", "id")])
    body = ok(server, srt)
    assert body["rows"] == SORT_ROWS


@pytest.mark.parametrize("param", ["_sort", "_sort_desc"])
@pytest.mark.parametrize("value", ["", "nope", "ID"])
def test_sort_invalid_column_400(server, srt, param, value):
    assert_error(q(server, srt, [(param, value)]), 400)


# ---------- shape ----------

def test_shape_lists_explicit(server, srt):
    body = ok(server, srt, [("_shape", "lists")])
    assert body["rows"] == SORT_ROWS
    assert body["columns"] == SORT_COLS


def test_shape_objects(server, srt):
    body = ok(server, srt, [("_shape", "objects")])
    assert body["columns"] == SORT_COLS
    assert "rowid" not in body["columns"]
    expected = [
        # rowid is the 1-based source-file row number; the header is row 1.
        dict(zip(SORT_COLS, row), rowid=i) for i, row in enumerate(SORT_ROWS, start=2)
    ]
    assert body["rows"] == expected


def test_shape_objects_rowid_follows_source_after_sort(server, srt):
    body = ok(server, srt, [("_shape", "objects"), ("_sort", "name")])
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("alpha", 3), ("bravo", 5), ("charlie", 4), ("delta", 2), ("echo", 6),
    ]


def test_shape_objects_rowid_with_offset(server, big):
    body = ok(server, big, [("_shape", "objects"), ("_offset", "140"), ("_size", "2")])
    assert body["rows"] == [
        {"n": 141, "label": "row141", "rowid": 142},
        {"n": 142, "label": "row142", "rowid": 143},
    ]


def test_shape_objects_rowid_hide(server, srt):
    body = ok(server, srt, [("_shape", "objects"), ("_rowid", "hide")])
    assert body["rows"] == [dict(zip(SORT_COLS, row)) for row in SORT_ROWS]
    assert body["columns"] == SORT_COLS


def test_rowid_hide_with_lists(server, srt):
    body = ok(server, srt, [("_rowid", "hide")])
    assert body["rows"] == SORT_ROWS
    assert body["columns"] == SORT_COLS


def test_all_controls_combined(server, srt):
    body = ok(server, srt, [
        ("_shape", "objects"), ("_sort_desc", "score"), ("_size", "2"),
        ("_offset", "1"), ("_rowid", "hide"), ("_total", "hide"),
    ])
    assert "total" not in body
    assert body["rows"] == [
        {"id": 1, "name": "delta", "grp": "b", "score": 30},
        {"id": 3, "name": "charlie", "grp": "b", "score": 20},
    ]


@pytest.mark.parametrize("value", ["", "list", "object", "OBJECTS", "arrays"])
def test_invalid_shape_400(server, srt, value):
    assert_error(q(server, srt, [("_shape", value)]), 400)


@pytest.mark.parametrize("param", ["_rowid", "_total"])
@pytest.mark.parametrize("value", ["", "show", "HIDE", "1", "true"])
def test_invalid_toggle_400(server, srt, param, value):
    assert_error(q(server, srt, [(param, value)]), 400)


@pytest.mark.parametrize("pairs", [
    [("_size", "2"), ("_size", "2")],
    [("_size", "2"), ("_size", "3")],
    [("_offset", "0"), ("_offset", "1")],
    [("_shape", "lists"), ("_shape", "lists")],
    [("_shape", "objects"), ("_shape", "lists")],
    [("_sort", "id"), ("_sort", "id")],
    [("_sort_desc", "id"), ("_sort_desc", "name")],
    [("_rowid", "hide"), ("_rowid", "hide")],
    [("_total", "hide"), ("_total", "hide")],
])
def test_repeated_control_param_400(server, srt, pairs):
    assert_error(q(server, srt, pairs), 400)


def test_existing_fields_still_present_with_controls(server, srt):
    body = ok(server, srt, [("_size", "2"), ("_shape", "objects")])
    assert body["query_ms"] >= 0
    assert body["columns"] == SORT_COLS
