import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import migrate  # noqa: E402


def test_tokenize_brackets_and_dots_in_filters():
    assert migrate.tokenize_path("a.b[*].c[0][?h=x.y.z&n=1].d") == [
        ("key", "a"),
        ("key", "b"),
        ("wild",),
        ("key", "c"),
        ("index", 0),
        ("filter", [("h", "x.y.z"), ("n", 1)]),
        ("key", "d"),
    ]


def test_filter_typed_values():
    data = {"x": [{"v": True}, {"v": 1}, {"v": None}, {"v": "true"}]}
    keys = lambda p: [k for _, k, _ in migrate.match_path(data, p)]
    assert keys("x[?v=true].v") == ["v"] * 2  # bool True and string "true"
    assert len(migrate.match_path(data, "x[?v=1]")) == 1
    assert len(migrate.match_path(data, "x[?v=null]")) == 1


def test_negative_and_out_of_range_index():
    data = {"x": [1, 2, 3]}
    assert migrate._get_path(data, "x[-1]") == 3
    assert migrate._get_path(data, "x[3]") is migrate._MISSING


def test_remove_directive_prunes_empty_parents():
    data = {"a": {"b": {"c": "p"}}, "z": 1}
    migrate._remove_directive(data, "a.b.c")
    assert data == {"z": 1}
