"""Acceptance tests for column-level filtering on GET /datasets/<id>."""

import pytest

from test_datagate import assert_error, load

# filter.csv in source order: (index, name, age, city, note)
ROWS = [
    (1, "Alice", 30, "Paris", "alpha"),
    (2, "alice", 45, "paris", "Alpha beta"),
    (3, "Bob", 25, "Lyon", "beta"),
    (4, "Carol", "n/a", "Paris", "delta"),
    (5, "Dave", 40, "Nice", "gamma alpha"),
    (6, "Eve", 22.5, "Lyon", "ALPHA"),
]
COLUMNS = ["name", "age", "city", "note"]


def by_ids(*ids):
    idx = {r[0]: r for r in ROWS}
    return [list(idx[i][1:]) for i in ids]


@pytest.fixture(scope="module")
def ds(dg, fixture_server):
    endpoint, data = load(dg, fixture_server + "/filter.csv")
    assert data["columns"] == COLUMNS
    assert data["rows"] == by_ids(1, 2, 3, 4, 5, 6)
    return endpoint


@pytest.fixture(scope="module")
def big(dg, fixture_server):
    endpoint, _ = load(dg, fixture_server + "/big.csv")
    return endpoint


def ok(dg, endpoint, params):
    status, _, body = dg.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


# ---------- exact ----------

def test_exact_case_sensitive(dg, ds):
    body = ok(dg, ds, {"name__exact": "Alice"})
    assert body["rows"] == by_ids(1)
    assert body["total"] == 1
    assert body["columns"] == COLUMNS


def test_exact_lowercase_variant(dg, ds):
    body = ok(dg, ds, {"name__exact": "alice"})
    assert body["rows"] == by_ids(2)


def test_exact_multiple_matches_in_source_order(dg, ds):
    body = ok(dg, ds, {"city__exact": "Paris"})
    assert body["rows"] == by_ids(1, 4)
    assert body["total"] == 2


def test_exact_is_not_substring(dg, ds):
    body = ok(dg, ds, {"note__exact": "alpha"})
    assert body["rows"] == by_ids(1)


def test_exact_on_numeric_column(dg, ds):
    body = ok(dg, ds, {"age__exact": "30"})
    assert body["rows"] == by_ids(1)


def test_exact_on_non_numeric_stored_value(dg, ds):
    body = ok(dg, ds, {"age__exact": "n/a"})
    assert body["rows"] == by_ids(4)


def test_exact_no_match(dg, ds):
    body = ok(dg, ds, {"name__exact": "Nobody"})
    assert body["rows"] == []
    assert body["total"] == 0
    assert body["columns"] == COLUMNS


# ---------- contains ----------

def test_contains_case_sensitive(dg, ds):
    body = ok(dg, ds, {"note__contains": "alpha"})
    assert body["rows"] == by_ids(1, 5)


def test_contains_substring(dg, ds):
    body = ok(dg, ds, {"note__contains": "lph"})
    assert body["rows"] == by_ids(1, 2, 5)


def test_contains_value_with_space(dg, ds):
    body = ok(dg, ds, {"note__contains": "a b"})
    assert body["rows"] == by_ids(2)


def test_contains_no_match(dg, ds):
    body = ok(dg, ds, {"city__contains": "PAR"})
    assert body["rows"] == []
    assert body["total"] == 0


# ---------- less / greater ----------

def test_less_strict_skips_non_numeric(dg, ds):
    body = ok(dg, ds, {"age__less": "30"})
    assert body["rows"] == by_ids(3, 6)
    assert body["total"] == 2


def test_less_with_decimal_value(dg, ds):
    body = ok(dg, ds, {"age__less": "30.5"})
    assert body["rows"] == by_ids(1, 3, 6)


def test_greater_strict(dg, ds):
    body = ok(dg, ds, {"age__greater": "30"})
    assert body["rows"] == by_ids(2, 5)


def test_greater_negative_excludes_non_numeric_rows(dg, ds):
    body = ok(dg, ds, {"age__greater": "-1000"})
    assert body["rows"] == by_ids(1, 2, 3, 5, 6)
    assert body["total"] == 5


def test_greater_decimal_stored_value(dg, ds):
    body = ok(dg, ds, {"age__greater": "22.4", "age__less": "22.6"})
    assert body["rows"] == by_ids(6)


def test_numeric_comparators_are_numeric_not_lexicographic(dg, big):
    body = ok(dg, big, {"n__less": "11"})
    assert body["total"] == 10
    assert [r[0] for r in body["rows"]] == list(range(1, 11))


def test_numeric_comparator_on_text_column_matches_nothing(dg, ds):
    body = ok(dg, ds, {"name__less": "100"})
    assert body["rows"] == []
    assert body["total"] == 0


