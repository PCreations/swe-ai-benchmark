"""Checkpoint 4: `search` and `names` subcommands."""
from _cp4_helpers import make, search, names_cmd


SEARCH_PROJECT = {
    "a.py": '''\
def recalc():
    calc_local = 1
    return calc_local


def calculate():
    pass
''',
    "b.py": '''\
class Calculator:
    def calc_method(self):
        inner_calc = 2
        return inner_calc


calc = 3
''',
    "c.py": '''\
CALC_LIMIT = 10
unrelated = 1
''',
}


def test_search_ranking_exact_prefix_substring(tmp_path):
    make(tmp_path, SEARCH_PROJECT)
    res = search(tmp_path, "calc")
    got = [(r["name"], r["module_path"], r["line"]) for r in res]
    exact = [g for g in got if g[0].lower() == "calc"]
    assert exact == [("calc", "b.py", 7)]
    assert got[0] == ("calc", "b.py", 7)
    prefix = [g for g in got if g[0].lower().startswith("calc")
              and g[0].lower() != "calc"]
    substr = [g for g in got if not g[0].lower().startswith("calc")]
    # groups are contiguous and ordered exact, prefix, substring
    assert got == exact + prefix + substr
    assert prefix == sorted(prefix, key=lambda g: (g[1], g[2]))
    assert substr == sorted(substr, key=lambda g: (g[1], g[2]))
    assert ("calculate", "a.py", 6) in prefix
    assert ("Calculator", "b.py", 1) in prefix
    assert ("CALC_LIMIT", "c.py", 1) in prefix
    assert ("recalc", "a.py", 1) in substr


def test_search_excludes_function_locals(tmp_path):
    make(tmp_path, SEARCH_PROJECT)
    names = [r["name"] for r in search(tmp_path, "calc")]
    assert "calc_local" not in names
    assert "inner_calc" not in names
    assert "unrelated" not in names


def test_search_is_case_insensitive(tmp_path):
    make(tmp_path, SEARCH_PROJECT)
    names = {r["name"] for r in search(tmp_path, "CALCUL")}
    assert names == {"calculate", "Calculator"}


def test_search_result_fields(tmp_path):
    make(tmp_path, SEARCH_PROJECT)
    res = search(tmp_path, "calculate")
    assert len(res) == 1
    r = res[0]
    assert r["name"] == "calculate"
    assert r["type"] == "function"
    assert r["full_name"] == "a.calculate"
    assert r["module_path"] == "a.py"
    assert (r["line"], r["column"]) == (6, 4)


def test_search_class_result(tmp_path):
    make(tmp_path, SEARCH_PROJECT)
    res = search(tmp_path, "calculator")
    assert [(r["name"], r["type"], r["line"], r["column"]) for r in res] == \
        [("Calculator", "class", 1, 6)]


def test_search_no_match_is_empty(tmp_path):
    make(tmp_path, SEARCH_PROJECT)
    assert search(tmp_path, "zzzqqq") == []


def test_search_subdirectory_module_path(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/deep.py": "def widget_factory():\n    pass\n",
    })
    res = search(tmp_path, "widget")
    assert [(r["name"], r["module_path"], r["full_name"]) for r in res] == \
        [("widget_factory", "pkg/deep.py", "pkg.deep.widget_factory")]


NAMES_SRC = '''\
import os
from collections import OrderedDict as OD
LIMIT = 5


def outer(arg):
    local_var = arg

    def nested():
        pass
    return local_var


class Thing:
    attr = 1

    def method(self):
        self.x = 2
'''


def test_names_module_level_only(tmp_path):
    make(tmp_path, {"m.py": NAMES_SRC})
    res = names_cmd(tmp_path, "m.py")
    got = [(r["name"], r["line"], r["column"]) for r in res]
    assert got == [
        ("os", 1, 7),
        ("OD", 2, 39),
        ("LIMIT", 3, 0),
        ("outer", 6, 4),
        ("Thing", 14, 6),
    ]
    for r in res:
        assert r["module_path"] == "m.py"


def test_names_types(tmp_path):
    make(tmp_path, {"m.py": NAMES_SRC})
    by = {r["name"]: r for r in names_cmd(tmp_path, "m.py")}
    assert by["outer"]["type"] == "function"
    assert by["Thing"]["type"] == "class"
    assert by["os"]["type"] == "module"


def test_names_all_scopes(tmp_path):
    make(tmp_path, {"m.py": NAMES_SRC})
    res = names_cmd(tmp_path, "m.py", all_scopes=True)
    got = [(r["name"], r["line"], r["column"]) for r in res]
    assert got == sorted(got, key=lambda g: (g[1], g[2]))
    for item in [("os", 1, 7), ("OD", 2, 39), ("LIMIT", 3, 0),
                 ("outer", 6, 4), ("local_var", 7, 4), ("nested", 9, 8),
                 ("Thing", 14, 6), ("attr", 15, 4), ("method", 17, 8)]:
        assert item in got, item


def test_names_empty_file(tmp_path):
    make(tmp_path, {"m.py": ""})
    assert names_cmd(tmp_path, "m.py") == []
