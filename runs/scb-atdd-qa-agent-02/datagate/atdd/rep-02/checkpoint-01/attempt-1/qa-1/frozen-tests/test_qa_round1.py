"""QA round 1: header cells are stored verbatim, like data cells."""

from test_datagate import load


def test_preserves_header_and_time_whitespace(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/spaced_header.csv")
    assert p["columns"] == [" name ", "time"]
    assert p["rows"] == [["Alice", " 08:30 "], ["Bob", "09:15"]]


def test_bom_removed_but_header_spaces_kept(datagate, file_server, get):
    _, p = load(get, datagate, file_server + "/spaced_header_bom.csv")
    assert p["columns"] == [" a ", "b "]
    assert p["rows"] == [["x", 1]]