# ---------- combination ----------

def test_multiple_filters_anded(dg, ds):
    body = ok(dg, ds, {"city__exact": "Lyon", "age__greater": "23"})
    assert body["rows"] == by_ids(3)
    assert body["total"] == 1


def test_range_on_same_column(dg, ds):
    body = ok(dg, ds, {"age__greater": "24", "age__less": "41"})
    assert body["rows"] == by_ids(1, 3, 5)


def test_three_filters_anded(dg, ds):
    body = ok(dg, ds, {"note__contains": "a", "age__less": "50", "city__contains": "a"})
    # rows with 'a' in note, numeric age < 50 and 'a' in city
    assert body["rows"] == by_ids(1, 2)


def test_filter_then_sort(dg, ds):
    body = ok(dg, ds, {"age__greater": "20", "_sort_desc": "age"})
    assert body["rows"] == by_ids(2, 5, 1, 3, 6)
    assert body["total"] == 5


def test_filter_sort_and_paginate(dg, ds):
    body = ok(dg, ds, {"age__greater": "20", "_sort": "age", "_size": "2", "_offset": "1"})
    assert body["rows"] == by_ids(3, 1)
    assert body["total"] == 5


def test_filter_pagination_offset_beyond(dg, ds):
    body = ok(dg, ds, {"city__exact": "Lyon", "_offset": "2"})
    assert body["rows"] == []
    assert body["total"] == 2


def test_filter_total_on_big_dataset(dg, big):
    body = ok(dg, big, {"n__greater": "140", "_size": "3", "_sort_desc": "n"})
    assert body["total"] == 10
    assert body["rows"] == [[150, 22500, "t150"], [149, 22201, "t149"], [148, 21904, "t148"]]


def test_filter_with_total_hidden(dg, ds):
    body = ok(dg, ds, {"city__exact": "Lyon", "_total": "hide"})
    assert "total" not in body
    assert body["rows"] == by_ids(3, 6)


def test_filter_objects_keep_source_rowid(dg, ds):
    body = ok(dg, ds, {"city__exact": "Lyon", "_shape": "objects"})
    assert body["rows"] == [
        {"rowid": 4, "name": "Bob", "age": 25, "city": "Lyon", "note": "beta"},
        {"rowid": 7, "name": "Eve", "age": 22.5, "city": "Lyon", "note": "ALPHA"},
    ]
    assert body["total"] == 2


def test_plain_params_are_ignored(dg, ds):
    body = ok(dg, ds, {"foo": "bar", "name": "Alice"})
    assert body["rows"] == by_ids(1, 2, 3, 4, 5, 6)
    assert body["total"] == 6


def test_plain_params_ignored_alongside_filter(dg, ds):
    body = ok(dg, ds, {"foo": "bar", "name__exact": "Bob"})
    assert body["rows"] == by_ids(3)


# ---------- errors ----------

@pytest.mark.parametrize("key", ["name__equals", "name__EXACT", "age__lt", "age__gte"])
def test_invalid_comparator(dg, ds, key):
    status, _, body = dg.get(ds, {key: "x"})
    assert_error(status, body, 400)


@pytest.mark.parametrize("key", ["age__less", "age__greater"])
@pytest.mark.parametrize("value", ["abc", "", "12abc"])
def test_non_numeric_comparator_value(dg, ds, key, value):
    status, _, body = dg.get(ds, {key: value})
    assert_error(status, body, 400)


@pytest.mark.parametrize("key", ["nope__exact", "Name__exact", "NAME__contains", "ages__less"])
def test_unknown_filter_column(dg, ds, key):
    status, _, body = dg.get(ds, {key: "1"})
    assert_error(status, body, 400)


def test_duplicate_filter_key_same_value(dg, ds):
    status, _, body = dg.get(ds, [("name__exact", "Alice"), ("name__exact", "Alice")])
    assert_error(status, body, 400)


def test_duplicate_filter_key_different_values(dg, ds):
    status, _, body = dg.get(ds, [("age__less", "30"), ("age__less", "40")])
    assert_error(status, body, 400)


def test_invalid_filter_with_valid_filter(dg, ds):
    status, _, body = dg.get(ds, [("name__exact", "Alice"), ("city__like", "P")])
    assert_error(status, body, 400)


def test_filter_error_has_cors_header(dg, ds):
    status, headers, body = dg.get(ds, {"nope__exact": "x"})
    assert_error(status, body, 400)
    assert headers.get("Access-Control-Allow-Origin") == "*"


def test_filter_on_unknown_dataset_is_404(dg):
    status, _, body = dg.get("/datasets/doesnotexist", {"name__exact": "x"})
    assert_error(status, body, 404)
