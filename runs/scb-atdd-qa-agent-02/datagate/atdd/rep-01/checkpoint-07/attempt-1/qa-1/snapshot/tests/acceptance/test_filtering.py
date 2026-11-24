"""Acceptance tests: column-level filtering on GET /datasets/<id>."""
import pytest

COLUMNS = ["name", "score", "city", "tag"]
# (rowid, row) in source order; header is row 1.
ROWS = {
    "carol": (2, ["carol", 20, "Oslo", "red"]),
    "alice": (3, ["alice", 10, "Bergen", "Blue"]),
    "dave": (4, ["dave", "n/a", "Oslo", "blue"]),
    "bob": (5, ["bob", 30, "Bergen", "green"]),
    "eve": (6, ["eve", 20, "Trondheim", "red"]),
    "frank": (7, ["frank", 2.5, "oslo", ""]),
    "gina": (8, ["gina", -5, "Bergen", "dark blue"]),
}
ORDER = ["carol", "alice", "dave", "bob", "eve", "frank", "gina"]


def rows_for(*names):
    return [ROWS[n][1] for n in names]


def assert_error(status, body, expected_status=400):
    assert status == expected_status, body
    assert isinstance(body, dict), body
    assert body.get("ok") is False
    assert isinstance(body.get("error"), str) and body["error"]


@pytest.fixture
def ds(client, csv_base):
    status, _, body = client.convert(csv_base + "/filterable.csv")
    assert status == 200, body
    return body["endpoint"]


def ok(client, endpoint, params):
    status, _, body = client.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


def names(body):
    return [r[0] for r in body["rows"]]


# ---------------------------------------------------------------- baseline

def test_unfiltered_baseline(client, ds):
    body = ok(client, ds, None)
    assert body["columns"] == COLUMNS
    assert body["rows"] == rows_for(*ORDER)
    assert body["total"] == 7


# ---------------------------------------------------------------- exact

def test_exact_is_case_sensitive(client, ds):
    body = ok(client, ds, {"city__exact": "Oslo"})
    assert body["rows"] == rows_for("carol", "dave")
    assert body["total"] == 2


def test_exact_lowercase_value(client, ds):
    body = ok(client, ds, {"city__exact": "oslo"})
    assert body["rows"] == rows_for("frank")
    assert body["total"] == 1


def test_exact_is_full_equality_not_substring(client, ds):
    body = ok(client, ds, {"tag__exact": "blue"})
    assert body["rows"] == rows_for("dave")


def test_exact_on_numeric_column(client, ds):
    body = ok(client, ds, {"score__exact": "20"})
    assert body["rows"] == rows_for("carol", "eve")
    assert body["total"] == 2


def test_exact_on_non_numeric_stored_value(client, ds):
    body = ok(client, ds, {"score__exact": "n/a"})
    assert body["rows"] == rows_for("dave")


def test_exact_no_match(client, ds):
    body = ok(client, ds, {"name__exact": "zoe"})
    assert body["rows"] == []
    assert body["total"] == 0
    assert body["columns"] == COLUMNS


# ---------------------------------------------------------------- contains

def test_contains_is_case_sensitive_substring(client, ds):
    body = ok(client, ds, {"tag__contains": "blue"})
    assert body["rows"] == rows_for("dave", "gina")
    assert body["total"] == 2


def test_contains_uppercase(client, ds):
    body = ok(client, ds, {"tag__contains": "Blu"})
    assert body["rows"] == rows_for("alice")


def test_contains_middle_substring(client, ds):
    body = ok(client, ds, {"city__contains": "erg"})
    assert body["rows"] == rows_for("alice", "bob", "gina")


def test_contains_no_match(client, ds):
    body = ok(client, ds, {"name__contains": "Z"})
    assert body["rows"] == []
    assert body["total"] == 0


# ---------------------------------------------------------------- less / greater

def test_less_numeric(client, ds):
    body = ok(client, ds, {"score__less": "20"})
    assert body["rows"] == rows_for("alice", "frank", "gina")
    assert body["total"] == 3


def test_less_is_strict(client, ds):
    body = ok(client, ds, {"score__less": "-5"})
    assert body["rows"] == []
    assert body["total"] == 0


def test_greater_numeric(client, ds):
    body = ok(client, ds, {"score__greater": "10"})
    assert body["rows"] == rows_for("carol", "bob", "eve")
    assert body["total"] == 3


def test_greater_decimal_value_is_strict(client, ds):
    body = ok(client, ds, {"score__greater": "2.5"})
    assert body["rows"] == rows_for("carol", "alice", "bob", "eve")


def test_greater_negative_value_skips_non_numeric_rows(client, ds):
    body = ok(client, ds, {"score__greater": "-10"})
    assert body["rows"] == rows_for("carol", "alice", "bob", "eve", "frank", "gina")
    assert body["total"] == 6


def test_less_accepts_float_syntax(client, ds):
    body = ok(client, ds, {"score__less": "1e1"})
    assert body["rows"] == rows_for("frank", "gina")


def test_numeric_comparator_on_text_column_matches_nothing(client, ds):
    body = ok(client, ds, {"name__less": "100"})
    assert body["rows"] == []
    assert body["total"] == 0


def test_less_non_numeric_value_is_400(client, ds):
    status, _, body = client.get(ds, {"score__less": "abc"})
    assert_error(status, body)


def test_greater_non_numeric_value_is_400(client, ds):
    status, _, body = client.get(ds, {"score__greater": "ten"})
    assert_error(status, body)


