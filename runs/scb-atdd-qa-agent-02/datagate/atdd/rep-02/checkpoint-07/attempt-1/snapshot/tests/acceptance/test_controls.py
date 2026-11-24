"""Checkpoint 2: pagination, sorting and response controls on /datasets/<id>."""

import pytest

from test_datagate import assert_error, convert

# players.csv data rows in source order (rowid = 1-based source-file row
# number; the header line is row 1, so the first data row has rowid 2)
PLAYERS = [
    ["dave", "b", 10],
    ["alice", "a", 30],
    ["carol", "b", 20],
    ["bob", "a", 10],
    ["erin", "c", 30],
]
PLAYER_COLS = ["name", "team", "points"]


def endpoint_for(get, base, source):
    r = convert(get, base, source)
    assert r.status == 200, r.body
    return r.json()["endpoint"]


@pytest.fixture
def players(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/players.csv")


@pytest.fixture
def many(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/many.csv")


def query(get, url, qs=""):
    r = get(url + ("?" + qs if qs else ""))
    return r


def ok(get, url, qs=""):
    r = query(get, url, qs)
    assert r.status == 200, r.body
    p = r.json()
    assert p["ok"] is True
    return p


# ---------------------------------------------------------------- total

def test_total_default_present(get, players):
    p = ok(get, players)
    assert p["total"] == 5
    assert isinstance(p["total"], int) and not isinstance(p["total"], bool)
    assert p["rows"] == PLAYERS
    assert p["columns"] == PLAYER_COLS


def test_total_is_pre_pagination_count(get, many):
    p = ok(get, many)
    assert p["total"] == 250
    assert len(p["rows"]) == 100
    p = ok(get, many, "_size=5&_offset=10")
    assert p["total"] == 250


def test_total_hide(get, players):
    p = ok(get, players, "_total=hide")
    assert "total" not in p
    assert p["rows"] == PLAYERS


# ---------------------------------------------------------------- pagination

def test_size_limits_rows(get, many):
    p = ok(get, many, "_size=3")
    assert p["rows"] == [[1, "row1"], [2, "row2"], [3, "row3"]]


def test_size_larger_than_default(get, many):
    p = ok(get, many, "_size=200")
    assert p["rows"] == [[i, f"row{i}"] for i in range(1, 201)]


def test_size_exceeding_rows_returns_all(get, players):
    p = ok(get, players, "_size=1000")
    assert p["rows"] == PLAYERS
    assert p["total"] == 5


def test_offset_skips_rows(get, many):
    p = ok(get, many, "_offset=245")
    assert p["rows"] == [[i, f"row{i}"] for i in range(246, 251)]


def test_offset_with_default_size(get, many):
    p = ok(get, many, "_offset=10")
    assert p["rows"] == [[i, f"row{i}"] for i in range(11, 111)]


def test_size_and_offset(get, many):
    p = ok(get, many, "_size=4&_offset=7")
    assert p["rows"] == [[i, f"row{i}"] for i in range(8, 12)]


def test_offset_zero(get, players):
    p = ok(get, players, "_offset=0")
    assert p["rows"] == PLAYERS


def test_offset_beyond_end_is_empty(get, players):
    p = ok(get, players, "_offset=50")
    assert p["rows"] == []
    assert p["total"] == 5


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "", "1.5", "2x"])
def test_invalid_size(get, players, bad):
    assert_error(query(get, players, f"_size={bad}"), 400)


@pytest.mark.parametrize("bad", ["-1", "abc", "", "1.5", "x3"])
def test_invalid_offset(get, players, bad):
    assert_error(query(get, players, f"_offset={bad}"), 400)


# ---------------------------------------------------------------- sorting

def test_sort_ascending_text(get, players):
    p = ok(get, players, "_sort=name")
    assert [r[0] for r in p["rows"]] == ["alice", "bob", "carol", "dave", "erin"]
    assert p["total"] == 5


def test_sort_descending_text(get, players):
    p = ok(get, players, "_sort_desc=name")
    assert [r[0] for r in p["rows"]] == ["erin", "dave", "carol", "bob", "alice"]


def test_sort_ascending_numeric_stable(get, players):
    p = ok(get, players, "_sort=points")
    assert p["rows"] == [
        ["dave", "b", 10],
        ["bob", "a", 10],
        ["carol", "b", 20],
        ["alice", "a", 30],
        ["erin", "c", 30],
    ]


def test_sort_descending_numeric_stable(get, players):
    p = ok(get, players, "_sort_desc=points")
    assert p["rows"] == [
        ["alice", "a", 30],
        ["erin", "c", 30],
        ["carol", "b", 20],
        ["dave", "b", 10],
        ["bob", "a", 10],
    ]


