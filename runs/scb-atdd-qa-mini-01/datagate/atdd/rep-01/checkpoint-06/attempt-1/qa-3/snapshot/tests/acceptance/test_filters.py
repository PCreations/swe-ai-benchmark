"""Acceptance tests: column-level filtering on /datasets/<id> (<column>__<comparator>=<value>)."""
import pytest

from test_controls import endpoint, q, ok
from test_datagate import assert_error

COLS = ["id", "name", "city", "unit_price", "code"]


@pytest.fixture
def flt(server, file_server):
    return endpoint(server, f"{file_server}/filterme.csv")


def ids(body):
    return [row[0] for row in body["rows"]]


# ---------- exact ----------

def test_exact_match(server, flt):
    body = ok(server, flt, [("name__exact", "Alice")])
    assert body["columns"] == COLS
    assert ids(body) == [1]
    assert body["total"] == 1


def test_exact_case_sensitive(server, flt):
    assert ids(ok(server, flt, [("name__exact", "alice")])) == [2]
    assert ids(ok(server, flt, [("code__exact", "A1")])) == [1, 3]
    assert ids(ok(server, flt, [("code__exact", "a1")])) == [5]


def test_exact_no_substring(server, flt):
    assert ids(ok(server, flt, [("name__exact", "Bob")])) == [3]


def test_exact_no_match(server, flt):
    body = ok(server, flt, [("name__exact", "Zed")])
    assert body["rows"] == []
    assert body["total"] == 0


def test_exact_numeric_column(server, flt):
    assert ids(ok(server, flt, [("id__exact", "3")])) == [3]


# ---------- contains ----------

def test_contains(server, flt):
    assert ids(ok(server, flt, [("name__contains", "Bob")])) == [3, 4]


def test_contains_case_sensitive(server, flt):
    assert ids(ok(server, flt, [("city__contains", "Par")])) == [1, 4]
    assert ids(ok(server, flt, [("city__contains", "par")])) == [2]


# ---------- less / greater ----------

def test_less(server, flt):
    assert ids(ok(server, flt, [("unit_price__less", "15")])) == [1, 4]


def test_less_is_strict(server, flt):
    assert ids(ok(server, flt, [("unit_price__less", "10.5")])) == [4]


def test_greater(server, flt):
    assert ids(ok(server, flt, [("unit_price__greater", "10")])) == [1, 2, 6]


def test_greater_is_strict(server, flt):
    assert ids(ok(server, flt, [("unit_price__greater", "20")])) == [6]


def test_numeric_filter_float_value(server, flt):
    assert ids(ok(server, flt, [("unit_price__greater", "1e1")])) == [1, 2, 6]
    assert ids(ok(server, flt, [("unit_price__less", "-4.5")])) == [4]


def test_numeric_skips_non_numeric_stored(server, flt):
    # "abc" (id 3) and empty (id 5) never match numeric comparators.
    assert ids(ok(server, flt, [("unit_price__greater", "-1000000")])) == [1, 2, 4, 6]
    assert ids(ok(server, flt, [("unit_price__less", "1000000")])) == [1, 2, 4, 6]


def test_numeric_on_text_column_matches_nothing(server, flt):
    body = ok(server, flt, [("name__less", "5")])
    assert body["rows"] == []
    assert body["total"] == 0


# ---------- combination ----------

def test_filters_anded(server, flt):
    body = ok(server, flt, [("city__exact", "Paris"), ("unit_price__greater", "0")])
    assert ids(body) == [1]
    assert body["total"] == 1


def test_same_column_different_comparators(server, flt):
    body = ok(server, flt, [("unit_price__greater", "0"), ("unit_price__less", "50")])
    assert ids(body) == [1, 2]


def test_filter_then_sort(server, flt):
    body = ok(server, flt, [("unit_price__greater", "-100"), ("_sort", "unit_price")])
    assert ids(body) == [4, 1, 2, 6]
    body = ok(server, flt, [("_sort_desc", "name"), ("code__contains", "B")])
    # codepoint order: "alice" > "Dave"
    assert ids(body) == [2, 6]


def test_filter_sort_paginate_total(server, flt):
    pairs = [("unit_price__greater", "-100"), ("_sort_desc", "unit_price"),
             ("_size", "2"), ("_offset", "1")]
    body = ok(server, flt, pairs)
    assert ids(body) == [2, 1]
    assert body["total"] == 4


def test_filter_offset_beyond(server, flt):
    body = ok(server, flt, [("city__exact", "Berlin"), ("_offset", "5")])
    assert body["rows"] == []
    assert body["total"] == 2


def test_filter_with_objects_shape(server, flt):
    body = ok(server, flt, [("name__exact", "Dave"), ("_shape", "objects")])
    assert body["rows"] == [{"id": 6, "name": "Dave", "city": "Berlin",
                             "unit_price": 100, "code": "B2", "rowid": 7}]


def test_filter_with_total_hidden(server, flt):
    body = ok(server, flt, [("city__exact", "Berlin"), ("_total", "hide")])
    assert "total" not in body
    assert ids(body) == [3, 6]


def test_non_filter_params_ignored(server, flt):
    body = ok(server, flt, [("foo", "bar"), ("name", "Alice")])
    assert ids(body) == [1, 2, 3, 4, 5, 6]
    assert body["total"] == 6


def test_no_filters_unchanged(server, flt):
    body = ok(server, flt)
    assert ids(body) == [1, 2, 3, 4, 5, 6]
    assert body["total"] == 6


# ---------- errors ----------

@pytest.mark.parametrize("key", ["name__startswith", "name__EXACT", "name__", "name__eq"])
def test_invalid_comparator(server, flt, key):
    assert_error(q(server, flt, [(key, "A")]), 400)


@pytest.mark.parametrize("comp", ["less", "greater"])
@pytest.mark.parametrize("value", ["abc", "", "10x"])
def test_non_numeric_target(server, flt, comp, value):
    assert_error(q(server, flt, [("unit_price__" + comp, value)]), 400)


@pytest.mark.parametrize("key", ["nope__exact", "Name__exact", "NAME__contains", "unit__less"])
def test_unknown_column(server, flt, key):
    assert_error(q(server, flt, [(key, "1")]), 400)


def test_duplicate_filter_key(server, flt):
    r = q(server, flt, [("name__exact", "Alice"), ("name__exact", "Alice")])
    assert_error(r, 400)


def test_duplicate_numeric_filter_key(server, flt):
    r = q(server, flt, [("unit_price__less", "50"), ("unit_price__less", "10")])
    assert_error(r, 400)


def test_error_on_unknown_dataset_still_404(server):
    assert_error(q(server, "/datasets/doesnotexist", [("name__exact", "x")]), 404)
