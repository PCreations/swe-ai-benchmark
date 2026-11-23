"""Acceptance tests for checkpoint 4: `signatures`, `references`, `search`,
`names`, stub (.pyi) support and dynamic parameter inference."""

import json

import pytest

from conftest import run_sith

DEF_KEYS = {"name", "type", "full_name", "module_path", "line", "column",
            "description", "docstring"}
SIG_KEYS = {"name", "params", "index", "description", "docstring"}
REF_KEYS = {"module_path", "line", "column", "is_definition"}


class Project:
    def __init__(self, base):
        self.root = base / "proj"
        self.root.mkdir()
        self.base = base

    def write(self, files):
        for rel, content in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

    def run(self, *args):
        res = run_sith([*args, "--project", str(self.root)], self.base)
        assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
        assert res.stdout.endswith("\n")
        return json.loads(res.stdout)

    def end(self, rel, line=None):
        lines = (self.root / rel).read_text(encoding="utf-8").split("\n")
        if line is None:
            line = len(lines)
        return line, len(lines[line - 1])

    def sigs(self, rel, line=None, col=None):
        l, c = self.end(rel, line)
        if col is not None:
            c = col
        data = self.run("signatures", str(self.root / rel), str(l), str(c))
        assert list(data.keys()) == ["signatures"]
        for s in data["signatures"]:
            assert set(s.keys()) == SIG_KEYS, s
        return data["signatures"]

    def refs(self, rel, line, col, scope=None):
        args = ["references", str(self.root / rel), str(line), str(col)]
        if scope:
            args += ["--scope", scope]
        items = single_list(self.run(*args))
        for r in items:
            assert set(r.keys()) == REF_KEYS, r
        return [(r["module_path"], r["line"], r["column"], r["is_definition"])
                for r in items]

    def search(self, query):
        items = single_list(self.run("search", query))
        for d in items:
            assert set(d.keys()) == DEF_KEYS - {"docstring"}, d
        return items

    def names(self, rel, all_scopes=False):
        args = ["names", str(self.root / rel)]
        if all_scopes:
            args.append("--all-scopes")
        items = single_list(self.run(*args))
        for d in items:
            assert set(d.keys()) >= (DEF_KEYS - {"docstring"}) | {"is_definition"}, d
            assert d["is_definition"] is True
        return items

    def nav(self, cmd, rel, line, col, *flags):
        data = self.run(cmd, str(self.root / rel), str(line), str(col), *flags)
        assert list(data.keys()) == ["definitions"]
        return data["definitions"]


def single_list(data):
    """Output is a JSON object with a single key holding the result list."""
    assert isinstance(data, dict) and len(data) == 1, data
    (items,) = data.values()
    assert isinstance(items, list)
    return items


@pytest.fixture
def proj(tmp_path):
    return Project(tmp_path)


# ---------------------------------------------------------------------------
# signatures
# ---------------------------------------------------------------------------

def test_signature_basic_second_param(proj):
    proj.write({"main.py": "def add(a, b):\n    return a + b\n\nadd(1, "})
    (s,) = proj.sigs("main.py")
    assert s["name"] == "add"
    assert s["params"] == ["a", "b"]
    assert s["index"] == 1
    assert s["description"] == "def add(a, b)"
    assert s["docstring"] == ""


def test_signature_first_param_right_after_paren(proj):
    proj.write({"main.py": "def add(a, b):\n    return a + b\n\nadd("})
    (s,) = proj.sigs("main.py")
    assert s["index"] == 0


def test_signature_cursor_inside_closed_call(proj):
    proj.write({"main.py": "def add(a, b):\n    return a + b\n\nadd(1, 2)\n"})
    (s,) = proj.sigs("main.py", 4, len("add(1, 2"))
    assert s["index"] == 1


