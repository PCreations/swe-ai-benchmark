"""Acceptance tests: column-level filtering on GET /datasets/<id>."""

import urllib.parse

import pytest

from conftest import http_get

# filterme.csv:
# id,name,city,price,qty,Name
# 1,apple,Paris,1.5,10,A
# 2,Apricot,Lyon,n/a,5,B
# 3,banana,Paris,0.25,,C
# 4,cherry,Nice,3,20,D
# 5,pineapple,Lyon,2.75,15,E
# 6,grape,paris,-1,abc,F
# 7,Saint Apple,Saint Malo,1.5,10,G


@pytest.fixture(scope="module")
def ep(server, file_server):
    r = http_get(f"{server}/convert?" + urllib.parse.urlencode(
        {"source": f"{file_server}/filterme.csv"}))
    assert r.status == 200, r.body
    return server + r.json()["endpoint"]


@pytest.fixture
def f(ep):
    def _f(params):
        if isinstance(params, str):
            qs = params
        else:
            qs = urllib.parse.urlencode(params)
        return http_get(ep + ("?" + qs if qs else ""))
    return _f


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def err(resp):
    assert resp.status == 400, (resp.status, resp.body)
    assert resp.headers.get("Content-Type", "").startswith("application/json")
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]
    return body


def ids(body):
    return [r[0] for r in body["rows"]]


# ---------- exact ----------

def test_exact_match(f):
    assert ids(ok(f([("city__exact", "Paris")]))) == [1, 3]


def test_exact_case_sensitive(f):
    assert ids(ok(f([("city__exact", "paris")]))) == [6]


def test_exact_not_substring(f):
    assert ids(ok(f([("city__exact", "Par")]))) == []


def test_exact_with_space(f):
    assert ids(ok(f([("city__exact", "Saint Malo")]))) == [7]


def test_exact_integer_column(f):
    assert ids(ok(f([("id", "x"), ("id__exact", "4")]))) == [4]


def test_exact_empty_value(f):
    assert ids(ok(f([("qty__exact", "")]))) == [3]


# ---------- contains ----------

def test_contains_substring(f):
    assert ids(ok(f([("name__contains", "apple")]))) == [1, 5]


def test_contains_case_sensitive(f):
    assert ids(ok(f([("name__contains", "Ap")]))) == [2, 7]


def test_contains_with_space(f):
    assert ids(ok(f([("city__contains", "t M")]))) == [7]


def test_contains_no_match(f):
    b = ok(f([("name__contains", "zzz")]))
    assert b["rows"] == []
    assert b["total"] == 0
    assert b["columns"] == ["id", "name", "city", "price", "qty", "Name"]


# ---------- less / greater ----------

def test_less_numeric(f):
    assert ids(ok(f([("price__less", "2")]))) == [1, 3, 6, 7]


def test_less_is_strict(f):
    assert ids(ok(f([("price__less", "1.5")]))) == [3, 6]


def test_greater_is_strict(f):
    assert ids(ok(f([("price__greater", "1.5")]))) == [4, 5]


def test_greater_skips_non_numeric_stored(f):
    # 'n/a' in row 2 never matches
    assert ids(ok(f([("price__greater", "-100")]))) == [1, 3, 4, 5, 6, 7]


def test_less_skips_non_numeric_stored(f):
    assert ids(ok(f([("price__less", "1000")]))) == [1, 3, 4, 5, 6, 7]


def test_numeric_skips_empty_and_text_stored(f):
    # qty: '' (row 3) and 'abc' (row 6) never match
    assert ids(ok(f([("qty__greater", "0")]))) == [1, 2, 4, 5, 7]


def test_numeric_filter_value_float_forms(f):
    assert ids(ok(f([("price__greater", "-0.5")]))) == [1, 3, 4, 5, 7]
    assert ids(ok(f([("price__less", "2.8e0")]))) == [1, 3, 5, 6, 7]


