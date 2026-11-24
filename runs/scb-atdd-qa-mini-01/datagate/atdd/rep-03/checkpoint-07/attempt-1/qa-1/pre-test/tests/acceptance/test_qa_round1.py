from test_datagate import ingest


def test_preserves_header_and_time_whitespace(convert, get, files_base):
    # QA round 1: header cells and time-like text values are stored verbatim,
    # including surrounding whitespace.
    _, body = ingest(convert, get, files_base + "/whitespace.csv")
    assert body["columns"] == [" name ", "time"]
    assert body["rows"] == [["Alice", " 08:30 "], ["Bob", "9:15 "]]


# QA round 1 (checkpoint: pagination/sorting/response controls):
# `rowid` is the 1-based *source-file* row number. The header occupies source
# row 1, so data rows of sortable.csv carry rowids 2..6.

def _objects(get, endpoint, params):
    params = dict(params, _shape="objects")
    resp = get(endpoint, params)
    assert resp.status == 200, resp.body
    return resp.json()["rows"]


def test_qa1_shape_objects_first_row_rowid_is_2(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/sortable.csv")
    rows = _objects(get, endpoint, {})
    assert rows[0] == {"rowid": 2, "id": 1, "name": "Carol", "score": 20}


def test_qa1_rowid_sequential_all_rows(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/sortable.csv")
    rows = _objects(get, endpoint, {})
    assert [r["rowid"] for r in rows] == [2, 3, 4, 5, 6]


def test_qa1_rowid_ignores_sort(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/sortable.csv")
    rows = _objects(get, endpoint, {"_sort": "name"})
    # Alice is the 2nd data row -> source row 3.
    assert [(r["rowid"], r["name"]) for r in rows] == [
        (3, "Alice"), (4, "Bob"), (2, "Carol"), (5, "Dave"), (6, "Eve"),
    ]


def test_qa1_rowid_with_offset_and_sort_desc(convert, get, files_base):
    endpoint, _ = ingest(convert, get, files_base + "/many.csv")
    rows = _objects(get, endpoint, {"_sort_desc": "n", "_size": "2", "_offset": "0"})
    assert rows == [
        {"rowid": 151, "n": 150, "label": "row150"},
        {"rowid": 150, "n": 149, "label": "row149"},
    ]