def test_signature_annotations_defaults_return(proj):
    proj.write({"main.py": (
        "def f(x: int, y: int = 5, z=3) -> bool:\n"
        '    """F doc."""\n'
        "    return True\n"
        "\n"
        "f(")})
    (s,) = proj.sigs("main.py")
    assert s["params"] == ["x: int", "y: int=5", "z=3"]
    assert s["description"] == "def f(x: int, y: int=5, z=3) -> bool"
    assert s["docstring"] == "F doc."
    assert s["index"] == 0


def test_signature_star_params_rendering(proj):
    proj.write({"main.py": (
        "def g(a, *args: int, **kwargs: str):\n"
        "    pass\n"
        "\n"
        "g(")})
    (s,) = proj.sigs("main.py")
    assert s["params"] == ["a", "*args: int", "**kwargs: str"]
    assert s["description"] == "def g(a, *args: int, **kwargs: str)"


def test_signature_extra_positional_maps_to_args(proj):
    proj.write({"main.py": "def g(a, *args, **kwargs):\n    pass\n\ng(1, 2, 3, "})
    (s,) = proj.sigs("main.py")
    assert s["params"] == ["a", "*args", "**kwargs"]
    assert s["index"] == 1


def test_signature_unknown_keyword_maps_to_kwargs(proj):
    proj.write({"main.py": "def g(a, *args, **kwargs):\n    pass\n\ng(1, zz="})
    (s,) = proj.sigs("main.py")
    assert s["index"] == 2


def test_signature_keyword_maps_to_named_param(proj):
    proj.write({"main.py": "def h(a, b, c):\n    pass\n\nh(1, c="})
    (s,) = proj.sigs("main.py")
    assert s["index"] == 2


def test_signature_extra_positional_without_args_is_null(proj):
    proj.write({"main.py": "def k(a):\n    pass\n\nk(1, 2"})
    (s,) = proj.sigs("main.py")
    assert s["index"] is None


def test_signature_unknown_keyword_without_kwargs_is_null(proj):
    proj.write({"main.py": "def k(a, b):\n    pass\n\nk(1, nope="})
    (s,) = proj.sigs("main.py")
    assert s["index"] is None


def test_signature_method_excludes_self(proj):
    proj.write({"main.py": (
        "class C:\n"
        "    def m(self, x, y=1):\n"
        "        pass\n"
        "\n"
        "C().m(1, ")})
    (s,) = proj.sigs("main.py")
    assert s["name"] == "m"
    assert s["params"] == ["x", "y=1"]
    assert s["description"] == "def m(x, y=1)"
    assert s["index"] == 1


def test_signature_class_constructor(proj):
    proj.write({"main.py": (
        "class Point:\n"
        "    def __init__(self, x, y):\n"
        "        pass\n"
        "\n"
        "Point(1, ")})
    (s,) = proj.sigs("main.py")
    assert s["name"] == "Point"
    assert s["params"] == ["x", "y"]
    assert s["index"] == 1


def test_signature_nested_call_uses_innermost(proj):
    proj.write({"main.py": (
        "def outer(a, b):\n    pass\n"
        "def inner(p, q, r):\n    pass\n"
        "outer(1, inner(1, 2, ")})
    (s,) = proj.sigs("main.py")
    assert s["name"] == "inner"
    assert s["index"] == 2


def test_signature_outside_call_is_empty(proj):
    proj.write({"main.py": "def add(a, b):\n    return a + b\n\nadd(1, 2)\nx = 1\n"})
    assert proj.sigs("main.py", 5, 5) == []


def test_signature_after_closing_paren_is_empty(proj):
    proj.write({"main.py": "def add(a, b):\n    return a + b\n\nadd(1, 2)\n"})
    assert proj.sigs("main.py", 4, len("add(1, 2)")) == []


def test_signature_cross_file(proj):
    proj.write({
        "helper.py": 'def helper_fn(x, y=2):\n    """Helps."""\n    return x\n',
        "main.py": "from helper import helper_fn\nhelper_fn(",
    })
    (s,) = proj.sigs("main.py")
    assert s["name"] == "helper_fn"
    assert s["params"] == ["x", "y=2"]
    assert s["docstring"] == "Helps."
    assert s["index"] == 0