def test_numeric_compare_not_lexicographic(f):
    # lexicographically "5" > "10", numerically not
    assert ids(ok(f([("qty__less", "9")]))) == [2]


@pytest.mark.parametrize("comp", ["less", "greater"])
@pytest.mark.parametrize("val", ["abc", "", "1,5", "ten"])
def test_numeric_comparator_non_numeric_value(f, comp, val):
    err(f([(f"price__{comp}", val)]))


# ---------- combination ----------

def test_filters_are_anded(f):
    assert ids(ok(f([("city__exact", "Paris"), ("price__less", "1")]))) == [3]


def test_filters_anded_different_columns(f):
    assert ids(ok(f([("name__contains", "a"), ("city__contains", "Lyon")]))) == [5]


def test_same_column_different_comparators(f):
    assert ids(ok(f([("price__greater", "1"), ("price__less", "3")]))) == [1, 5, 7]


@pytest.mark.parametrize("qs", [
    "city__exact=Paris&city__exact=Paris",
    "city__exact=Paris&city__exact=Lyon",
    "price__less=2&price__less=3",
])
def test_duplicate_filter_key(f, qs):
    err(f(qs))


# ---------- columns ----------

def test_column_match_case_sensitive(f):
    assert ids(ok(f([("Name__exact", "A")]))) == [1]
    assert ids(ok(f([("name__exact", "A")]))) == []


@pytest.mark.parametrize("qs", [
    "nope__exact=x",
    "CITY__exact=Paris",
    "cit__contains=P",
    "price%20__less=2",
])
def test_unknown_filter_column(f, qs):
    err(f(qs))


@pytest.mark.parametrize("qs", [
    "city__equals=Paris",
    "city__EXACT=Paris",
    "city__=Paris",
    "price__lt=2",
    "price__gte=2",
])
def test_invalid_comparator(f, qs):
    err(f(qs))


# ---------- ignored params ----------

def test_params_without_double_underscore_ignored(f):
    b = ok(f([("foo", "bar"), ("city", "Paris")]))
    assert ids(b) == [1, 2, 3, 4, 5, 6, 7]
    assert b["total"] == 7


def test_ignored_param_alongside_filter(f):
    assert ids(ok(f([("city", "Lyon"), ("city__exact", "Paris")]))) == [1, 3]


# ---------- interaction with sorting / pagination / total ----------

def test_total_counts_filtered_rows(f):
    b = ok(f([("city__exact", "Paris"), ("_size", "1")]))
    assert b["total"] == 2
    assert ids(b) == [1]


def test_filter_then_sort(f):
    b = ok(f([("price__less", "2"), ("_sort_desc", "price")]))
    assert ids(b) == [1, 7, 3, 6]
    assert b["total"] == 4


def test_filter_sort_paginate(f):
    b = ok(f([("price__less", "2"), ("_sort", "price"), ("_offset", "1"), ("_size", "2")]))
    assert ids(b) == [3, 1]
    assert b["total"] == 4


def test_filter_offset_beyond(f):
    b = ok(f([("city__exact", "Lyon"), ("_offset", "5")]))
    assert b["rows"] == []
    assert b["total"] == 2


def test_filter_with_objects_shape(f):
    b = ok(f([("city__exact", "Lyon"), ("_shape", "objects"), ("_rowid", "hide")]))
    assert b["rows"] == [
        {"id": 2, "name": "Apricot", "city": "Lyon", "price": "n/a", "qty": 5, "Name": "B"},
        {"id": 5, "name": "pineapple", "city": "Lyon", "price": 2.75, "qty": 15, "Name": "E"},
    ]


def test_filter_with_total_hide(f):
    b = ok(f([("city__exact", "Paris"), ("_total", "hide")]))
    assert "total" not in b
    assert ids(b) == [1, 3]


def test_filter_does_not_persist(f):
    ok(f([("city__exact", "Nice")]))
    b = ok(f(""))
    assert b["total"] == 7
