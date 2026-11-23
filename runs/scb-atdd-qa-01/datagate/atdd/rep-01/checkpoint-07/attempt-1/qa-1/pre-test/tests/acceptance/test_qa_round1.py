"""QA round 1: header names and time-like values keep surrounding whitespace.

The spec says the endpoint "returns stored rows and columns, in source order"
and that time-like values "remain text"; nothing allows trimming header names.
"""

from test_datagate import fetch, ingest


def test_preserves_header_and_time_whitespace(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/whitespace.csv"))
    assert body["columns"] == [" name ", "time"]
    assert body["rows"] == [["Alice", " 08:30"], ["Bob", "9:15 "]]


def test_preserves_header_whitespace_semicolon(datagate, source_base):
    body = fetch(datagate, ingest(datagate, f"{source_base}/whitespace_semi.csv"))
    assert body["columns"] == [" name ", " time "]
    assert body["rows"] == [["Alice", " 08:30 "]]
