"""Checkpoint 3: column-level filtering on GET /datasets/<id>.

Fixture /filter.csv (rowid = source row number, header is row 1):
    2 Alice  30    Portland  "likes Tea"
    3 Bob    25    Seattle   "coffee"
    4 alice  40    portland  "tea"
    5 Carol  abc   Portland  "Tea"
    6 Dave   25.5  Austin    "Tea time"
    7 Eve    ""    Seattle   "water"
"""
import pytest

from test_datagate import assert_error, convert_ok

COLUMNS = ["name", "age", "city", "note"]
ALL_NAMES = ["Alice", "Bob", "alice", "Carol", "Dave", "Eve"]


@pytest.fixture
def ep(dg, files_base):
    return convert_ok(dg, files_base + "/filter.csv")


def get_ok(dg, ep, params):
    status, _, data = dg.request(ep, params)
    assert status == 200, (status, data)
    assert data["ok"] is True
    return data


def names(dg, ep, params):
    data = get_ok(dg, ep, list(params) + [("_shape", "objects")])
    got = [r["name"] for r in data["rows"]]
    assert data["total"] == len(got)
    return got


def get_err(dg, ep, params):
    status, _, data = dg.request(ep, params)
    assert_error(status, data, 400)


# ---------- exact ----------

def test_exact_match(dg, ep):
    assert names(dg, ep, [("name__exact", "Alice")]) == ["Alice"]


def test_exact_is_case_sensitive(dg, ep):
    assert names(dg, ep, [("name__exact", "alice")]) == ["alice"]
    assert names(dg, ep, [("city__exact", "Portland")]) == ["Alice", "Carol"]


def test_exact_is_not_substring(dg, ep):
    assert names(dg, ep, [("name__exact", "Ali")]) == []


def test_exact_on_integer_column(dg, ep):
    assert names(dg, ep, [("age__exact", "30")]) == ["Alice"]


def test_exact_no_match_empty_result(dg, ep):
    data = get_ok(dg, ep, [("name__exact", "Zed")])
    assert data["columns"] == COLUMNS
    assert data["rows"] == []
    assert data["total"] == 0


# ---------- contains ----------

def test_contains_substring_case_sensitive(dg, ep):
    assert names(dg, ep, [("note__contains", "Tea")]) == ["Alice", "Carol", "Dave"]
    assert names(dg, ep, [("note__contains", "tea")]) == ["alice"]


def test_contains_full_value(dg, ep):
    assert names(dg, ep, [("note__contains", "coffee")]) == ["Bob"]


# ---------- less / greater ----------

def test_greater_numeric(dg, ep):
    assert names(dg, ep, [("age__greater", "26")]) == ["Alice", "alice"]


def test_less_numeric(dg, ep):
    assert names(dg, ep, [("age__less", "26")]) == ["Bob", "Dave"]


def test_less_is_strict(dg, ep):
    assert names(dg, ep, [("age__less", "25.5")]) == ["Bob"]
    assert names(dg, ep, [("age__less", "25")]) == []


def test_greater_is_strict(dg, ep):
    assert names(dg, ep, [("age__greater", "40")]) == []
    assert names(dg, ep, [("age__greater", "25.5")]) == ["Alice", "alice"]


def test_numeric_skips_non_numeric_stored_values(dg, ep):
    # Carol ("abc") and Eve (empty) are never matched by numeric comparators.
    assert names(dg, ep, [("age__greater", "-1000")]) == ["Alice", "Bob", "alice", "Dave"]
    assert names(dg, ep, [("age__less", "1000")]) == ["Alice", "Bob", "alice", "Dave"]


def test_numeric_comparison_is_numeric_not_lexical(dg, ep):
    # Lexically "4" > "30" and "25.5"; numerically 4 < 25.
    assert names(dg, ep, [("age__less", "4")]) == []
    assert names(dg, ep, [("age__greater", "4")]) == ["Alice", "Bob", "alice", "Dave"]


def test_numeric_filter_value_float_parse(dg, ep):
    assert names(dg, ep, [("age__greater", "3e1")]) == ["alice"]