# ---------------------------------------------------------------------------
# references
# ---------------------------------------------------------------------------

def test_references_variable_in_file(proj):
    proj.write({"main.py": "x = 1\nprint(x)\nx = x + 1\n"})
    assert proj.refs("main.py", 2, 6) == [
        ("main.py", 1, 0, True),
        ("main.py", 2, 6, False),
        ("main.py", 3, 0, True),
        ("main.py", 3, 4, False),
    ]


def test_references_function_from_definition(proj):
    proj.write({"main.py": "def foo():\n    pass\n\nfoo()\ny = foo\n"})
    assert proj.refs("main.py", 1, 4) == [
        ("main.py", 1, 4, True),
        ("main.py", 4, 0, False),
        ("main.py", 5, 4, False),
    ]


def test_references_exclude_shadowing_local(proj):
    proj.write({"main.py": (
        "x = 1\n"
        "def f():\n"
        "    x = 2\n"
        "    return x\n"
        "print(x)\n")})
    assert proj.refs("main.py", 5, 6) == [
        ("main.py", 1, 0, True),
        ("main.py", 5, 6, False),
    ]


def test_references_local_variable_only_in_function(proj):
    proj.write({"main.py": (
        "x = 1\n"
        "def f():\n"
        "    x = 2\n"
        "    return x\n"
        "print(x)\n")})
    assert proj.refs("main.py", 4, 11) == [
        ("main.py", 3, 4, True),
        ("main.py", 4, 11, False),
    ]


PROJ_FILES = {
    "helper.py": "def helper_fn():\n    pass\n",
    "main.py": "from helper import helper_fn\nhelper_fn()\n",
    "other.py": "def helper_fn():\n    pass\nhelper_fn()\n",
    "user.py": "import helper\nhelper.helper_fn()\n",
}


def test_references_default_scope_is_file(proj):
    proj.write(PROJ_FILES)
    assert proj.refs("main.py", 2, 0) == [
        ("main.py", 1, 19, True),
        ("main.py", 2, 0, False),
    ]


def test_references_explicit_file_scope(proj):
    proj.write(PROJ_FILES)
    assert proj.refs("main.py", 2, 0, scope="file") == [
        ("main.py", 1, 19, True),
        ("main.py", 2, 0, False),
    ]


def test_references_project_scope_same_symbol_only(proj):
    proj.write(PROJ_FILES)
    assert proj.refs("main.py", 2, 0, scope="project") == [
        ("helper.py", 1, 4, True),
        ("main.py", 1, 19, True),
        ("main.py", 2, 0, False),
        ("user.py", 2, 7, False),
    ]


def test_references_project_scope_from_definition(proj):
    proj.write(PROJ_FILES)
    assert proj.refs("helper.py", 1, 4, scope="project") == [
        ("helper.py", 1, 4, True),
        ("main.py", 1, 19, True),
        ("main.py", 2, 0, False),
        ("user.py", 2, 7, False),
    ]


def test_references_project_paths_relative_in_subdir(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/core.py": "class Engine:\n    pass\n",
        "app/run.py": "from pkg.core import Engine\ne = Engine()\n",
    })
    assert proj.refs("app/run.py", 2, 4, scope="project") == [
        ("app/run.py", 1, 21, True),
        ("app/run.py", 2, 4, False),
        ("pkg/core.py", 1, 6, True),
    ]


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

SEARCH_FILES = {
    "a.py": "def calc():\n    calc_local = 1\n    return calc_local\n",
    "b.py": "class Calculator:\n    pass\n",
    "c.py": "def recalculate():\n    pass\n",
    "d.py": "CALC_MODE = 1\nunrelated = 2\n",
}


def test_search_ranking_and_case_insensitive(proj):
    proj.write(SEARCH_FILES)
    res = proj.search("calc")
    got = [(d["name"], d["module_path"], d["line"]) for d in res]
    assert got == [
        ("calc", "a.py", 1),
        ("Calculator", "b.py", 1),
        ("CALC_MODE", "d.py", 1),
        ("recalculate", "c.py", 1),
    ]


