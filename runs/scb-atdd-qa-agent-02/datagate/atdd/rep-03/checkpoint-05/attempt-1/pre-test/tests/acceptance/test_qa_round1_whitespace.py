"""QA round 1: the service never trims headers or text values.

Whitespace around a value only matters for number detection and never
changes stored text. Header names are returned exactly as in the source.
"""
from test_datagate import load


def test_preserves_header_and_time_whitespace(dg, files_base):
    data = load(dg, files_base + "/wsheader.csv")
    assert data["columns"] == [" name ", "time"]
    assert data["rows"] == [["Alice", " 08:30 "], ["Bob", "09:15"]]


def test_preserves_header_whitespace_semicolon(dg, files_base):
    data = load(dg, files_base + "/wsheader_semicolon.csv")
    assert data["columns"] == ["  city ", "zone ", " code"]
    assert data["rows"] == [["Paris", " Europe ", 75]]


def test_header_whitespace_kept_while_padded_numbers_detected(dg, files_base):
    data = load(dg, files_base + "/wsnumber.csv")
    assert data["columns"] == ["id ", " label"]
    assert data["rows"] == [[7, " x "]]
