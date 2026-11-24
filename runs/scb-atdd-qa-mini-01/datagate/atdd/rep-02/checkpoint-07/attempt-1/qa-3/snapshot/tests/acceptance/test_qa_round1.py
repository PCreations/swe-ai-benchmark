"""QA round 1: header cells and time-like values keep their whitespace verbatim."""
from conftest import register


def _load(client, remote, path, content):
    register(path, content)
    return client.load(remote + path)


def test_preserves_header_and_time_whitespace(client, remote):
    data = _load(client, remote, "/qa1/ws_header_time.csv",
                 b" name ,time\nAlice, 08:30\nBob,9:15 \n")
    assert data["columns"] == [" name ", "time"]
    assert data["rows"] == [["Alice", " 08:30"], ["Bob", "9:15 "]]


def test_preserves_header_whitespace_semicolon(client, remote):
    data = _load(client, remote, "/qa1/ws_header_semi.csv",
                 b"  id;  label  \n1;x\n2;y\n")
    assert data["columns"] == ["  id", "  label  "]
    assert data["rows"] == [[1, "x"], [2, "y"]]
