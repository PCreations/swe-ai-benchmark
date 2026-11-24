"""Acceptance tests: column-level filtering (<column>__<comparator>=<value>)."""
import urllib.parse

import pytest

from test_datagate import assert_error, ingest

# filterable.csv (rowid = source-file row number; header is row 1):
ROWS = {
    1: [1, "Alice", "Paris", 10.5, 3],
    2: [2, "alice", "paris", 20, "n/a"],
    3: [3, "Bob", "Lyon", 5, 7],
    4: [4, "Carol", "Paris", "abc", 2],
    5: [5, "Dave", "Marseille", 15, 7],
    6: [6, "Alicia", "Lyon", 30, 1],
}


def rows_for(*ids):
    return [ROWS[i] for i in ids]


@pytest.fixture
def ds(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/filterable.csv")
    return endpoint


def q(get, endpoint, pairs):
    return get(endpoint + "?" + urllib.parse.urlencode(pairs))


def ok(resp):
    assert resp.status == 200, resp.body
    body = resp.json()
    assert body["ok"] is True
    return body


# ---------- comparators ----------

def test_exact_case_sensitive(get, ds):
    body = ok(q(get, ds, [("name__exact", "Alice")]))
    assert body["rows"] == rows_for(1)
    assert body["total"] == 1


def test_exact_lowercase_value(get, ds):
    body = ok(q(get, ds, [("city__exact", "paris")]))
    assert body["rows"] == rows_for(2)


def test_exact_is_not_substring(get, ds):
    body = ok(q(get, ds, [("name__exact", "Ali")]))
    assert body["rows"] == []
    assert body["total"] == 0


def test_contains_case_sensitive(get, ds):
    body = ok(q(get, ds, [("name__contains", "Ali")]))
    assert body["rows"] == rows_for(1, 6)
    assert body["total"] == 2


def test_contains_substring_middle(get, ds):
    body = ok(q(get, ds, [("name__contains", "lic")]))
    assert body["rows"] == rows_for(1, 2, 6)


def test_less_numeric_strict_skips_non_numeric(get, ds):
    body = ok(q(get, ds, [("price__less", "15")]))
    assert body["rows"] == rows_for(1, 3)
    assert body["total"] == 2


def test_less_with_decimal_value_strict(get, ds):
    body = ok(q(get, ds, [("price__less", "10.5")]))
    assert body["rows"] == rows_for(3)


def test_greater_numeric_strict(get, ds):
    body = ok(q(get, ds, [("price__greater", "15")]))
    assert body["rows"] == rows_for(2, 6)


def test_greater_skips_non_numeric_stored(get, ds):
    body = ok(q(get, ds, [("qty__greater", "2")]))
    assert body["rows"] == rows_for(1, 3, 5)


def test_greater_negative_value_matches_all_numeric(get, ds):
    body = ok(q(get, ds, [("price__greater", "-1")]))
    assert body["rows"] == rows_for(1, 2, 3, 5, 6)
    assert body["total"] == 5


# ---------- combination ----------

def test_multiple_filters_anded(get, ds):
    body = ok(q(get, ds, [("city__exact", "Paris"), ("price__less", "100")]))
    assert body["rows"] == rows_for(1)


def test_same_column_different_comparators_anded(get, ds):
    body = ok(q(get, ds, [("name__contains", "Ali"), ("name__exact", "Alicia")]))
    assert body["rows"] == rows_for(6)


def test_range_on_same_column(get, ds):
    body = ok(q(get, ds, [("price__greater", "5"), ("price__less", "30")]))
    assert body["rows"] == rows_for(1, 2, 5)


def test_filter_then_sort(get, ds):
    body = ok(q(get, ds, [("price__greater", "0"), ("_sort_desc", "price")]))
    assert body["rows"] == rows_for(6, 2, 5, 1, 3)
    assert body["total"] == 5


def test_filter_sort_then_paginate_total_is_filtered(get, ds):
    body = ok(q(get, ds, [("city__contains", "a"), ("_sort", "name"),
                          ("_size", "2"), ("_offset", "1")]))
    # city contains "a": Paris(1), paris(2), Paris(4), Marseille(5)
    # sorted by name: Alice(1), Carol(4), Dave(5), alice(2)
    assert body["rows"] == rows_for(4, 5)
    assert body["total"] == 4


def test_filter_with_objects_shape_keeps_rowid(get, ds):
    body = ok(q(get, ds, [("city__exact", "Lyon"), ("_shape", "objects")]))
    assert body["rows"] == [
        {"rowid": 4, "id": 3, "name": "Bob", "city": "Lyon", "price": 5, "qty": 7},
        {"rowid": 7, "id": 6, "name": "Alicia", "city": "Lyon", "price": 30, "qty": 1},
    ]


def test_filter_with_total_hidden(get, ds):
    body = ok(q(get, ds, [("city__exact", "Lyon"), ("_total", "hide")]))
    assert body["rows"] == rows_for(3, 6)
    assert "total" not in body


def test_params_without_double_underscore_ignored(get, ds):
    body = ok(q(get, ds, [("name", "Alice"), ("foo", "bar")]))
    assert body["rows"] == rows_for(1, 2, 3, 4, 5, 6)
    assert body["total"] == 6


def test_no_filters_returns_all(get, ds):
    body = ok(get(ds))
    assert body["total"] == 6


# ---------- errors ----------

def test_invalid_comparator(get, ds):
    assert_error(q(get, ds, [("name__startswith", "A")]), 400)


def test_invalid_comparator_case_sensitive(get, ds):
    assert_error(q(get, ds, [("name__EXACT", "Alice")]), 400)


def test_unknown_filter_column(get, ds):
    assert_error(q(get, ds, [("nope__exact", "x")]), 400)


def test_filter_column_case_sensitive(get, ds):
    assert_error(q(get, ds, [("Name__exact", "Alice")]), 400)


def test_less_non_numeric_value(get, ds):
    assert_error(q(get, ds, [("price__less", "abc")]), 400)


def test_greater_non_numeric_value(get, ds):
    assert_error(q(get, ds, [("price__greater", "ten")]), 400)


def test_greater_empty_value(get, ds):
    assert_error(q(get, ds, [("price__greater", "")]), 400)


def test_duplicate_filter_key(get, ds):
    assert_error(q(get, ds, [("name__exact", "Alice"), ("name__exact", "Bob")]), 400)


def test_duplicate_filter_key_same_value(get, ds):
    assert_error(q(get, ds, [("city__exact", "Lyon"), ("city__exact", "Lyon")]), 400)