def test_greater_empty_value_is_400(client, ds):
    status, _, body = client.get(ds, {"score__greater": ""})
    assert_error(status, body)


def test_non_numeric_value_is_400_even_on_text_column(client, ds):
    status, _, body = client.get(ds, {"name__less": "abc"})
    assert_error(status, body)


# ---------------------------------------------------------------- combination

def test_multiple_filters_are_anded(client, ds):
    body = ok(client, ds, {"city__exact": "Oslo", "score__greater": "0"})
    assert body["rows"] == rows_for("carol")
    assert body["total"] == 1


def test_range_on_same_column_with_different_comparators(client, ds):
    body = ok(client, ds, [("score__greater", "5"), ("score__less", "25")])
    assert body["rows"] == rows_for("carol", "alice", "eve")
    assert body["total"] == 3


def test_three_filters_anded(client, ds):
    body = ok(client, ds, [("tag__contains", "e"), ("city__contains", "e"),
                           ("score__less", "100")])
    assert body["rows"] == rows_for("alice", "bob", "eve", "gina")


# ---------------------------------------------------------------- errors

def test_duplicate_filter_key_is_400(client, ds):
    status, _, body = client.get(ds, [("city__exact", "Oslo"),
                                      ("city__exact", "Bergen")])
    assert_error(status, body)


def test_duplicate_filter_key_same_value_is_400(client, ds):
    status, _, body = client.get(ds, [("score__less", "20"),
                                      ("score__less", "20")])
    assert_error(status, body)


@pytest.mark.parametrize("comparator", ["startswith", "EXACT", "eq", "lt", "Contains", ""])
def test_invalid_comparator_is_400(client, ds, comparator):
    status, _, body = client.get(ds, {"city__" + comparator: "Oslo"})
    assert_error(status, body)


def test_unknown_filter_column_is_400(client, ds):
    status, _, body = client.get(ds, {"country__exact": "Norway"})
    assert_error(status, body)


def test_filter_column_match_is_case_sensitive(client, ds):
    status, _, body = client.get(ds, {"City__exact": "Oslo"})
    assert_error(status, body)


def test_unknown_column_with_numeric_comparator_is_400(client, ds):
    status, _, body = client.get(ds, {"height__greater": "1"})
    assert_error(status, body)


def test_one_bad_filter_among_good_ones_is_400(client, ds):
    status, _, body = client.get(ds, [("city__exact", "Oslo"),
                                      ("nope__contains", "x")])
    assert_error(status, body)


# ---------------------------------------------------------------- ignored params

def test_params_without_double_underscore_are_ignored(client, ds):
    body = ok(client, ds, {"city": "Oslo", "foo": "bar"})
    assert body["rows"] == rows_for(*ORDER)
    assert body["total"] == 7


def test_param_without_double_underscore_ignored_alongside_filter(client, ds):
    body = ok(client, ds, {"name": "nobody", "city__exact": "Bergen"})
    assert body["rows"] == rows_for("alice", "bob", "gina")


def test_underscore_params_are_not_filters(client, ds):
    body = ok(client, ds, {"_city__exact": "nothing"})
    assert body["rows"] == rows_for(*ORDER)
    assert body["total"] == 7


# ---------------------------------------------------------------- with sorting

def test_filter_then_sort_ascending(client, ds):
    body = ok(client, ds, {"city__exact": "Bergen", "_sort": "score"})
    assert body["rows"] == rows_for("gina", "alice", "bob")
    assert body["total"] == 3


def test_filter_then_sort_descending(client, ds):
    body = ok(client, ds, {"score__greater": "0", "_sort_desc": "score"})
    assert names(body) == ["bob", "carol", "eve", "alice", "frank"]


def test_filter_then_sort_by_text(client, ds):
    body = ok(client, ds, {"tag__contains": "e", "_sort": "name"})
    assert names(body) == ["alice", "bob", "carol", "dave", "eve", "gina"]


# ---------------------------------------------------------------- pagination

def test_pagination_on_filtered_results(client, ds):
    body = ok(client, ds, {"tag__contains": "e", "_size": "2", "_offset": "1"})
    assert body["rows"] == rows_for("alice", "dave")
    assert body["total"] == 6


def test_pagination_on_filtered_and_sorted_results(client, ds):
    body = ok(client, ds, {"score__greater": "0", "_sort": "score",
                           "_size": "2", "_offset": "1"})
    assert names(body) == ["alice", "carol"]
    assert body["total"] == 5


def test_offset_past_filtered_rows(client, ds):
    body = ok(client, ds, {"city__exact": "Oslo", "_offset": "5"})
    assert body["rows"] == []
    assert body["total"] == 2


def test_total_hide_with_filter(client, ds):
    body = ok(client, ds, {"city__exact": "Oslo", "_total": "hide"})
    assert body["rows"] == rows_for("carol", "dave")
    assert "total" not in body


# ---------------------------------------------------------------- shapes

def test_objects_shape_keeps_source_rowids(client, ds):
    body = ok(client, ds, {"city__exact": "Bergen", "_shape": "objects"})
    expected = []
    for n in ("alice", "bob", "gina"):
        rowid, row = ROWS[n]
        obj = {"rowid": rowid}
        obj.update(zip(COLUMNS, row))
        expected.append(obj)
    assert body["rows"] == expected
    assert body["total"] == 3


def test_filter_response_has_standard_fields(client, ds):
    body = ok(client, ds, {"name__exact": "eve"})
    assert body["columns"] == COLUMNS
    assert body["rows"] == rows_for("eve")
    assert isinstance(body["query_ms"], (int, float))
