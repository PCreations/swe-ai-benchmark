"""QA round (checkpoint 2): rowid is the 1-based source-file row number.

The header line is row 1, so the first data row has rowid 2. Sorting and
pagination never change a row's rowid.
"""
import pytest

from test_datagate import convert_ok

COLUMNS = ["name", "age", "city"]


@pytest.fixture
def people_ep(dg, files_base):
    return convert_ok(dg, files_base + "/people.csv")


def get_ok(dg, ep, params):
    status, _, data = dg.request(ep, params)
    assert status == 200, (status, data)
    assert data["ok"] is True
    return data


def test_shape_objects_rowid_counts_header(dg, people_ep):
    data = get_ok(dg, people_ep, [("_shape", "objects")])
    assert data["columns"] == COLUMNS
    assert data["rows"] == [
        {"rowid": 2, "name": "Alice", "age": 30, "city": "Portland"},
        {"rowid": 3, "name": "Bob", "age": 25, "city": "Seattle"},
        {"rowid": 4, "name": "Charlie", "age": 35, "city": "Portland"},
        {"rowid": 5, "name": "Diana", "age": 25, "city": "Austin"},
        {"rowid": 6, "name": "Eve", "age": 30, "city": "Seattle"},
    ]


def test_rowid_sequential_all_rows(dg, people_ep):
    data = get_ok(dg, people_ep, [("_shape", "objects")])
    assert [r["rowid"] for r in data["rows"]] == [2, 3, 4, 5, 6]


def test_rowid_ignores_sort_and_size(dg, people_ep):
    data = get_ok(dg, people_ep, [("_shape", "objects"), ("_sort", "age"), ("_size", "2")])
    assert [(r["name"], r["rowid"]) for r in data["rows"]] == [("Bob", 3), ("Diana", 5)]
    assert data["columns"] == COLUMNS
    assert data["total"] == 5


def test_rowid_ignores_sort_desc_and_offset(dg, people_ep):
    data = get_ok(dg, people_ep, [("_shape", "objects"), ("_sort_desc", "age"), ("_offset", "1"), ("_size", "2")])
    # desc stable: Charlie(35), Alice(30), Eve(30), Bob(25), Diana(25)
    assert [(r["name"], r["rowid"]) for r in data["rows"]] == [("Alice", 2), ("Eve", 6)]


def test_rowid_hide_still_removes_rowid(dg, people_ep):
    data = get_ok(dg, people_ep, [("_shape", "objects"), ("_rowid", "hide")])
    assert data["columns"] == COLUMNS
    assert all("rowid" not in r for r in data["rows"])
    assert data["rows"][0] == {"name": "Alice", "age": 30, "city": "Portland"}
