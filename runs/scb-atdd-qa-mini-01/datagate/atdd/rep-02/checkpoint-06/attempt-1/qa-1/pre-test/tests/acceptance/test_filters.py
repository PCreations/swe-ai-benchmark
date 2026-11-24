"""Acceptance tests for datagate checkpoint 3: column-level filtering.

Fixture data/filterable.csv:

    id,name,score,city,code
    1,Alpha,30,Paris,A1
    2,alphabet,10,Lyon,B2
    3,Charlie,20,Paris,n/a
    4,bravo,-5,Nice,C3
    5,echo,,Lyon,A2
    6,Delta,x7,Paris Nord,D4
"""
import pytest

from conftest import register

NAME = "filterable.csv"


def endpoint(client, remote, name=NAME):
    r = client.convert("%s/files/%s" % (remote, name))
    assert r.status == 200, (r.status, r.body)
    return r.json()["endpoint"]


def query(client, remote, params, name=NAME):
    return client.get(endpoint(client, remote, name), params)


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_error(resp, status=400):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def ids(body):
    return [r[0] for r in body["rows"]]


# ----------------------------------------------------------------- exact

def test_exact_text_match(client, remote):
    body = ok(query(client, remote, [("city", "x"), ("city__exact", "Paris")]))
    assert ids(body) == [1, 3]
    assert body["total"] == 2


def test_exact_is_case_sensitive(client, remote):
    body = ok(query(client, remote, [("name__exact", "alpha")]))
    assert ids(body) == []
    assert body["total"] == 0
    body = ok(query(client, remote, [("name__exact", "Alpha")]))
    assert ids(body) == [1]


def test_exact_is_not_substring(client, remote):
    body = ok(query(client, remote, [("name__exact", "alph")]))
    assert ids(body) == []


def test_exact_on_integer_column(client, remote):
    body = ok(query(client, remote, [("score__exact", "20")]))
    assert ids(body) == [3]


def test_exact_returns_full_rows(client, remote):
    body = ok(query(client, remote, [("code__exact", "C3")]))
    assert body["columns"] == ["id", "name", "score", "city", "code"]
    assert body["rows"] == [[4, "bravo", -5, "Nice", "C3"]]
    assert body["total"] == 1


# ----------------------------------------------------------------- contains

def test_contains_substring(client, remote):
    body = ok(query(client, remote, [("city__contains", "Paris")]))
    assert ids(body) == [1, 3, 6]


def test_contains_is_case_sensitive(client, remote):
    body = ok(query(client, remote, [("name__contains", "lph")]))
    assert ids(body) == [1, 2]
    body = ok(query(client, remote, [("name__contains", "ALPH")]))
    assert ids(body) == []
    body = ok(query(client, remote, [("name__contains", "a")]))
    # Alpha, alphabet, Charlie, bravo, Delta all contain lowercase "a"
    assert ids(body) == [1, 2, 3, 4, 6]


def test_contains_no_match(client, remote):
    body = ok(query(client, remote, [("name__contains", "zzz")]))
    assert body["rows"] == []
    assert body["total"] == 0


# ----------------------------------------------------------------- numeric

def test_less_numeric(client, remote):
    body = ok(query(client, remote, [("score__less", "20")]))
    assert ids(body) == [2, 4]


def test_less_is_strict(client, remote):
    body = ok(query(client, remote, [("score__less", "10")]))
    assert ids(body) == [4]


def test_greater_numeric(client, remote):
    body = ok(query(client, remote, [("score__greater", "10")]))
    assert ids(body) == [1, 3]


def test_greater_is_strict(client, remote):
    body = ok(query(client, remote, [("score__greater", "30")]))
    assert ids(body) == []
    assert body["total"] == 0


def test_numeric_accepts_decimal_and_negative_targets(client, remote):
    body = ok(query(client, remote, [("score__greater", "-5.5")]))
    assert ids(body) == [1, 2, 3, 4]
    body = ok(query(client, remote, [("score__less", "10.5")]))
    assert ids(body) == [2, 4]


def test_numeric_skips_non_numeric_and_empty_stored_values(client, remote):
    # row 5 has an empty score, row 6 has "x7": neither ever matches
    lo = ok(query(client, remote, [("score__less", "1000000")]))
    hi = ok(query(client, remote, [("score__greater", "-1000000")]))
    assert ids(lo) == [1, 2, 3, 4]
    assert ids(hi) == [1, 2, 3, 4]


def test_numeric_on_text_column_matches_nothing(client, remote):
    body = ok(query(client, remote, [("name__greater", "0")]))
    assert ids(body) == []
    assert body["total"] == 0


def test_numeric_compares_numbers_not_strings(client, remote):
    # As strings "9" > "30", numerically 9 < 30.
    body = ok(query(client, remote, [("score__greater", "9")]))
    assert ids(body) == [1, 2, 3]


@pytest.mark.parametrize("key", ["score__less", "score__greater"])
@pytest.mark.parametrize("bad", ["abc", "", "10x", "ten"])
def test_numeric_target_not_numeric(client, remote, key, bad):
    assert_error(query(client, remote, [(key, bad)]))


# ----------------------------------------------------------------- combining

def test_multiple_filters_are_anded(client, remote):
    body = ok(query(client, remote, [("city__contains", "Paris"),
                                     ("score__greater", "15")]))
    assert ids(body) == [1, 3]
    body = ok(query(client, remote, [("city__contains", "Paris"),
                                     ("score__greater", "15"),
                                     ("name__exact", "Charlie")]))
    assert ids(body) == [3]


