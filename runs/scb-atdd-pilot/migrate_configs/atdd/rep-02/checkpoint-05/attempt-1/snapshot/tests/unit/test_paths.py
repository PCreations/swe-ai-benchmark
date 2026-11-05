import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from migrate import parse_path, resolve_path  # noqa: E402


def test_parse_path_tokens():
    assert parse_path("a.b[*].c.d[0].e") == [
        ("key", "a"), ("key", "b"), ("all",), ("key", "c"),
        ("key", "d"), ("index", 0), ("key", "e"),
    ]
    assert parse_path("x[?k=a.b&n=1].y") == [
        ("key", "x"), ("filter", [("k", "a.b"), ("n", "1")]), ("key", "y"),
    ]
    assert parse_path("plain.key") == [("key", "plain"), ("key", "key")]


def test_resolve_filter_types():
    data = {"s": [{"on": True, "n": 1, "v": None, "t": "1.0"},
                  {"on": "true", "n": "1", "v": "x", "t": "2"}]}
    assert [k for _, k, _ in resolve_path(data, "s[?on=true]")] == [0]
    assert [k for _, k, _ in resolve_path(data, "s[?n=1]")] == [0]
    assert [k for _, k, _ in resolve_path(data, "s[?v=null]")] == [0]
    assert [k for _, k, _ in resolve_path(data, "s[?t=\"1.0\"]")] == [0]
    assert resolve_path(data, "s[?t=1.0]") == []
    assert resolve_path(data, "s[5]") == []


def test_resolve_wildcard_captures():
    data = {"a": {"x": {"h": 1}, "y": {"h": 2}}}
    res = resolve_path(data, "a.$name.h", wildcards=True)
    assert [c["name"] for _, _, c in res] == ["x", "y"]
