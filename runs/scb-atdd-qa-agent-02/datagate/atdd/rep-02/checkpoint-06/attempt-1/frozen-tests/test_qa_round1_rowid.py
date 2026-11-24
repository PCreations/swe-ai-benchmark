"""QA round 1 (checkpoint 2): rowid is the 1-based source-file row number.

The header line is row 1, so the first data row has rowid 2. rowid stays
tied to the row's original position regardless of sorting or pagination.
"""

import pytest

from test_controls import endpoint_for, ok

COLS = ["name", "age", "city"]
PEOPLE = [
    ["Alice", 30, "Portland"],
    ["Bob", 25, "Seattle"],
    ["Charlie", 35, "Portland"],
    ["Diana", 25, "Austin"],
    ["Eve", 30, "Seattle"],
]


@pytest.fixture
def people(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/people.csv")


def obj(rowid, r):
    return {"rowid": rowid, "name": r[0], "age": r[1], "city": r[2]}


def test_shape_objects_rowid_is_source_file_row_number(get, people):
    p = ok(get, people, "_shape=objects")
    assert p["columns"] == COLS
    assert [r["rowid"] for r in p["rows"]] == [2, 3, 4, 5, 6]
    assert p["rows"] == [obj(i + 2, r) for i, r in enumerate(PEOPLE)]


def test_rowid_tied_to_source_position_after_sort_and_size(get, people):
    p = ok(get, people, "_shape=objects&_sort=age&_size=2")
    assert p["columns"] == COLS
    assert p["rows"] == [obj(3, PEOPLE[1]), obj(5, PEOPLE[3])]
    assert p["total"] == 5


def test_rowid_sequential_for_all_rows_of_large_file(get, many):
    p = ok(get, many, "_shape=objects&_size=250")
    assert [r["rowid"] for r in p["rows"]] == list(range(2, 252))
    assert all(r["rowid"] == r["idx"] + 1 for r in p["rows"])


def test_rowid_with_desc_sort_and_offset(get, people):
    p = ok(get, people, "_shape=objects&_sort_desc=age&_offset=1&_size=2")
    # desc by age (stable): Charlie35, Alice30, Eve30, Bob25, Diana25
    assert p["rows"] == [obj(2, PEOPLE[0]), obj(6, PEOPLE[4])]


@pytest.fixture
def many(datagate, file_server, get):
    return datagate + endpoint_for(get, datagate, file_server + "/many.csv")
