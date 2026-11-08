"""Acceptance tests for `search` and `names` subcommands (checkpoint 4)."""
from cp4_helpers import make_project, names_cmd, search


def _key(d):
    return (d["name"], d["module_path"], d["line"], d["column"])


def test_search_ranking_exact_prefix_substring(tmp_path):
    make_project(tmp_path, {
        "a.py": "def recalculate():\n    calc_local = 1\n    return calc_local\n",
        "b.py": "class Calculator:\n    pass\n\nCALC = 1\n",
    })
    res = search("calc", tmp_path)
    assert [_key(d) for d in res] == [
        ("CALC", "b.py", 4, 0),
        ("Calculator", "b.py", 1, 6),
        ("recalculate", "a.py", 1, 4),
    ]


def test_search_result_fields(tmp_path):
    make_project(tmp_path, {
        "b.py": 'class Calculator:\n    """Calc doc."""\n    pass\n',
    })
    res = search("Calculator", tmp_path)
    assert len(res) == 1
    d = res[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "b.Calculator"
    assert d["module_path"] == "b.py"
    assert (d["line"], d["column"]) == (1, 6)
    assert d["description"] == "class Calculator"
    assert "docstring" not in d


def test_search_excludes_function_locals(tmp_path):
    make_project(tmp_path, {
        "a.py": "def outer():\n    zebra_local = 1\n    return zebra_local\n",
    })
    assert search("zebra", tmp_path) == []


def test_search_tie_break_by_path_then_line(tmp_path):
    make_project(tmp_path, {
        "z.py": "def widget():\n    pass\n",
        "a.py": "x = 0\n\ndef widget_b():\n    pass\n\ndef widget_a():\n    pass\n",
        "m.py": "WIDGET = 1\n",
    })
    res = search("Widget", tmp_path)
    assert [_key(d) for d in res] == [
        ("WIDGET", "m.py", 1, 0),
        ("widget", "z.py", 1, 4),
        ("widget_b", "a.py", 3, 4),
        ("widget_a", "a.py", 6, 4),
    ]


def test_search_includes_methods_and_subdirs(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "class Box:\n    def open_lid(self):\n        pass\n",
    })
    res = search("open_lid", tmp_path)
    assert [_key(d) for d in res] == [("open_lid", "pkg/mod.py", 2, 8)]
    assert res[0]["type"] == "function"


def test_search_no_match_is_empty(tmp_path):
    make_project(tmp_path, {"a.py": "x = 1\n"})
    assert search("nothinglikethis", tmp_path) == []


NAMES_SRC = (
    "import os\n"
    "from os import path\n"
    "X = 1\n"
    "\n"
    "def f(arg):\n"
    "    local = arg\n"
    "    def inner():\n"
    "        pass\n"
    "    return local\n"
    "\n"
    "class C:\n"
    "    attr = 2\n"
    "    def m(self):\n"
    "        pass\n"
)


def test_names_module_level_only(tmp_path):
    make_project(tmp_path, {"main.py": NAMES_SRC})
    res = names_cmd(tmp_path / "main.py", project=tmp_path)
    assert [(d["name"], d["line"], d["column"]) for d in res] == [
        ("os", 1, 7),
        ("path", 2, 15),
        ("X", 3, 0),
        ("f", 5, 4),
        ("C", 11, 6),
    ]
    by = {d["name"]: d for d in res}
    assert by["f"]["type"] == "function"
    assert by["C"]["type"] == "class"
    assert by["f"]["module_path"] == "main.py"
    assert by["f"]["full_name"] == "main.f"


def test_names_all_scopes(tmp_path):
    make_project(tmp_path, {"main.py": NAMES_SRC})
    res = names_cmd(tmp_path / "main.py", all_scopes=True, project=tmp_path)
    got = [(d["name"], d["line"], d["column"]) for d in res]
    for expected in [("os", 1, 7), ("path", 2, 15), ("X", 3, 0), ("f", 5, 4),
                     ("local", 6, 4), ("inner", 7, 8), ("C", 11, 6),
                     ("attr", 12, 4), ("m", 13, 8)]:
        assert expected in got
    assert got == sorted(got, key=lambda t: (t[1], t[2]))


def test_names_empty_file(tmp_path):
    make_project(tmp_path, {"main.py": ""})
    assert names_cmd(tmp_path / "main.py", project=tmp_path) == []
