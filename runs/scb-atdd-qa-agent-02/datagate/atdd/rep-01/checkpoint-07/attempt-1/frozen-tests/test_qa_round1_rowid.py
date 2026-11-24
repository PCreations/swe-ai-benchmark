"""QA round 1: rowid is the 1-based source-file row number (header = row 1)."""
import pytest


@pytest.fixture
def people(client, csv_base):
    status, _, body = client.convert(csv_base + "/people.csv")
    assert status == 200, body
    return body["endpoint"]


def _get(client, endpoint, params):
    status, _, body = client.get(endpoint, params)
    assert status == 200, body
    assert body["ok"] is True
    return body


def test_shape_objects_rowid_counts_header_line(client, people):
    body = _get(client, people, {"_shape": "objects"})
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("Alice", 2), ("Bob", 3), ("Charlie", 4), ("Diana", 5), ("Eve", 6),
    ]
    assert "rowid" not in body["columns"]


def test_rowid_sequential_all_rows_start_at_two(client, people):
    body = _get(client, people, {"_shape": "objects"})
    assert [r["rowid"] for r in body["rows"]] == list(range(2, 7))


def test_rowid_ignores_sort_and_size(client, people):
    body = _get(client, people, {"_shape": "objects", "_sort": "age", "_size": "2"})
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("Bob", 3), ("Diana", 5),
    ]


def test_rowid_ignores_sort_desc_and_offset(client, people):
    body = _get(client, people,
                {"_shape": "objects", "_sort_desc": "age", "_offset": "1", "_size": "2"})
    # desc by age, stable: Charlie(35), Alice(30), Eve(30), Bob(25), Diana(25)
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("Alice", 2), ("Eve", 6),
    ]