def test_same_column_different_comparators(client, remote):
    body = ok(query(client, remote, [("score__greater", "5"),
                                     ("score__less", "25")]))
    assert ids(body) == [2, 3]


def test_filters_with_no_overlap_return_empty(client, remote):
    body = ok(query(client, remote, [("city__exact", "Nice"),
                                     ("name__exact", "Alpha")]))
    assert body["rows"] == []
    assert body["total"] == 0


def test_no_filters_returns_everything(client, remote):
    body = ok(query(client, remote, []))
    assert ids(body) == [1, 2, 3, 4, 5, 6]
    assert body["total"] == 6


# ----------------------------------------------------------------- interaction with controls

def test_filter_then_sort(client, remote):
    body = ok(query(client, remote, [("city__contains", "Paris"),
                                     ("_sort", "name")]))
    assert [r[1] for r in body["rows"]] == ["Alpha", "Charlie", "Delta"]
    body = ok(query(client, remote, [("_sort_desc", "score"),
                                     ("score__less", "25")]))
    assert ids(body) == [3, 2, 4]


def test_pagination_on_filtered_sorted_results(client, remote):
    params = [("score__greater", "-100"), ("_sort", "score"),
              ("_size", "2"), ("_offset", "1")]
    body = ok(query(client, remote, params))
    # filtered: ids 1,2,3,4 ; sorted by score: 4(-5),2(10),3(20),1(30)
    assert ids(body) == [2, 3]
    assert body["total"] == 4


def test_total_counts_filtered_rows_before_pagination(client, remote):
    content = b"id,group\n" + b"".join(
        b"%d,%s\n" % (i, b"even" if i % 2 == 0 else b"odd") for i in range(1, 251))
    path = register("/cp3/many_groups.csv", content)
    r = client.convert(remote + path)
    assert r.status == 200, (r.status, r.body)
    ep = r.json()["endpoint"]
    body = ok(client.get(ep, [("group__exact", "even")]))
    assert body["total"] == 125
    assert len(body["rows"]) == 100
    assert ids(body) == list(range(2, 201, 2))
    body = ok(client.get(ep, [("group__exact", "even"), ("_offset", "120")]))
    assert ids(body) == [242, 244, 246, 248, 250]
    assert body["total"] == 125


def test_offset_beyond_filtered_results(client, remote):
    body = ok(query(client, remote, [("city__exact", "Lyon"), ("_offset", "2")]))
    assert body["rows"] == []
    assert body["total"] == 2


def test_filter_with_objects_shape_keeps_source_rowid(client, remote):
    body = ok(query(client, remote, [("city__exact", "Lyon"),
                                     ("_shape", "objects")]))
    assert body["rows"] == [
        {"rowid": 3, "id": 2, "name": "alphabet", "score": 10,
         "city": "Lyon", "code": "B2"},
        {"rowid": 6, "id": 5, "name": "echo", "score": None,
         "city": "Lyon", "code": "A2"},
    ]


def test_filter_with_total_hidden(client, remote):
    body = ok(query(client, remote, [("city__exact", "Lyon"), ("_total", "hide")]))
    assert ids(body) == [2, 5]
    assert "total" not in body


def test_filtering_does_not_mutate_dataset(client, remote):
    ok(query(client, remote, [("city__exact", "Nice")]))
    body = ok(query(client, remote, []))
    assert ids(body) == [1, 2, 3, 4, 5, 6]
    assert body["total"] == 6


# ----------------------------------------------------------------- ignored params

def test_params_without_double_underscore_are_ignored(client, remote):
    body = ok(query(client, remote, [("city", "Nice"), ("foo", "bar"),
                                     ("name_exact", "Alpha")]))
    assert ids(body) == [1, 2, 3, 4, 5, 6]
    assert body["total"] == 6


def test_repeated_non_filter_params_are_ignored(client, remote):
    body = ok(query(client, remote, [("foo", "1"), ("foo", "2")]))
    assert body["total"] == 6


# ----------------------------------------------------------------- errors

@pytest.mark.parametrize("key", ["name__equals", "name__EXACT", "name__lt",
                                 "score__gt", "name__", "score__less_than"])
def test_invalid_comparator(client, remote, key):
    assert_error(query(client, remote, [(key, "1")]))


@pytest.mark.parametrize("key", ["nope__exact", "Name__exact", "CITY__contains",
                                 "scores__less", "id __exact"])
def test_unknown_filter_column(client, remote, key):
    assert_error(query(client, remote, [(key, "1")]))


def test_underscore_prefixed_params_are_not_filters(client, remote):
    # Names beginning with "_" are control params, never filters.
    body = ok(query(client, remote, [("__exact", "1"), ("_name__exact", "x")]))
    assert body["total"] == 6


@pytest.mark.parametrize("pairs", [
    [("name__exact", "Alpha"), ("name__exact", "Alpha")],
    [("name__exact", "Alpha"), ("name__exact", "Charlie")],
    [("score__less", "5"), ("city__exact", "Lyon"), ("score__less", "50")],
])
def test_duplicate_filter_key(client, remote, pairs):
    assert_error(query(client, remote, pairs))


def test_column_matching_is_case_sensitive(client, remote):
    register("/cp3/cased.csv", b"Name,name\nA,b\nC,d\n")
    r = client.convert(remote + "/cp3/cased.csv")
    assert r.status == 200, (r.status, r.body)
    ep = r.json()["endpoint"]
    body = ok(client.get(ep, [("name__exact", "d")]))
    assert body["rows"] == [["C", "d"]]
    body = ok(client.get(ep, [("Name__exact", "A")]))
    assert body["rows"] == [["A", "b"]]