def test_numeric_on_text_column_matches_nothing(dg, ep):
    data = get_ok(dg, ep, [("city__greater", "0")])
    assert data["rows"] == []
    assert data["total"] == 0


# ---------- combination ----------

def test_multiple_filters_are_anded(dg, ep):
    assert names(dg, ep, [("city__exact", "Portland"), ("age__greater", "0")]) == ["Alice"]


def test_same_column_different_comparators(dg, ep):
    assert names(dg, ep, [("age__greater", "20"), ("age__less", "30")]) == ["Bob", "Dave"]


def test_filters_with_no_overlap(dg, ep):
    assert names(dg, ep, [("name__exact", "Bob"), ("city__exact", "Portland")]) == []


def test_filter_lists_shape(dg, ep):
    data = get_ok(dg, ep, [("name__exact", "Bob")])
    assert data["columns"] == COLUMNS
    assert data["rows"] == [["Bob", 25, "Seattle", "coffee"]]
    assert data["total"] == 1


def test_filter_preserves_rowid(dg, ep):
    data = get_ok(dg, ep, [("name__exact", "Dave"), ("_shape", "objects")])
    assert data["rows"] == [
        {"rowid": 6, "name": "Dave", "age": 25.5, "city": "Austin", "note": "Tea time"}
    ]


def test_filter_then_sort(dg, ep):
    assert names(dg, ep, [("note__contains", "Tea"), ("_sort_desc", "name")]) == [
        "Dave", "Carol", "Alice"]
    assert names(dg, ep, [("_sort", "age"), ("age__less", "100")]) == [
        "Bob", "Dave", "Alice", "alice"]


def test_pagination_on_filtered_sorted_results(dg, ep):
    data = get_ok(dg, ep, [("note__contains", "Tea"), ("_sort", "name"),
                           ("_size", "1"), ("_offset", "1"), ("_shape", "objects")])
    assert [r["name"] for r in data["rows"]] == ["Carol"]
    assert data["total"] == 3


def test_offset_beyond_filtered_results(dg, ep):
    data = get_ok(dg, ep, [("note__contains", "Tea"), ("_offset", "3")])
    assert data["rows"] == []
    assert data["total"] == 3


def test_total_hide_with_filter(dg, ep):
    data = get_ok(dg, ep, [("name__exact", "Bob"), ("_total", "hide")])
    assert "total" not in data
    assert data["rows"] == [["Bob", 25, "Seattle", "coffee"]]


def test_no_filters_returns_all(dg, ep):
    assert names(dg, ep, []) == ALL_NAMES


# ---------- ignored params ----------

def test_params_without_double_underscore_ignored(dg, ep):
    assert names(dg, ep, [("foo", "bar")]) == ALL_NAMES
    assert names(dg, ep, [("name", "Alice")]) == ALL_NAMES


# ---------- errors ----------

def test_invalid_comparator(dg, ep):
    get_err(dg, ep, [("name__startswith", "A")])


def test_invalid_comparator_case(dg, ep):
    get_err(dg, ep, [("name__EXACT", "Alice")])


def test_unknown_filter_column(dg, ep):
    get_err(dg, ep, [("nope__exact", "x")])


def test_filter_column_case_sensitive(dg, ep):
    get_err(dg, ep, [("Name__exact", "Alice")])


@pytest.mark.parametrize("comparator", ["less", "greater"])
@pytest.mark.parametrize("value", ["abc", "", "12abc"])
def test_non_numeric_target(dg, ep, comparator, value):
    get_err(dg, ep, [("age__" + comparator, value)])


def test_duplicate_filter_key(dg, ep):
    get_err(dg, ep, [("name__exact", "Alice"), ("name__exact", "Bob")])


def test_duplicate_filter_key_same_value(dg, ep):
    get_err(dg, ep, [("name__exact", "Alice"), ("name__exact", "Alice")])


def test_error_even_with_valid_filters(dg, ep):
    get_err(dg, ep, [("name__exact", "Alice"), ("age__less", "x")])
