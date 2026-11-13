import pytest

from conftest import assert_error


def count(run_mtl, predicate):
    res = run_mtl(f"filter({predicate})\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    return res.json()["n"]


def test_string_equality(run_mtl):
    assert count(run_mtl, "location == 'Paris'") == 3


def test_string_inequality(run_mtl):
    assert count(run_mtl, "location != 'Paris'") == 2


def test_float_column_vs_int_literal_widening(run_mtl):
    assert count(run_mtl, "price > 1") == 3


def test_int_column_vs_float_literal(run_mtl):
    assert count(run_mtl, "quantity >= 3.0") == 3


def test_le_and_lt(run_mtl):
    assert count(run_mtl, "price <= 1.5") == 3
    assert count(run_mtl, "price < 1.5") == 2


def test_and_or_precedence(run_mtl):
    # & binds tighter than |
    assert count(run_mtl, "location == 'Lyon' | location == 'Paris' & category == 'dairy'") == 3


def test_parentheses_override_precedence(run_mtl):
    assert count(run_mtl, "(location == 'Lyon' | location == 'Paris') & category == 'dairy'") == 1


def test_not_binds_tighter_than_and(run_mtl):
    assert count(run_mtl, "!(location == 'Paris') & category == 'fruit'") == 1
    assert count(run_mtl, "!(location == 'Paris' & category == 'fruit')") == 3


def test_boolean_literals(run_mtl):
    assert count(run_mtl, "true") == 5
    assert count(run_mtl, "false") == 0


def test_substring_in(run_mtl):
    assert count(run_mtl, "'app' in item") == 2
    assert count(run_mtl, "'an' in item") == 1


def test_column_to_column_numeric(run_mtl):
    assert count(run_mtl, "price > quantity") == 1


def test_column_to_column_string(run_mtl):
    assert count(run_mtl, "location == item") == 0


def test_multiple_filters_chain(run_mtl):
    res = run_mtl("filter(category == 'fruit')\nfilter(price >= 1)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 2}


def test_string_col_in_literal_is_type_error(run_mtl):
    res = run_mtl("filter(item in 'apple')\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")


def test_number_vs_string_literal_is_type_error(run_mtl):
    res = run_mtl("filter(price == 'abc')\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")


def test_number_col_vs_string_col_is_type_error(run_mtl):
    res = run_mtl("filter(price == location)\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")


def test_timestamp_vs_string_is_type_error(run_mtl):
    res = run_mtl("filter(timestamp == '2025-09-14T08:05:00Z')\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")
