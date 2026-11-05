"""Acceptance tests for checkpoint 4: signatures, references, search, names, stubs."""
import json

import pytest

from conftest import CURSOR, run_sith

C = CURSOR

DEF_FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
              "description", "docstring"}


# ---------------------------------------------------------------- helpers

def write_files(root, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def place(root, source, rel="main.py"):
    assert source.count(C) == 1
    idx = source.index(C)
    before = source[:idx]
    line = before.count("\n") + 1
    col = len(before.split("\n")[-1])
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source.replace(C, ""), encoding="utf-8")
    return path, line, col


def ok_json(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    data = json.loads(out)
    assert out == json.dumps(data, separators=(",", ":")) + "\n"
    return data


def only_list(data):
    """The output is a single-key object whose value is the result list."""
    assert isinstance(data, dict) and len(data) == 1, data
    (value,) = data.values()
    assert isinstance(value, list)
    return value


def at_cursor(root, command, source, *extra, rel="main.py"):
    path, line, col = place(root, source, rel)
    return ok_json(run_sith(command, path, line, col, *extra))


def signatures(root, source, *extra, rel="main.py"):
    data = at_cursor(root, "signatures", source, *extra, rel=rel)
    assert list(data.keys()) == ["signatures"]
    assert isinstance(data["signatures"], list)
    return data["signatures"]


def sig1(root, source, *extra, rel="main.py"):
    sigs = signatures(root, source, *extra, rel=rel)
    assert len(sigs) == 1, sigs
    s = sigs[0]
    assert {"name", "params", "index", "description", "docstring"} <= set(s)
    return s


def references(root, source, *extra, rel="main.py"):
    return only_list(at_cursor(root, "references", source, *extra, rel=rel))


def refkeys(refs):
    return [(r["module_path"], r["line"], r["column"], r["is_definition"]) for r in refs]


def search(root, query, *extra):
    return only_list(ok_json(run_sith("search", query, "--project", root, *extra)))


def names_cmd(path, *extra):
    return only_list(ok_json(run_sith("names", path, *extra)))


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    return r


# ================================================================ signatures

ADD = "def add(a, b):\n    return a + b\n\n"


def test_signatures_basic_second_param(root):
    s = sig1(root, ADD + "add(1, " + C + ")\n")
    assert s["name"] == "add"
    assert s["params"] == ["a", "b"]
    assert s["index"] == 1
    assert s["description"] == "def add(a, b)"
    assert s["docstring"] == ""


def test_signatures_first_param_empty_args(root):
    s = sig1(root, ADD + "add(" + C + ")\n")
    assert s["index"] == 0


def test_signatures_unclosed_call(root):
    s = sig1(root, ADD + "add(1, " + C + "\n")
    assert s["name"] == "add"
    assert s["index"] == 1


def test_signatures_output_is_compact_json(root):
    path, line, col = place(root, ADD + "add(" + C + ")\n")
    proc = run_sith("signatures", path, line, col)
    data = ok_json(proc)
    assert list(data.keys()) == ["signatures"]


def test_signatures_param_rendering_and_return_annotation(root):
    src = ("def f(x: int, y: int = 5, z=3, *args: str, **kwargs: float) -> bool:\n"
           "    return True\n\n"
           "f(" + C + ")\n")
    s = sig1(root, src)
    assert s["name"] == "f"
    assert s["params"] == ["x: int", "y: int=5", "z=3", "*args: str", "**kwargs: float"]
    assert s["description"] == \
        "def f(x: int, y: int=5, z=3, *args: str, **kwargs: float) -> bool"
    assert s["index"] == 0


def test_signatures_bare_star_forms(root):
    s = sig1(root, "def g(*args, **kwargs):\n    pass\n\ng(" + C + ")\n")
    assert s["params"] == ["*args", "**kwargs"]
    assert s["description"] == "def g(*args, **kwargs)"


def test_signatures_docstring(root):
    src = 'def h(a):\n    """Do the thing."""\n    return a\n\nh(' + C + ")\n"
    s = sig1(root, src)
    assert s["docstring"] == "Do the thing."


def test_signatures_keyword_argument_maps_to_param(root):
    src = "def f(a, b, c):\n    pass\n\nf(1, c=" + C + ")\n"
    assert sig1(root, src)["index"] == 2


def test_signatures_keyword_argument_name_being_typed(root):
    src = "def f(a, b, c):\n    pass\n\nf(b=2, a=" + C + ")\n"
    assert sig1(root, src)["index"] == 0


def test_signatures_extra_positional_maps_to_star_args(root):
    src = "def f(a, *args, **kw):\n    pass\n\nf(1, 2, 3, " + C + ")\n"
    assert sig1(root, src)["index"] == 1


def test_signatures_extra_positional_without_star_args_is_null(root):
    src = "def f(a, b):\n    pass\n\nf(1, 2, " + C + ")\n"
    assert sig1(root, src)["index"] is None


def test_signatures_unknown_keyword_maps_to_kwargs(root):
    src = "def f(a, *args, **kw):\n    pass\n\nf(1, zzz=" + C + ")\n"
    assert sig1(root, src)["index"] == 2


def test_signatures_unknown_keyword_without_kwargs_is_null(root):
    src = "def f(a, b):\n    pass\n\nf(1, zzz=" + C + ")\n"
    assert sig1(root, src)["index"] is None


def test_signatures_method_excludes_self(root):
    src = ("class Calc:\n"
           "    def add(self, a, b):\n"
           "        return a + b\n\n"
           "Calc().add(1, " + C + ")\n")
    s = sig1(root, src)
    assert s["name"] == "add"
    assert s["params"] == ["a", "b"]
    assert s["index"] == 1
    assert s["description"] == "def add(a, b)"


def test_signatures_class_constructor(root):
    src = ("class Point:\n"
           "    def __init__(self, x, y):\n"
           "        self.x = x\n\n"
           "Point(1, " + C + ")\n")
    s = sig1(root, src)
    assert s["name"] == "Point"
    assert s["params"] == ["x", "y"]
    assert s["index"] == 1


def test_signatures_nested_call_innermost(root):
    src = ("def outer(a, b):\n    pass\n\n"
           "def inner(p, q, r):\n    pass\n\n"
           "outer(1, inner(1, 2, " + C + "))\n")
    s = sig1(root, src)
    assert s["name"] == "inner"
    assert s["index"] == 2


def test_signatures_after_nested_call_closed(root):
    src = ("def outer(a, b):\n    pass\n\n"
           "def inner(p):\n    pass\n\n"
           "outer(inner(1), " + C + ")\n")
    s = sig1(root, src)
    assert s["name"] == "outer"
    assert s["index"] == 1


def test_signatures_outside_call_empty(root):
    assert signatures(root, ADD + "x = " + C + "1\n") == []


def test_signatures_after_closing_paren_empty(root):
    assert signatures(root, ADD + "add(1, 2)" + C + "\n") == []


def test_signatures_overloads(root):
    src = ("from typing import overload\n"          # 1
           "\n"                                     # 2
           "@overload\n"                            # 3
           "def conv(x: int) -> int: ...\n"         # 4
           "@overload\n"                            # 5
           "def conv(x: str) -> str: ...\n"         # 6
           "def conv(x):\n"                         # 7
           "    return x\n"                         # 8
           "\n"
           "conv(" + C + ")\n")
    sigs = signatures(root, src)
    params = [s["params"] for s in sigs]
    assert ["x: int"] in params
    assert ["x: str"] in params
    assert params.index(["x: int"]) < params.index(["x: str"])
    assert all(s["name"] == "conv" for s in sigs)


def test_signatures_imported_function(root):
    write_files(root, {"lib.py": "def compute(alpha, beta=2):\n    return alpha\n"})
    s = sig1(root, "from lib import compute\ncompute(1, " + C + ")\n",
             "--project", root)
    assert s["name"] == "compute"
    assert s["params"] == ["alpha", "beta=2"]
    assert s["index"] == 1


# ================================================================ stubs

STUB_PROJECT = {
    "lib.py": (
        "def compute(a, b):\n"           # 1
        "    return a\n"                  # 2
        "\n"                              # 3
        "def get():\n"                    # 4
        "    return 1\n"                  # 5
        "\n"                              # 6
        "def make():\n"                   # 7
        "    return _factory()\n"         # 8
    ),
    "lib.pyi": (
        "class Thing:\n"
        "    size: int\n"
        "    label: str\n"
        "\n"
        "def compute(a: int, b: str) -> float: ...\n"
        "def get() -> str: ...\n"
        "def make() -> Thing: ...\n"
        "def only_stub(n: int) -> int: ...\n"
    ),
}


@pytest.fixture
def stubproj(root):
    return write_files(root, STUB_PROJECT)


def test_stub_signature_annotations(stubproj):
    s = sig1(stubproj, "from lib import compute\ncompute(" + C + ")\n",
             "--project", stubproj)
    assert s["params"] == ["a: int", "b: str"]
    assert s["description"] == "def compute(a: int, b: str) -> float"
    assert s["index"] == 0


def test_stub_return_type_for_infer(stubproj):
    defs = at_cursor(stubproj, "infer",
                     "from lib import compute\nx = compute(1, 'a')\nprint(" + C + "x)\n",
                     "--project", stubproj)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.float"]


def test_stub_annotation_overrides_inferred_return(stubproj):
    defs = at_cursor(stubproj, "infer",
                     "from lib import get\ny = get()\nprint(" + C + "y)\n",
                     "--project", stubproj)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_stub_class_attributes_for_completion(stubproj):
    data = at_cursor(stubproj, "complete",
                     "from lib import make\nt = make()\nt." + C + "\n",
                     "--project", stubproj)
    got = [c["name"] for c in data["completions"]]
    assert "size" in got
    assert "label" in got


def test_stub_attribute_type_for_infer(stubproj):
    defs = at_cursor(stubproj, "infer",
                     "from lib import make\nn = make().size\nprint(" + C + "n)\n",
                     "--project", stubproj)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_stub_goto_navigates_to_py_source(stubproj):
    defs = at_cursor(stubproj, "goto",
                     "from lib import compute\n" + C + "compute(1, 'a')\n",
                     "--project", stubproj, "--follow-imports")["definitions"]
    assert len(defs) == 1
    assert defs[0]["module_path"] == "lib.py"
    assert (defs[0]["line"], defs[0]["column"]) == (1, 4)


def test_stub_goto_stub_only_definition(stubproj):
    defs = at_cursor(stubproj, "goto",
                     "from lib import only_stub\n" + C + "only_stub(1)\n",
                     "--project", stubproj, "--follow-imports")["definitions"]
    assert len(defs) == 1
    assert defs[0]["module_path"] == "lib.pyi"
    assert defs[0]["line"] == 8


def test_stubs_directory_module(root):
    write_files(root, {
        "tool.py": "def run(x):\n    return x\n",
        "stubs/tool.pyi": "def run(x: bytes) -> bytes: ...\n",
    })
    s = sig1(root, "import tool\ntool.run(" + C + ")\n", "--project", root)
    assert s["params"] == ["x: bytes"]
    defs = at_cursor(root, "infer", "import tool\nr = tool.run(b'')\nprint(" + C + "r)\n",
                     "--project", root)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.bytes"]


def test_stubs_directory_package_init(root):
    write_files(root, {
        "pkgx/__init__.py": "def ver():\n    return None\n",
        "stubs/pkgx/__init__.pyi": "def ver() -> int: ...\n",
    })
    defs = at_cursor(root, "infer", "from pkgx import ver\nv = ver()\nprint(" + C + "v)\n",
                     "--project", root)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_adjacent_stub_preferred_over_stubs_directory(root):
    write_files(root, {
        "tool.py": "def run(x):\n    return x\n",
        "tool.pyi": "def run(x: int) -> int: ...\n",
        "stubs/tool.pyi": "def run(x: bytes) -> bytes: ...\n",
    })
    s = sig1(root, "import tool\ntool.run(" + C + ")\n", "--project", root)
    assert s["params"] == ["x: int"]


# ================================================================ dynamic params

def test_dynamic_param_inference_from_call_site(root):
    src = ("def ident(value):\n"
           "    return " + C + "value\n"
           "\n"
           "ident(42)\n")
    defs = at_cursor(root, "infer", src)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_dynamic_param_annotation_wins(root):
    src = ("def ident(value: str):\n"
           "    return " + C + "value\n"
           "\n"
           "ident(42)\n")
    defs = at_cursor(root, "infer", src)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_dynamic_param_ignores_other_files(root):
    write_files(root, {"user.py": "from main import ident\nident(42)\n"})
    src = "def ident(value):\n    return " + C + "value\n"
    defs = at_cursor(root, "infer", src, "--project", root)["definitions"]
    assert defs == []


# ================================================================ references

REF_SRC = (
    "counter = 0\n"            # 1
    "\n"                       # 2
    "def bump():\n"            # 3
    "    return counter + 1\n" # 4
    "\n"                       # 5
    "counter = bump()\n"       # 6
    "print(counter)\n"         # 7
)


def test_references_file_scope_default(root):
    src = REF_SRC + C + "counter\n"   # 8
    refs = references(root, src)
    assert refkeys(refs) == [
        ("main.py", 1, 0, True),
        ("main.py", 4, 11, False),
        ("main.py", 6, 0, True),
        ("main.py", 7, 6, False),
        ("main.py", 8, 0, False),
    ]


def test_references_fields(root):
    refs = references(root, REF_SRC + C + "counter\n")
    for r in refs:
        assert set(r) == {"module_path", "line", "column", "is_definition"}


def test_references_function_def_is_definition(root):
    src = REF_SRC + C + "bump()\n"   # 8
    refs = references(root, src, "--scope", "file")
    assert refkeys(refs) == [
        ("main.py", 3, 4, True),
        ("main.py", 6, 10, False),
        ("main.py", 8, 0, False),
    ]


def test_references_from_definition_site(root):
    src = "class " + C + "Box:\n    pass\n\nb = Box()\n"
    refs = references(root, src)
    assert refkeys(refs) == [("main.py", 1, 6, True), ("main.py", 4, 4, False)]


def test_references_file_scope_excludes_other_files(root):
    write_files(root, {"other.py": "from main import thing\nthing()\n"})
    src = "def thing():\n    pass\n\n" + C + "thing()\n"
    refs = references(root, src, "--project", root)
    assert {r["module_path"] for r in refs} == {"main.py"}


PROJ_REFS = {
    "lib.py": (
        "def helper():\n"      # 1
        "    return 1\n"       # 2
        "\n"                   # 3
        "x = helper()\n"       # 4
    ),
    "other.py": (
        "def helper():\n"      # 1  unrelated, same spelling
        "    return 2\n"       # 2
        "helper()\n"           # 3
    ),
    "pkg/__init__.py": "",
    "pkg/use.py": (
        "import lib\n"           # 1
        "lib.helper()\n"         # 2
    ),
}


def test_references_project_scope_same_symbol_only(root):
    write_files(root, PROJ_REFS)
    src = ("from lib import helper\n"   # 1
           "\n"                         # 2
           + C + "helper()\n")          # 3
    refs = references(root, src, "--scope", "project", "--project", root)
    assert refkeys(refs) == [
        ("lib.py", 1, 4, True),
        ("lib.py", 4, 4, False),
        ("main.py", 1, 16, True),
        ("main.py", 3, 0, False),
        ("pkg/use.py", 2, 4, False),
    ]


def test_references_project_scope_local_variable(root):
    write_files(root, {"other.py": "total = 5\n"})
    src = ("def f():\n"
           "    total = 1\n"
           "    return " + C + "total\n"
           "\n"
           "total = 2\n")
    refs = references(root, src, "--scope", "project", "--project", root)
    assert refkeys(refs) == [("main.py", 2, 4, True), ("main.py", 3, 11, False)]


def test_references_not_on_name_empty(root):
    assert references(root, "x = 1\n" + C + "\n") == []


# ================================================================ search

SEARCH_PROJECT = {
    "a.py": (
        "calc = 1\n"                       # 1
        "class Calculator:\n"              # 2
        "    def method(self):\n"          # 3
        "        calc_inner = 2\n"         # 4
        "        return calc_inner\n"      # 5
        "\n"                               # 6
        "def recalculate():\n"             # 7
        "    calcvar = 3\n"                # 8
        "    return calcvar\n"             # 9
    ),
    "b.py": (
        "def CALC_HELPER():\n"             # 1
        "    pass\n"                       # 2
        "unrelated = 0\n"                  # 3
    ),
    "sub/c.py": (
        "class Calc:\n"                    # 1
        "    pass\n"                       # 2
    ),
}


@pytest.fixture
def searchproj(root):
    return write_files(root, SEARCH_PROJECT)


def test_search_ranking_and_order(searchproj):
    res = search(searchproj, "calc")
    assert [(r["name"], r["module_path"], r["line"]) for r in res] == [
        ("calc", "a.py", 1),
        ("Calc", "sub/c.py", 1),
        ("Calculator", "a.py", 2),
        ("CALC_HELPER", "b.py", 1),
        ("recalculate", "a.py", 7),
    ]


def test_search_fields_no_docstring(searchproj):
    res = search(searchproj, "Calculator")
    assert len(res) == 1
    r = res[0]
    assert set(r) == DEF_FIELDS - {"docstring"}
    assert r["type"] == "class"
    assert r["full_name"] == "a.Calculator"
    assert (r["line"], r["column"]) == (2, 6)
    assert r["description"] == "class Calculator"


def test_search_function_result(searchproj):
    res = search(searchproj, "recalc")
    assert len(res) == 1
    assert res[0]["type"] == "function"
    assert res[0]["full_name"] == "a.recalculate"
    assert (res[0]["line"], res[0]["column"]) == (7, 4)


def test_search_excludes_locals(searchproj):
    res = search(searchproj, "calcvar")
    assert res == []
    res = search(searchproj, "calc_inner")
    assert res == []


def test_search_case_insensitive(searchproj):
    res = search(searchproj, "UNRELATED")
    assert [r["name"] for r in res] == ["unrelated"]


def test_search_no_match(searchproj):
    assert search(searchproj, "zzzqqq") == []


# ================================================================ names

NAMES_SRC = (
    "import os\n"                    # 1
    "from sys import path as p\n"    # 2
    "X = 1\n"                        # 3
    "def f(arg):\n"                  # 4
    "    local = 2\n"                # 5
    "    def nested():\n"            # 6
    "        pass\n"                 # 7
    "    return local\n"             # 8
    "class K:\n"                     # 9
    "    attr = 3\n"                 # 10
    "    def m(self):\n"             # 11
    "        pass\n"                 # 12
)


@pytest.fixture
def names_file(root):
    path = root / "mod.py"
    path.write_text(NAMES_SRC, encoding="utf-8")
    return path


def test_names_module_level(names_file):
    res = names_cmd(names_file)
    assert [(n["name"], n["line"], n["column"]) for n in res] == [
        ("os", 1, 7),
        ("p", 2, 24),
        ("X", 3, 0),
        ("f", 4, 4),
        ("K", 9, 6),
    ]
    for n in res:
        assert n["is_definition"] is True
        assert DEF_FIELDS <= set(n)


def test_names_types(names_file):
    res = {n["name"]: n for n in names_cmd(names_file)}
    assert res["f"]["type"] == "function"
    assert res["K"]["type"] == "class"
    assert res["os"]["type"] == "module"
    assert res["X"]["full_name"] == "mod.X"
    assert res["X"]["module_path"] == "mod.py"


def test_names_all_scopes(names_file):
    res = names_cmd(names_file, "--all-scopes")
    got = [(n["name"], n["line"], n["column"]) for n in res]
    for expected in [("os", 1, 7), ("p", 2, 24), ("X", 3, 0), ("f", 4, 4),
                     ("local", 5, 4), ("nested", 6, 8), ("K", 9, 6),
                     ("attr", 10, 4), ("m", 11, 8)]:
        assert expected in got
    assert got == sorted(got, key=lambda t: (t[1], t[2]))
    assert all(n["is_definition"] is True for n in res)


def test_names_empty_file(root):
    path = root / "empty.py"
    path.write_text("", encoding="utf-8")
    assert names_cmd(path) == []
