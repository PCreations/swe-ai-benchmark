"""Acceptance tests for datagate checkpoint 2: pagination, sorting, shape."""
import pytest


def src(remote, name):
    return "%s/files/%s" % (remote, name)


def assert_error(resp, status=400):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def endpoint(client, remote, name):
    r = client.convert(src(remote, name))
    assert r.status == 200, (r.status, r.body)
    return r.json()["endpoint"]


def query(client, remote, name, params):
    """params: list of (key, value) pairs; repeated keys allowed."""
    return client.get(endpoint(client, remote, name), params)


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def ids(body):
    return [r[0] for r in body["rows"]]


# ----------------------------------------------------------------- total

def test_total_present_default(client, remote):
    body = ok(query(client, remote, "many.csv", []))
    assert body["total"] == 150
    assert isinstance(body["total"], int) and not isinstance(body["total"], bool)
    assert len(body["rows"]) == 100


def test_total_small_dataset(client, remote):
    body = ok(query(client, remote, "sortable.csv", []))
    assert body["total"] == 5
    assert len(body["rows"]) == 5


def test_total_unaffected_by_pagination(client, remote):
    body = ok(query(client, remote, "many.csv", [("_size", "10"), ("_offset", "20")]))
    assert body["total"] == 150
    assert len(body["rows"]) == 10


# ----------------------------------------------------------------- pagination

def test_size_limits_rows(client, remote):
    body = ok(query(client, remote, "many.csv", [("_size", "7")]))
    assert ids(body) == [1, 2, 3, 4, 5, 6, 7]


def test_size_larger_than_available_returns_all(client, remote):
    body = ok(query(client, remote, "many.csv", [("_size", "1000")]))
    assert len(body["rows"]) == 150
    assert ids(body) == list(range(1, 151))


def test_size_one(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_size", "1")]))
    assert body["rows"] == [[1, "delta", 30, "Paris"]]


def test_offset_skips_rows(client, remote):
    body = ok(query(client, remote, "many.csv", [("_offset", "5"), ("_size", "3")]))
    assert ids(body) == [6, 7, 8]


def test_offset_default_size_100(client, remote):
    body = ok(query(client, remote, "many.csv", [("_offset", "10")]))
    assert ids(body) == list(range(11, 111))


def test_offset_near_end(client, remote):
    body = ok(query(client, remote, "many.csv", [("_offset", "145")]))
    assert ids(body) == [146, 147, 148, 149, 150]
    assert body["total"] == 150


def test_offset_beyond_end_returns_empty(client, remote):
    body = ok(query(client, remote, "many.csv", [("_offset", "500")]))
    assert body["rows"] == []
    assert body["total"] == 150


def test_offset_zero(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_offset", "0")]))
    assert ids(body) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "", "1.5", " "])
def test_invalid_size(client, remote, bad):
    assert_error(query(client, remote, "many.csv", [("_size", bad)]))


@pytest.mark.parametrize("bad", ["-1", "abc", "", "2.0", "x1"])
def test_invalid_offset(client, remote, bad):
    assert_error(query(client, remote, "many.csv", [("_offset", bad)]))


# ----------------------------------------------------------------- sorting

