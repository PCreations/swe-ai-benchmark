"""QA round 1: `rowid` is the 1-based source-file row number.

The header line is source row 1, so the first data row has rowid 2.
"""
from test_controls import ok, big, srt  # noqa: F401  (fixtures)


def test_qa_shape_objects_includes_rowid(server, srt):
    body = ok(server, srt, [("_shape", "objects"), ("_size", "1")])
    assert "rowid" not in body["columns"]
    assert body["rows"][0]["id"] == 1
    assert body["rows"][0]["rowid"] == 2


def test_qa_rowid_ignores_sort(server, srt):
    # sortme.csv: header line 1, "delta" line 2, "alpha" line 3.
    body = ok(server, srt, [("_shape", "objects"), ("_sort", "name"), ("_size", "1")])
    assert body["rows"][0]["name"] == "alpha"
    assert body["rows"][0]["rowid"] == 3


def test_qa_rowid_ignores_sort_desc(server, srt):
    body = ok(server, srt, [("_shape", "objects"), ("_sort_desc", "score")])
    assert [(r["name"], r["rowid"]) for r in body["rows"]] == [
        ("echo", 6), ("delta", 2), ("charlie", 4), ("alpha", 3), ("bravo", 5),
    ]


def test_qa_rowid_sequential_all_rows(server, srt):
    body = ok(server, srt, [("_shape", "objects")])
    assert [r["rowid"] for r in body["rows"]] == [2, 3, 4, 5, 6]


def test_qa_rowid_last_row_with_offset(server, big):
    body = ok(server, big, [("_shape", "objects"), ("_offset", "149")])
    assert body["rows"] == [{"n": 150, "label": "row150", "rowid": 151}]
