"""Acceptance tests: column-level filtering (<column>__<comparator>=<value>) on GET /datasets/<id>."""

import pytest

FILE = "filterable.csv"
# filterable.csv:
# id,name,city,price,code
# 1,Alice,Paris,10,A-1
# 2,alice,Lyon,25.5,B-2
# 3,Bob,Paris,n/a,a-3
# 4,Carol,Nice,5,
# 5,Dave,paris,100,A-5
# 6,Eve,Lyon,25.5,B-6


def endpoint_for(dg, file_server, name=FILE):
    status, data, _ = dg.get("/convert", {"source": f"{file_server}/{name}"})
    assert status == 200, data
    return data["endpoint"]


def query(dg, file_server, params, name=FILE):
    return dg.get(endpoint_for(dg, file_server, name), params)


def ok(dg, file_server, params, name=FILE):
    status, data, _ = query(dg, file_server, params, name)
    assert status == 200, data
    assert data["ok"] is True
    return data


def assert_400(status, data):
    assert status == 400
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


def ids(data):
    return [r[0] for r in data["rows"]]


# ---------------------------------------------------------------- exact

def test_exact_matches_case_sensitively(datagate, file_server):
    data = ok(datagate, file_server, [("name__exact", "Alice")])
    assert ids(data) == [1]
    assert data["total"] == 1


def test_exact_lowercase_value(datagate, file_server):
    data = ok(datagate, file_server, [("name__exact", "alice")])
    assert ids(data) == [2]