def test_search_uppercase_query(proj):
    proj.write(SEARCH_FILES)
    names = [d["name"] for d in proj.search("CALC")]
    assert names == ["calc", "Calculator", "CALC_MODE", "recalculate"]


def test_search_excludes_function_locals(proj):
    proj.write(SEARCH_FILES)
    names = [d["name"] for d in proj.search("local")]
    assert names == []


def test_search_result_fields(proj):
    proj.write(SEARCH_FILES)
    res = proj.search("Calculator")
    (d,) = res
    assert d["type"] == "class"
    assert d["full_name"] == "b.Calculator"
    assert d["module_path"] == "b.py"
    assert d["line"] == 1 and d["column"] == 6
    assert d["description"] == "class Calculator"


def test_search_no_match(proj):
    proj.write(SEARCH_FILES)
    assert proj.search("zzqqxx") == []


def test_search_nested_package(proj):
    proj.write({"pkg/__init__.py": "", "pkg/deep/__init__.py": "",
                "pkg/deep/mod.py": "def find_me():\n    pass\n"})
    (d,) = proj.search("find_me")
    assert d["module_path"] == "pkg/deep/mod.py"
    assert d["full_name"] == "pkg.deep.mod.find_me"
    assert d["type"] == "function"
    assert d["line"] == 1 and d["column"] == 4


# ---------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------

NAMES_SRC = (
    "import os\n"                 # 1
    "from sys import path\n"      # 2
    "X = 1\n"                     # 3
    "def f(a):\n"                 # 4
    "    local = 2\n"             # 5
    "    return local\n"          # 6
    "class C:\n"                  # 7
    "    attr = 3\n"              # 8
    "    def m(self):\n"          # 9
    "        pass\n"              # 10
)


def test_names_module_level(proj):
    proj.write({"main.py": NAMES_SRC})
    got = [(d["name"], d["line"], d["column"]) for d in proj.names("main.py")]
    assert got == [
        ("os", 1, 7),
        ("path", 2, 16),
        ("X", 3, 0),
        ("f", 4, 4),
        ("C", 7, 6),
    ]


def test_names_types(proj):
    proj.write({"main.py": NAMES_SRC})
    by = {d["name"]: d for d in proj.names("main.py")}
    assert by["f"]["type"] == "function"
    assert by["C"]["type"] == "class"
    assert by["f"]["module_path"] == "main.py"
    assert by["C"]["full_name"] == "main.C"


def test_names_all_scopes(proj):
    proj.write({"main.py": NAMES_SRC})
    res = proj.names("main.py", all_scopes=True)
    got = [(d["name"], d["line"], d["column"]) for d in res]
    assert got == sorted(got, key=lambda t: (t[1], t[2]))
    for item in [("os", 1, 7), ("path", 2, 16), ("X", 3, 0), ("f", 4, 4),
                 ("local", 5, 4), ("C", 7, 6), ("attr", 8, 4), ("m", 9, 8)]:
        assert item in got
    # usages are not definitions
    assert ("local", 6, 11) not in got


# ---------------------------------------------------------------------------
# stub files
# ---------------------------------------------------------------------------

FOO_PY = (
    "def area(w, h):\n"
    "    return w * h\n"
    "\n"
    "def make():\n"
    "    return 1\n"
)
FOO_PYI = (
    "def area(w: float, h: float) -> float: ...\n"
    "def make() -> str: ...\n"
    "def stub_only() -> int: ...\n"
)


def test_stub_adjacent_signature_annotations(proj):
    proj.write({"foo.py": FOO_PY, "foo.pyi": FOO_PYI,
                "main.py": "from foo import area\narea(1, "})
    (s,) = proj.sigs("main.py")
    assert s["params"] == ["w: float", "h: float"]
    assert s["description"] == "def area(w: float, h: float) -> float"
    assert s["index"] == 1


