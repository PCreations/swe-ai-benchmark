"""Acceptance tests for checkpoint 3: column-level filtering.

filter.csv (rowid = 1-based source-file row number, header is row 1):
  2 Dave,30,Paris,red
  3 Bob,9,Lyon,Blue
  4 Eve,20,Nice,blue
  5 Alice,20.5,Lyon,green
  6 Carl,-3,Paris,
  7 Bobby,n/a,Lyon,blue
"""

import urllib.parse

import pytest

from conftest import http_get
from test_datagate import assert_error, ingest

ALL_NAMES = ["Dave", "Bob", "Eve", "Alice", "Carl", "Bobby"]


@pytest.fixture
def ds(datagate, source_base):
    return ingest(datagate, f"{source_base}/filter.csv")


def query(datagate, endpoint, params):
    qs = urllib.parse.urlencode(params)
    return http_get(datagate.base + endpoint + (f"?{qs}" if qs else ""))


def ok(datagate, endpoint, params):
    resp = query(datagate, endpoint, params)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    return body


def names(body):
    return [r[0] for r in body["rows"]]


# --------------------------------------------------------------------------
# Comparators
# --------------------------------------------------------------------------

def test_exact_matches_rows(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "Lyon")])
    assert names(body) == ["Bob", "Alice", "Bobby"]
    assert body["total"] == 3
    assert body["columns"] == ["name", "score", "city", "tag"]


def test_exact_returns_full_rows(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "Nice")])
    assert body["rows"] == [["Eve", 20, "Nice", "blue"]]


def test_exact_is_case_sensitive(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "lyon")])
    assert body["rows"] == []
    assert body["total"] == 0
    body = ok(datagate, ds, [("tag__exact", "blue")])
    assert names(body) == ["Eve", "Bobby"]


def test_exact_is_not_substring(datagate, ds):
    body = ok(datagate, ds, [("name__exact", "Bob")])
    assert names(body) == ["Bob"]


def test_exact_on_numeric_column(datagate, ds):
    body = ok(datagate, ds, [("score__exact", "30")])
    assert names(body) == ["Dave"]


def test_exact_empty_value(datagate, ds):
    body = ok(datagate, ds, [("tag__exact", "")])
    assert names(body) == ["Carl"]


def test_contains_substring(datagate, ds):
    body = ok(datagate, ds, [("name__contains", "Bob")])
    assert names(body) == ["Bob", "Bobby"]
    body = ok(datagate, ds, [("name__contains", "ar")])
    assert names(body) == ["Carl"]


def test_contains_is_case_sensitive(datagate, ds):
    body = ok(datagate, ds, [("name__contains", "bob")])
    assert body["rows"] == []
    assert body["total"] == 0
    body = ok(datagate, ds, [("tag__contains", "lu")])
    assert names(body) == ["Bob", "Eve", "Bobby"]
    body = ok(datagate, ds, [("tag__contains", "Bl")])
    assert names(body) == ["Bob"]


def test_less_is_strict_numeric(datagate, ds):
    body = ok(datagate, ds, [("score__less", "20")])
    assert names(body) == ["Bob", "Carl"]
    assert body["total"] == 2


def test_greater_is_strict_numeric(datagate, ds):
    body = ok(datagate, ds, [("score__greater", "20")])
    assert names(body) == ["Dave", "Alice"]


def test_numeric_decimal_and_negative_targets(datagate, ds):
    body = ok(datagate, ds, [("score__greater", "20.25")])
    assert names(body) == ["Dave", "Alice"]
    body = ok(datagate, ds, [("score__less", "-3")])
    assert body["rows"] == []
    body = ok(datagate, ds, [("score__greater", "-3.5")])
    assert names(body) == ["Dave", "Bob", "Eve", "Alice", "Carl"]


def test_numeric_comparison_is_not_lexicographic(datagate, ds):
    # "9" > "30" as text, but 9 < 30 numerically.
    body = ok(datagate, ds, [("score__less", "10")])
    assert names(body) == ["Bob", "Carl"]


def test_non_numeric_stored_values_never_match(datagate, ds):
    body = ok(datagate, ds, [("name__less", "5")])
    assert body["rows"] == []
    assert body["total"] == 0
    body = ok(datagate, ds, [("name__greater", "-1000")])
    assert body["rows"] == []


# --------------------------------------------------------------------------
# Combination with other controls
# --------------------------------------------------------------------------

def test_multiple_filters_are_anded(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "Lyon"), ("score__greater", "10")])
    assert names(body) == ["Alice"]
    assert body["total"] == 1


def test_range_on_same_column_with_different_comparators(datagate, ds):
    body = ok(datagate, ds, [("score__greater", "5"), ("score__less", "25")])
    assert names(body) == ["Bob", "Eve", "Alice"]


def test_filter_then_sort(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "Paris"), ("_sort", "score")])
    assert names(body) == ["Carl", "Dave"]
    body = ok(datagate, ds, [("city__exact", "Lyon"), ("_sort_desc", "name")])
    assert names(body) == ["Bobby", "Bob", "Alice"]


def test_pagination_on_filtered_sorted_rows(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "Lyon"), ("_sort", "name"),
                             ("_size", "1"), ("_offset", "1")])
    assert names(body) == ["Bob"]
    assert body["total"] == 3


def test_total_counts_filtered_rows_before_pagination(datagate, ds):
    body = ok(datagate, ds, [("tag__contains", "e"), ("_size", "2")])
    # red, Blue, blue, green, blue -> Dave, Bob, Eve, Alice, Bobby
    assert body["total"] == 5
    assert names(body) == ["Dave", "Bob"]


def test_filtered_objects_keep_rowid(datagate, ds):
    body = ok(datagate, ds, [("city__exact", "Paris"), ("_shape", "objects")])
    assert [(r["rowid"], r["name"]) for r in body["rows"]] == [(2, "Dave"), (6, "Carl")]


def test_no_filter_returns_all(datagate, ds):
    body = ok(datagate, ds, [])
    assert names(body) == ALL_NAMES
    assert body["total"] == 6


def test_plain_params_are_ignored(datagate, ds):
    body = ok(datagate, ds, [("foo", "bar"), ("city", "Lyon")])
    assert names(body) == ALL_NAMES
    assert body["total"] == 6


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["abc", "", "1,5", "ten"])
def test_numeric_comparator_requires_numeric_target(datagate, ds, value):
    assert_error(query(datagate, ds, [("score__less", value)]), 400)
    assert_error(query(datagate, ds, [("score__greater", value)]), 400)


@pytest.mark.parametrize("key", ["name__like", "name__EXACT", "name__eq", "name__"])
def test_invalid_comparator(datagate, ds, key):
    assert_error(query(datagate, ds, [(key, "Bob")]), 400)


@pytest.mark.parametrize("key", ["nope__exact", "Name__exact", "CITY__contains"])
def test_unknown_filter_column(datagate, ds, key):
    assert_error(query(datagate, ds, [(key, "x")]), 400)


def test_duplicate_filter_key(datagate, ds):
    resp = query(datagate, ds, [("name__exact", "Bob"), ("name__exact", "Eve")])
    assert_error(resp, 400)
    resp = query(datagate, ds, [("score__less", "10"), ("score__less", "10")])
    assert_error(resp, 400)


def test_filter_error_on_unknown_dataset_still_404(datagate):
    resp = query(datagate, "/datasets/doesnotexist000", [("name__exact", "x")])
    assert_error(resp, 404)