def test_exact_multiple_matches_keep_source_order(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Paris")])
    assert ids(data) == [1, 3]
    assert data["total"] == 2


def test_exact_is_not_substring(datagate, file_server):
    data = ok(datagate, file_server, [("name__exact", "Alic")])
    assert data["rows"] == []
    assert data["total"] == 0


def test_exact_no_match_returns_empty(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Berlin")])
    assert data["rows"] == []
    assert data["total"] == 0
    assert data["columns"] == ["id", "name", "city", "price", "code"]


def test_exact_on_integer_column(datagate, file_server):
    data = ok(datagate, file_server, [("id__exact", "4")])
    assert ids(data) == [4]


def test_exact_returns_full_rows(datagate, file_server):
    data = ok(datagate, file_server, [("name__exact", "Carol")])
    assert data["rows"] == [[4, "Carol", "Nice", 5, ""]]


# ---------------------------------------------------------------- contains

def test_contains_substring(datagate, file_server):
    data = ok(datagate, file_server, [("name__contains", "li")])
    assert ids(data) == [1, 2]


def test_contains_is_case_sensitive(datagate, file_server):
    data = ok(datagate, file_server, [("code__contains", "A-")])
    assert ids(data) == [1, 5]


def test_contains_lowercase_case_sensitive(datagate, file_server):
    data = ok(datagate, file_server, [("city__contains", "par")])
    assert ids(data) == [5]


def test_contains_full_value(datagate, file_server):
    data = ok(datagate, file_server, [("name__contains", "Bob")])
    assert ids(data) == [3]


def test_contains_no_match(datagate, file_server):
    data = ok(datagate, file_server, [("name__contains", "zzz")])
    assert data["rows"] == []
    assert data["total"] == 0


# ---------------------------------------------------------------- less / greater

def test_less_numeric(datagate, file_server):
    data = ok(datagate, file_server, [("price__less", "25.5")])
    assert ids(data) == [1, 4]


def test_less_is_strict(datagate, file_server):
    data = ok(datagate, file_server, [("price__less", "10")])
    assert ids(data) == [4]


def test_greater_numeric(datagate, file_server):
    data = ok(datagate, file_server, [("price__greater", "20")])
    assert ids(data) == [2, 5, 6]


def test_greater_is_strict(datagate, file_server):
    data = ok(datagate, file_server, [("price__greater", "25.5")])
    assert ids(data) == [5]


def test_numeric_comparison_is_not_lexical(datagate, file_server):
    # Lexically "100" < "9", numerically it is not.
    data = ok(datagate, file_server, [("price__less", "9")])
    assert ids(data) == [4]


def test_greater_negative_value_skips_non_numeric_rows(datagate, file_server):
    data = ok(datagate, file_server, [("price__greater", "-1")])
    assert ids(data) == [1, 2, 4, 5, 6]
    assert data["total"] == 5


def test_less_large_value_skips_non_numeric_rows(datagate, file_server):
    data = ok(datagate, file_server, [("price__less", "1000000")])
    assert ids(data) == [1, 2, 4, 5, 6]


def test_numeric_comparator_on_text_column_matches_nothing(datagate, file_server):
    data = ok(datagate, file_server, [("name__greater", "0")])
    assert data["rows"] == []
    assert data["total"] == 0


def test_integer_filter_value_against_integer_column(datagate, file_server):
    data = ok(datagate, file_server, [("id__greater", "4")])
    assert ids(data) == [5, 6]


def test_decimal_filter_value_against_integer_column(datagate, file_server):
    data = ok(datagate, file_server, [("id__less", "2.5")])
    assert ids(data) == [1, 2]


@pytest.mark.parametrize("comparator", ["less", "greater"])
@pytest.mark.parametrize("value", ["abc", "", "10abc"])
def test_numeric_comparator_non_numeric_value(datagate, file_server, comparator, value):
    status, data, _ = query(datagate, file_server, [(f"price__{comparator}", value)])
    assert_400(status, data)


# ---------------------------------------------------------------- combining

def test_multiple_filters_are_anded(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Lyon"), ("name__exact", "Eve")])
    assert ids(data) == [6]


def test_multiple_filters_different_comparators(datagate, file_server):
    data = ok(datagate, file_server, [("price__greater", "5"), ("price__less", "100")])
    assert ids(data) == [1, 2, 6]


def test_multiple_filters_contradictory(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Paris"), ("name__exact", "Eve")])
    assert data["rows"] == []
    assert data["total"] == 0


def test_same_column_different_comparators_allowed(datagate, file_server):
    data = ok(datagate, file_server, [("code__contains", "B"), ("code__exact", "B-6")])
    assert ids(data) == [6]


# ---------------------------------------------------------------- with controls

def test_filter_then_sort(datagate, file_server):
    data = ok(datagate, file_server, [("price__greater", "0"), ("_sort_desc", "price")])
    assert ids(data) == [5, 2, 6, 1, 4]


def test_filter_then_sort_ascending(datagate, file_server):
    data = ok(datagate, file_server, [("_sort", "name"), ("city__contains", "a")])
    # Paris(1), Paris(3), paris(5)
    assert ids(data) == [1, 3, 5]


def test_pagination_after_filter_and_sort(datagate, file_server):
    data = ok(datagate, file_server, [
        ("price__greater", "0"), ("_sort", "price"), ("_size", "2"), ("_offset", "1"),
    ])
    # filtered+sorted: 4(5), 1(10), 2(25.5), 6(25.5), 5(100)
    assert ids(data) == [1, 2]
    assert data["total"] == 5


def test_total_counts_filtered_rows_before_pagination(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Lyon"), ("_size", "1")])
    assert ids(data) == [2]
    assert data["total"] == 2


def test_offset_beyond_filtered_rows(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Lyon"), ("_offset", "2")])
    assert data["rows"] == []
    assert data["total"] == 2


def test_filter_with_total_hidden(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Lyon"), ("_total", "hide")])
    assert ids(data) == [2, 6]
    assert "total" not in data


def test_filter_with_objects_shape(datagate, file_server):
    data = ok(datagate, file_server, [("name__exact", "Bob"), ("_shape", "objects"), ("_rowid", "hide")])
    assert data["rows"] == [{"id": 3, "name": "Bob", "city": "Paris", "price": "n/a", "code": "a-3"}]


def test_filter_on_large_dataset(datagate, file_server):
    data = ok(datagate, file_server, [("n__greater", "140")], name="many.csv")
    assert ids(data) == list(range(141, 151))
    assert data["total"] == 10


def test_filter_on_large_dataset_total_before_default_limit(datagate, file_server):
    data = ok(datagate, file_server, [("n__greater", "10")], name="many.csv")
    assert data["total"] == 140
    assert len(data["rows"]) == 100
    assert data["rows"][0][0] == 11


def test_response_keeps_query_ms(datagate, file_server):
    data = ok(datagate, file_server, [("city__exact", "Paris")])
    assert isinstance(data["query_ms"], (int, float))


# ---------------------------------------------------------------- non-filter params

def test_param_without_double_underscore_is_ignored(datagate, file_server):
    data = ok(datagate, file_server, [("name", "Alice"), ("foo", "bar")])
    assert ids(data) == [1, 2, 3, 4, 5, 6]
    assert data["total"] == 6


def test_ignored_param_combined_with_filter(datagate, file_server):
    data = ok(datagate, file_server, [("whatever", "x"), ("name__exact", "Dave")])
    assert ids(data) == [5]


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("key", ["name__equals", "name__EXACT", "name__", "name__lt", "name__exact_"])
def test_invalid_comparator(datagate, file_server, key):
    status, data, _ = query(datagate, file_server, [(key, "Alice")])
    assert_400(status, data)


@pytest.mark.parametrize("key", ["Name__exact", "nope__contains", "NAME__exact", "price__x__less"])
def test_unknown_filter_column(datagate, file_server, key):
    status, data, _ = query(datagate, file_server, [(key, "1")])
    assert_400(status, data)


def test_duplicate_filter_key(datagate, file_server):
    status, data, _ = query(datagate, file_server, [("name__exact", "Alice"), ("name__exact", "Alice")])
    assert_400(status, data)


def test_duplicate_filter_key_different_values(datagate, file_server):
    status, data, _ = query(datagate, file_server, [("price__greater", "1"), ("price__greater", "2")])
    assert_400(status, data)


def test_filter_error_keeps_cors(datagate, file_server):
    status, data, headers = query(datagate, file_server, [("nope__exact", "x")])
    assert_400(status, data)
    assert headers.get("Access-Control-Allow-Origin") == "*"


def test_filter_on_unknown_dataset_is_404(datagate):
    status, data, _ = datagate.get("/datasets/doesnotexist", [("name__exact", "x")])
    assert status == 404
    assert data.get("ok") is False


def test_filters_do_not_mutate_dataset(datagate, file_server):
    ok(datagate, file_server, [("city__exact", "Lyon")])
    data = ok(datagate, file_server, [])
    assert ids(data) == [1, 2, 3, 4, 5, 6]
    assert data["total"] == 6
