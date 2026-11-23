"""QA round 1 (checkpoint 2): ``rowid`` is the 1-based *source-file* row number.

Row 1 of the source file is the header line, so the first data row has
rowid 2, the second rowid 3, and so on. Sorting and pagination never change
a row's rowid.
"""

from test_controls import get, ok, people, rows150  # noqa: F401 (fixtures)


def test_shape_objects_first_row_rowid_is_2(datagate, people):  # noqa: F811
    body = ok(datagate, people, "_shape=objects")
    assert body["rows"][0]["rowid"] == 2
    assert body["rows"][0]["name"] == "Dave"
    assert "rowid" not in body["columns"]


def test_rowid_sequential_all_rows(datagate, people):  # noqa: F811
    body = ok(datagate, people, "_shape=objects")
    assert [r["rowid"] for r in body["rows"]] == [2, 3, 4, 5, 6]


def test_rowid_ignores_sort(datagate, people):  # noqa: F811
    body = ok(datagate, people, "_shape=objects&_sort_desc=name")
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("Eve", 4), ("Dave", 2), ("Carl", 6), ("Bob", 3), ("Alice", 5),
    ]


def test_rowid_with_offset(datagate, rows150):  # noqa: F811
    body = ok(datagate, rows150, "_shape=objects&_offset=149")
    assert body["rows"] == [{"rowid": 151, "id": 150, "label": "row150"}]
