"""Checkpoint 3: column-level filtering on GET /datasets/<id>.

Filters take the form ``<column>__<comparator>=<value>``.
"""

import urllib.parse

import pytest

from test_controls import endpoint_for, ok, query
from test_datagate import assert_error

# inventory.csv data rows; rowid = source-file row number (header is row 1)
INV_COLS = ["item", "price", "tag", "Tag"]
INV = {
    2: ["Widget", 5, "blue", "X"],
    3: ["gadget", 12.5, "Blue", "Y"],
    4: ["Gizmo", "n/a", "red", "X"],
    5: ["widget pro", 20, "blue", "Z"],
    6: ["Doohickey", "", "green", "Y"],
    7: ["Thing", -3, "blue", "X"],
}

PLAYERS = [
    ["dave", "b", 10],
    ["alice", "a", 30],
    ["carol", "b", 20],
    ["bob", "a", 10],
    ["erin", "c", 30],
]


@pytest.fixture
def inv(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/inventory.csv")


@pytest.fixture
def players(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/players.csv")


@pytest.fixture
def many(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/many.csv")


def qs(*pairs):
    return urllib.parse.urlencode(list(pairs))


def rows_for(*rowids):
    return [INV[i] for i in rowids]


# ---------------------------------------------------------------- exact

def test_exact_match(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue")))
    assert p["rows"] == rows_for(2, 5, 7)
    assert p["total"] == 3
    assert p["columns"] == INV_COLS


def test_exact_is_case_sensitive(get, inv):
    p = ok(get, inv, qs(("tag__exact", "Blue")))
    assert p["rows"] == rows_for(3)
    assert p["total"] == 1


def test_exact_is_not_substring(get, inv):
    p = ok(get, inv, qs(("item__exact", "widget")))
    assert p["rows"] == []
    assert p["total"] == 0


def test_exact_no_match_returns_empty(get, inv):
    p = ok(get, inv, qs(("item__exact", "nothing")))
    assert p["ok"] is True
    assert p["rows"] == []
    assert p["total"] == 0
    assert p["columns"] == INV_COLS


def test_exact_value_with_space(get, inv):
    p = ok(get, inv, qs(("item__exact", "widget pro")))
    assert p["rows"] == rows_for(5)


def test_exact_on_integer_column_string_equality(get, players):
    p = ok(get, players, qs(("points", "x"), ("points__exact", "30")))
    assert p["rows"] == [PLAYERS[1], PLAYERS[4]]
    assert p["total"] == 2


# ---------------------------------------------------------------- contains

def test_contains_substring(get, inv):
    p = ok(get, inv, qs(("item__contains", "dget")))
    assert p["rows"] == rows_for(2, 3, 5)
    assert p["total"] == 3


def test_contains_is_case_sensitive(get, inv):
    p = ok(get, inv, qs(("item__contains", "Wid")))
    assert p["rows"] == rows_for(2)
    p = ok(get, inv, qs(("item__contains", "wid")))
    assert p["rows"] == rows_for(5)


def test_contains_no_match(get, inv):
    p = ok(get, inv, qs(("item__contains", "zzz")))
    assert p["rows"] == []
    assert p["total"] == 0


# ---------------------------------------------------------------- numeric

def test_less_strict(get, players):
    p = ok(get, players, qs(("points__less", "20")))
    assert p["rows"] == [PLAYERS[0], PLAYERS[3]]
    assert p["total"] == 2


def test_greater_strict(get, players):
    p = ok(get, players, qs(("points__greater", "20")))
    assert p["rows"] == [PLAYERS[1], PLAYERS[4]]
    assert p["total"] == 2


def test_numeric_compare_with_decimal_filter(get, players):
    p = ok(get, players, qs(("points__greater", "19.5")))
    assert p["rows"] == [PLAYERS[1], PLAYERS[2], PLAYERS[4]]


def test_numeric_is_not_lexicographic(get, inv):
    # lexicographically "5" > "20", numerically it is not
    p = ok(get, inv, qs(("price__greater", "9")))
    assert p["rows"] == rows_for(3, 5)


def test_numeric_skips_non_numeric_stored_values(get, inv):
    p = ok(get, inv, qs(("price__less", "1000")))
    assert p["rows"] == rows_for(2, 3, 5, 7)
    assert p["total"] == 4
    p = ok(get, inv, qs(("price__greater", "-1000")))
    assert p["rows"] == rows_for(2, 3, 5, 7)
    assert p["total"] == 4


def test_numeric_negative_filter_value(get, inv):
    p = ok(get, inv, qs(("price__less", "0")))
    assert p["rows"] == rows_for(7)


def test_numeric_on_text_column_matches_nothing(get, inv):
    p = ok(get, inv, qs(("item__less", "100")))
    assert p["rows"] == []
    assert p["total"] == 0


@pytest.mark.parametrize("comp", ["less", "greater"])
@pytest.mark.parametrize("value", ["abc", "", "ten", "1,5"])
def test_numeric_non_numeric_filter_value_400(get, inv, comp, value):
    r = query(get, inv, qs((f"price__{comp}", value)))
    assert_error(r, 400)


# ---------------------------------------------------------------- combining

def test_multiple_filters_are_anded(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue"), ("price__greater", "0")))
    assert p["rows"] == rows_for(2, 5)
    assert p["total"] == 2


def test_two_filters_same_column_different_comparators(get, inv):
    p = ok(get, inv, qs(("price__greater", "0"), ("price__less", "15")))
    assert p["rows"] == rows_for(2, 3)
    assert p["total"] == 2


def test_three_filters(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue"), ("Tag__exact", "X"),
                        ("price__less", "0")))
    assert p["rows"] == rows_for(7)


def test_column_match_is_case_sensitive(get, inv):
    p = ok(get, inv, qs(("Tag__exact", "X")))
    assert p["rows"] == rows_for(2, 4, 7)
    p = ok(get, inv, qs(("tag__exact", "X")))
    assert p["rows"] == []


# ---------------------------------------------------------------- with controls

def test_filter_then_sort(get, players):
    p = ok(get, players, qs(("team__exact", "b"), ("_sort_desc", "points")))
    assert p["rows"] == [PLAYERS[2], PLAYERS[0]]
    assert p["total"] == 2


def test_filter_then_sort_asc(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue"), ("_sort", "price")))
    assert p["rows"] == rows_for(7, 2, 5)


def test_pagination_on_filtered_results(get, many):
    # idx > 200 -> 201..250 (50 rows)
    p = ok(get, many, qs(("idx__greater", "200"), ("_size", "5"),
                         ("_offset", "10")))
    assert p["rows"] == [[i, f"row{i}"] for i in range(211, 216)]
    assert p["total"] == 50


def test_pagination_on_filtered_sorted_results(get, many):
    p = ok(get, many, qs(("idx__less", "11"), ("_sort_desc", "idx"),
                         ("_size", "3"), ("_offset", "2")))
    assert p["rows"] == [[8, "row8"], [7, "row7"], [6, "row6"]]
    assert p["total"] == 10


def test_total_counts_filtered_rows_default_page(get, many):
    p = ok(get, many, qs(("label__contains", "row1")))
    # row1, row10-19, row100-199 = 1 + 10 + 100
    assert p["total"] == 111
    assert len(p["rows"]) == 100


def test_offset_beyond_filtered_rows(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue"), ("_offset", "3")))
    assert p["rows"] == []
    assert p["total"] == 3


def test_filter_with_total_hide(get, inv):
    p = ok(get, inv, qs(("tag__exact", "red"), ("_total", "hide")))
    assert "total" not in p
    assert p["rows"] == rows_for(4)


def test_filter_objects_shape_keeps_source_rowid(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue"), ("_shape", "objects")))
    expected = [
        {"rowid": rid, **dict(zip(INV_COLS, INV[rid]))} for rid in (2, 5, 7)
    ]
    assert p["rows"] == expected
    assert p["total"] == 3


def test_filter_objects_shape_rowid_hide(get, inv):
    p = ok(get, inv, qs(("item__exact", "Gizmo"), ("_shape", "objects"),
                        ("_rowid", "hide")))
    assert p["rows"] == [dict(zip(INV_COLS, INV[4]))]


def test_filter_response_has_query_ms(get, inv):
    p = ok(get, inv, qs(("tag__exact", "blue")))
    assert isinstance(p["query_ms"], (int, float))
    assert p["query_ms"] >= 0


# ---------------------------------------------------------------- ignored params

def test_plain_param_is_not_a_filter(get, inv):
    p = ok(get, inv, qs(("tag", "red")))
    assert p["rows"] == rows_for(2, 3, 4, 5, 6, 7)
    assert p["total"] == 6


def test_plain_unknown_param_ignored(get, inv):
    p = ok(get, inv, qs(("foo", "bar"), ("tag__exact", "red")))
    assert p["rows"] == rows_for(4)


def test_plain_param_repeated_ignored(get, inv):
    p = ok(get, inv, qs(("foo", "1"), ("foo", "2")))
    assert p["total"] == 6


def test_no_filters_returns_all(get, inv):
    p = ok(get, inv)
    assert p["rows"] == rows_for(2, 3, 4, 5, 6, 7)
    assert p["total"] == 6


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("comp", ["equals", "EXACT", "Contains", "lt", "gte",
                                  "less_than", ""])
def test_invalid_comparator_400(get, inv, comp):
    r = query(get, inv, qs((f"tag__{comp}", "blue")))
    assert_error(r, 400)


def test_unknown_filter_column_400(get, inv):
    r = query(get, inv, qs(("color__exact", "blue")))
    assert_error(r, 400)


def test_unknown_filter_column_case_mismatch_400(get, inv):
    r = query(get, inv, qs(("ITEM__exact", "Widget")))
    assert_error(r, 400)


def test_unknown_filter_column_numeric_400(get, inv):
    r = query(get, inv, qs(("cost__less", "5")))
    assert_error(r, 400)


def test_duplicate_filter_key_400(get, inv):
    r = query(get, inv, qs(("tag__exact", "blue"), ("tag__exact", "red")))
    assert_error(r, 400)


def test_duplicate_filter_key_same_value_400(get, inv):
    r = query(get, inv, qs(("tag__exact", "blue"), ("tag__exact", "blue")))
    assert_error(r, 400)


def test_duplicate_numeric_filter_key_400(get, inv):
    r = query(get, inv, qs(("price__less", "10"), ("price__less", "20")))
    assert_error(r, 400)


def test_error_with_other_valid_filters_still_400(get, inv):
    r = query(get, inv, qs(("tag__exact", "blue"), ("price__greater", "x")))
    assert_error(r, 400)


def test_error_response_is_json(get, inv):
    r = query(get, inv, qs(("tag__bogus", "blue")))
    assert r.status == 400
    assert r.headers.get("Content-Type", "").startswith("application/json")
    assert r.json() == {"ok": False, "error": r.json()["error"]}


def test_filter_on_unknown_dataset_404(get, datagate):
    r = get(datagate + "/datasets/doesnotexist?" + qs(("tag__exact", "blue")))
    assert_error(r, 404)