def test_sort_numeric_not_lexicographic(get, many):
    p = ok(get, many, "_sort_desc=idx&_size=3")
    assert p["rows"] == [[250, "row250"], [249, "row249"], [248, "row248"]]


def test_sort_desc_wins_over_sort(get, players):
    p = ok(get, players, "_sort=name&_sort_desc=points")
    assert [r[0] for r in p["rows"]] == ["alice", "erin", "carol", "dave", "bob"]
    p = ok(get, players, "_sort_desc=points&_sort=name")
    assert [r[0] for r in p["rows"]] == ["alice", "erin", "carol", "dave", "bob"]


def test_sort_applied_before_pagination(get, players):
    p = ok(get, players, "_sort=name&_size=2&_offset=1")
    assert p["rows"] == [["bob", "a", 10], ["carol", "b", 20]]
    assert p["total"] == 5


def test_sort_does_not_mutate_dataset(get, players):
    ok(get, players, "_sort_desc=name")
    p = ok(get, players)
    assert p["rows"] == PLAYERS


@pytest.mark.parametrize("qs", [
    "_sort=", "_sort_desc=", "_sort=nope", "_sort_desc=nope",
    "_sort=NAME", "_sort=name&_sort_desc=nope",
])
def test_sort_invalid(get, players, qs):
    assert_error(query(get, players, qs), 400)


# ---------------------------------------------------------------- shape

def test_shape_lists_explicit(get, players):
    p = ok(get, players, "_shape=lists")
    assert p["rows"] == PLAYERS
    assert p["columns"] == PLAYER_COLS


def test_shape_objects_with_rowid(get, players):
    p = ok(get, players, "_shape=objects")
    assert p["columns"] == PLAYER_COLS
    assert "rowid" not in p["columns"]
    assert p["rows"] == [
        {"rowid": i + 2, "name": r[0], "team": r[1], "points": r[2]}
        for i, r in enumerate(PLAYERS)
    ]
    assert p["total"] == 5


def test_shape_objects_rowid_follows_source_after_sort(get, players):
    p = ok(get, players, "_shape=objects&_sort=name&_size=2")
    assert p["rows"] == [
        {"rowid": 3, "name": "alice", "team": "a", "points": 30},
        {"rowid": 5, "name": "bob", "team": "a", "points": 10},
    ]


def test_shape_objects_rowid_with_offset(get, many):
    p = ok(get, many, "_shape=objects&_offset=100&_size=2")
    assert p["rows"] == [
        {"rowid": 102, "idx": 101, "label": "row101"},
        {"rowid": 103, "idx": 102, "label": "row102"},
    ]


def test_shape_objects_rowid_hide(get, players):
    p = ok(get, players, "_shape=objects&_rowid=hide")
    assert p["rows"] == [
        {"name": r[0], "team": r[1], "points": r[2]} for r in PLAYERS
    ]
    assert p["columns"] == PLAYER_COLS


def test_rowid_hide_with_lists_is_valid(get, players):
    p = ok(get, players, "_rowid=hide")
    assert p["rows"] == PLAYERS


def test_both_hides(get, players):
    p = ok(get, players, "_shape=objects&_rowid=hide&_total=hide&_size=1")
    assert "total" not in p
    assert p["rows"] == [{"name": "dave", "team": "b", "points": 10}]


@pytest.mark.parametrize("bad", ["", "arrays", "object", "LISTS", "dict"])
def test_invalid_shape(get, players, bad):
    assert_error(query(get, players, f"_shape={bad}"), 400)


@pytest.mark.parametrize("qs", [
    "_rowid=", "_rowid=show", "_rowid=1", "_rowid=HIDE",
    "_total=", "_total=show", "_total=0", "_total=Hide",
])
def test_invalid_toggle_values(get, players, qs):
    assert_error(query(get, players, qs), 400)


@pytest.mark.parametrize("qs", [
    "_size=2&_size=2",
    "_size=2&_size=3",
    "_offset=0&_offset=1",
    "_shape=lists&_shape=lists",
    "_shape=lists&_shape=objects",
    "_sort=name&_sort=name",
    "_sort_desc=name&_sort_desc=team",
    "_rowid=hide&_rowid=hide",
    "_total=hide&_total=hide",
])
def test_repeated_control_parameter(get, players, qs):
    assert_error(query(get, players, qs), 400)


def test_combined_controls(get, players):
    p = ok(get, players, "_sort_desc=points&_offset=1&_size=3&_shape=objects")
    assert p["total"] == 5
    assert p["rows"] == [
        {"rowid": 6, "name": "erin", "team": "c", "points": 30},
        {"rowid": 4, "name": "carol", "team": "b", "points": 20},
        {"rowid": 2, "name": "dave", "team": "b", "points": 10},
    ]


def test_unknown_dataset_still_404_with_controls(datagate, get):
    assert_error(get(datagate + "/datasets/doesnotexist?_size=5"), 404)
