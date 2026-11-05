"""Checkpoint 4: `search` and `names` subcommands."""
from cp4_helpers import proj  # noqa: F401


def setup_search(proj):
    proj.write(
        "a.py",
        "class Calculator:\n"            # 1
        "    def recalculate(self):\n"   # 2
        "        calc_local = 1\n"       # 3
        "        def calc_nested():\n"   # 4
        "            pass\n"             # 5
        "\n",
    )
    proj.write(
        "b.py",
        "def calc():\n"                  # 1
        "    pass\n"                     # 2
        "CALC_MODE = 1\n"                # 3
        "unrelated = 2\n",               # 4
    )


def test_search_ranking_and_fields(proj):
    setup_search(proj)
    res = proj.search("calc")
    got = [(d["name"], d["module_path"], d["line"]) for d in res]
    assert got == [
        ("calc", "b.py", 1),
        ("Calculator", "a.py", 1),
        ("CALC_MODE", "b.py", 3),
        ("recalculate", "a.py", 2),
    ]
    calc = res[0]
    assert calc["type"] == "function"
    assert calc["column"] == 4
    assert calc["full_name"] == "b.calc"
    assert res[1]["type"] == "class"
    assert res[1]["column"] == 6


def test_search_case_insensitive(proj):
    setup_search(proj)
    got = [d["name"] for d in proj.search("CALCULATOR")]
    assert got == ["Calculator"]


def test_search_excludes_function_locals(proj):
    setup_search(proj)
    got = [d["name"] for d in proj.search("local")]
    assert got == []
    assert [d["name"] for d in proj.search("nested")] == []


def test_search_no_match(proj):
    setup_search(proj)
    assert proj.search("zzzqqq") == []


def test_search_subpackage_path(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "X = 1\n\ndef finder():\n    pass\n")
    res = proj.search("finder")
    assert len(res) == 1
    assert res[0]["module_path"] == "pkg/mod.py"
    assert res[0]["line"] == 3


NAMES_SRC = (
    "import os\n"                 # 1
    "from sys import path\n"      # 2
    "X = 1\n"                     # 3
    "def f(a):\n"                 # 4
    "    y = 2\n"                 # 5
    "    return y\n"              # 6
    "class C:\n"                  # 7
    "    attr = 3\n"              # 8
    "    def m(self):\n"          # 9
    "        pass\n"              # 10
)


def test_names_module_level(proj):
    proj.write("main.py", NAMES_SRC)
    res = proj.names("main.py")
    got = [(d["name"], d["line"], d["column"]) for d in res]
    assert got == [
        ("os", 1, 7),
        ("path", 2, 16),
        ("X", 3, 0),
        ("f", 4, 4),
        ("C", 7, 6),
    ]
    f = [d for d in res if d["name"] == "f"][0]
    assert f["type"] == "function"
    assert f["module_path"] == "main.py"
    c = [d for d in res if d["name"] == "C"][0]
    assert c["type"] == "class"


def test_names_all_scopes(proj):
    proj.write("main.py", NAMES_SRC)
    res = proj.names("main.py", "--all-scopes")
    got = [(d["name"], d["line"], d["column"]) for d in res]
    for item in [("os", 1, 7), ("X", 3, 0), ("f", 4, 4), ("y", 5, 4),
                 ("C", 7, 6), ("attr", 8, 4), ("m", 9, 8)]:
        assert item in got
    assert got == sorted(got, key=lambda t: (t[1], t[2]))
