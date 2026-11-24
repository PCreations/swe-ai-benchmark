from test_datagate import ingest


def test_preserves_header_and_time_whitespace(convert, get, files_base):
    # QA round 1: header cells and time-like text values are stored verbatim,
    # including surrounding whitespace.
    _, body = ingest(convert, get, files_base + "/whitespace.csv")
    assert body["columns"] == [" name ", "time"]
    assert body["rows"] == [["Alice", " 08:30 "], ["Bob", "9:15 "]]