def test_stub_return_type_overrides_inference(proj):
    proj.write({"foo.py": FOO_PY, "foo.pyi": FOO_PYI,
                "main.py": "from foo import make\nx = make()\nx\n"})
    (d,) = proj.nav("infer", "main.py", 3, 0)
    assert d["type"] == "instance"
    assert d["name"] == "str"


def test_stubs_directory_module(proj):
    proj.write({"foo.py": FOO_PY, "stubs/foo.pyi": FOO_PYI,
                "main.py": "from foo import make\nx = make()\nx\n"})
    (d,) = proj.nav("infer", "main.py", 3, 0)
    assert d["name"] == "str"


def test_stubs_directory_package_init(proj):
    proj.write({"foo/__init__.py": FOO_PY, "stubs/foo/__init__.pyi": FOO_PYI,
                "main.py": "from foo import area\narea("})
    (s,) = proj.sigs("main.py")
    assert s["params"] == ["w: float", "h: float"]


def test_stub_goto_still_navigates_to_source(proj):
    proj.write({"foo.py": FOO_PY, "foo.pyi": FOO_PYI,
                "main.py": "import foo\nfoo.area\n"})
    (d,) = proj.nav("goto", "main.py", 2, 4)
    assert d["module_path"] == "foo.py"
    assert d["line"] == 1 and d["column"] == 4


def test_stub_goto_stub_only_definition(proj):
    proj.write({"foo.py": FOO_PY, "foo.pyi": FOO_PYI,
                "main.py": "import foo\nfoo.stub_only\n"})
    (d,) = proj.nav("goto", "main.py", 2, 4)
    assert d["module_path"] == "foo.pyi"
    assert d["line"] == 3 and d["column"] == 4


def test_stub_attribute_completion_uses_annotation(proj):
    proj.write({
        "box.py": "class Box:\n    def __init__(self):\n        self.size = compute()\n",
        "box.pyi": "class Box:\n    size: int\n    def __init__(self) -> None: ...\n",
        "main.py": "from box import Box\nb = Box()\nb.size.bit_",
    })
    l, c = proj.end("main.py")
    data = proj.run("complete", str(proj.root / "main.py"), str(l), str(c))
    names = [x["name"] for x in data["completions"]]
    assert "bit_length" in names


# ---------------------------------------------------------------------------
# dynamic parameter inference
# ---------------------------------------------------------------------------

def test_dynamic_param_inference_from_call_site(proj):
    proj.write({"main.py": "def ident(x):\n    return x\n\nident(1)\n"})
    defs = proj.nav("infer", "main.py", 2, 11)
    assert [(d["type"], d["name"]) for d in defs] == [("instance", "int")]


def test_dynamic_param_inference_not_used_when_annotated(proj):
    proj.write({"main.py": "def ident(x: str):\n    return x\n\nident(1)\n"})
    defs = proj.nav("infer", "main.py", 2, 11)
    assert [(d["type"], d["name"]) for d in defs] == [("instance", "str")]


def test_dynamic_param_inference_ignores_other_files(proj):
    proj.write({
        "lib.py": "def ident(x):\n    return x\n",
        "main.py": "from lib import ident\nident(1)\n",
    })
    assert proj.nav("infer", "lib.py", 2, 11) == []


def test_signature_multiline_call_keyword(proj):
    proj.write({"main.py": "def h(a, b, c):\n    pass\n\nh(1,\n  c="})
    (s,) = proj.sigs("main.py")
    assert s["name"] == "h"
    assert s["index"] == 2


def test_signature_overloads_return_multiple(proj):
    proj.write({"main.py": (
        "from typing import overload\n"
        "@overload\n"
        "def f(a: int) -> int: ...\n"
        "@overload\n"
        "def f(a: str) -> str: ...\n"
        "def f(a):\n"
        "    return a\n"
        "f(")})
    sigs = proj.sigs("main.py")
    assert [s["description"] for s in sigs] == ["def f(a: int) -> int",
                                                "def f(a: str) -> str"]