def test_sort_ascending_numeric(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_sort", "score")]))
    assert ids(body) == [2, 4, 3, 5, 1]


def test_sort_ascending_text(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_sort", "name")]))
    assert [r[1] for r in body["rows"]] == ["alpha", "bravo", "charlie", "delta", "echo"]


def test_sort_desc_numeric_stable(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_sort_desc", "score")]))
    assert ids(body) == [1, 3, 5, 2, 4]


def test_sort_stable_text_ties(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_sort", "city")]))
    assert ids(body) == [2, 5, 4, 1, 3]


def test_sort_desc_text(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_sort_desc", "city")]))
    assert ids(body) == [1, 3, 4, 2, 5]


def test_sort_desc_wins_over_sort(client, remote):
    body = ok(query(client, remote, "sortable.csv",
                    [("_sort", "name"), ("_sort_desc", "score")]))
    assert ids(body) == [1, 3, 5, 2, 4]


def test_sort_desc_wins_reverse_param_order(client, remote):
    body = ok(query(client, remote, "sortable.csv",
                    [("_sort_desc", "id"), ("_sort", "id")]))
    assert ids(body) == [5, 4, 3, 2, 1]


def test_sort_applied_before_pagination(client, remote):
    body = ok(query(client, remote, "many.csv",
                    [("_sort_desc", "id"), ("_size", "3"), ("_offset", "2")]))
    assert ids(body) == [148, 147, 146]
    assert body["total"] == 150


def test_sort_does_not_change_total(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_sort", "score")]))
    assert body["total"] == 5


def test_sort_does_not_mutate_stored_order(client, remote):
    ok(query(client, remote, "sortable.csv", [("_sort_desc", "name")]))
    body = ok(query(client, remote, "sortable.csv", []))
    assert ids(body) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("key", ["_sort", "_sort_desc"])
@pytest.mark.parametrize("value", ["", "nope", "Score"])
def test_sort_invalid_column(client, remote, key, value):
    assert_error(query(client, remote, "sortable.csv", [(key, value)]))


# ----------------------------------------------------------------- shape

def test_shape_default_is_lists(client, remote):
    body = ok(query(client, remote, "sortable.csv", []))
    assert body["columns"] == ["id", "name", "score", "city"]
    assert body["rows"][0] == [1, "delta", 30, "Paris"]
    assert all(isinstance(r, list) for r in body["rows"])


def test_shape_lists_explicit(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_shape", "lists")]))
    assert body["rows"][1] == [2, "alpha", 10, "Lyon"]
    assert "rowid" not in body["columns"]


def test_shape_objects(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_shape", "objects")]))
    assert body["columns"] == ["id", "name", "score", "city"]
    # rowid is the source-file line number; the header occupies line 1.
    assert body["rows"][0] == {"rowid": 2, "id": 1, "name": "delta",
                               "score": 30, "city": "Paris"}
    assert [r["rowid"] for r in body["rows"]] == [2, 3, 4, 5, 6]
    assert body["total"] == 5


def test_shape_objects_rowid_follows_source_after_sort(client, remote):
    body = ok(query(client, remote, "sortable.csv",
                    [("_shape", "objects"), ("_sort", "score")]))
    assert [r["rowid"] for r in body["rows"]] == [3, 5, 4, 6, 2]
    assert [r["id"] for r in body["rows"]] == [2, 4, 3, 5, 1]


def test_shape_objects_rowid_with_offset(client, remote):
    body = ok(query(client, remote, "many.csv",
                    [("_shape", "objects"), ("_offset", "40"), ("_size", "2")]))
    assert body["rows"] == [
        {"rowid": 42, "id": 41, "label": "row41"},
        {"rowid": 43, "id": 42, "label": "row42"},
    ]


@pytest.mark.parametrize("bad", ["", "list", "OBJECTS", "arrays", "array"])
def test_shape_invalid(client, remote, bad):
    assert_error(query(client, remote, "sortable.csv", [("_shape", bad)]))


# ----------------------------------------------------------------- toggles

def test_rowid_hide(client, remote):
    body = ok(query(client, remote, "sortable.csv",
                    [("_shape", "objects"), ("_rowid", "hide")]))
    assert body["rows"][0] == {"id": 1, "name": "delta", "score": 30, "city": "Paris"}
    assert all("rowid" not in r for r in body["rows"])
    assert body["columns"] == ["id", "name", "score", "city"]


def test_rowid_hide_with_lists(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_rowid", "hide")]))
    assert body["rows"][0] == [1, "delta", 30, "Paris"]


def test_total_hide(client, remote):
    body = ok(query(client, remote, "sortable.csv", [("_total", "hide")]))
    assert "total" not in body
    assert ids(body) == [1, 2, 3, 4, 5]


def test_total_hide_objects_keeps_rowid(client, remote):
    body = ok(query(client, remote, "sortable.csv",
                    [("_total", "hide"), ("_shape", "objects")]))
    assert "total" not in body
    assert body["rows"][0]["rowid"] == 2


def test_both_toggles_hidden(client, remote):
    body = ok(query(client, remote, "sortable.csv",
                    [("_total", "hide"), ("_rowid", "hide"), ("_shape", "objects")]))
    assert "total" not in body
    assert body["rows"][4] == {"id": 5, "name": "echo", "score": 20, "city": "Lyon"}


@pytest.mark.parametrize("key", ["_rowid", "_total"])
@pytest.mark.parametrize("bad", ["", "show", "HIDE", "true", "1"])
def test_toggle_invalid_value(client, remote, key, bad):
    assert_error(query(client, remote, "sortable.csv", [(key, bad)]))


# ----------------------------------------------------------------- repeats

@pytest.mark.parametrize("pairs", [
    [("_size", "2"), ("_size", "2")],
    [("_size", "2"), ("_size", "3")],
    [("_offset", "0"), ("_offset", "1")],
    [("_shape", "objects"), ("_shape", "objects")],
    [("_shape", "lists"), ("_shape", "objects")],
    [("_sort", "id"), ("_sort", "id")],
    [("_sort", "id"), ("_sort", "name")],
    [("_sort_desc", "id"), ("_sort_desc", "id")],
    [("_rowid", "hide"), ("_rowid", "hide")],
    [("_total", "hide"), ("_total", "hide")],
])
def test_repeated_control_parameter(client, remote, pairs):
    assert_error(query(client, remote, "sortable.csv", pairs))


def test_combined_controls(client, remote):
    body = ok(query(client, remote, "sortable.csv", [
        ("_sort", "score"), ("_offset", "1"), ("_size", "3"),
        ("_shape", "objects"),
    ]))
    assert body["total"] == 5
    assert body["rows"] == [
        {"rowid": 5, "id": 4, "name": "bravo", "score": 10, "city": "Nice"},
        {"rowid": 4, "id": 3, "name": "charlie", "score": 20, "city": "Paris"},
        {"rowid": 6, "id": 5, "name": "echo", "score": 20, "city": "Lyon"},
    ]


def test_unknown_dataset_still_404_with_controls(client):
    assert_error(client.get("/datasets/doesnotexist", [("_size", "5")]), 404)
