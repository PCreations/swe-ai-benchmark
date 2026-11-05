"""Acceptance tests for checkpoint 4: signatures, references, search, names, stubs."""
import json
import textwrap

import pytest

from conftest import MARK, run_sith


DEF_FIELDS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}
SIG_FIELDS = {"name", "params", "index", "description", "docstring"}
REF_FIELDS = {"module_path", "line", "column", "is_definition"}


def parse_list(proc):
    """Output is a compact JSON object holding a single result array."""
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    assert out.endswith("\n")
    data = json.loads(out)
    assert out == json.dumps(data, separators=(",", ":")) + "\n"
    assert isinstance(data, dict) and len(data) == 1, data
    (value,) = data.values()
    assert isinstance(value, list)
    return value


class Project:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content), encoding="utf-8")
        return p

    def prepare(self, rel, source):
        source = textwrap.dedent(source)
        assert source.count(MARK) == 1
        idx = source.index(MARK)
        before = source[:idx]
        line = before.count("\n") + 1
        col = len(before) - (before.rfind("\n") + 1)
        path = self.write(rel, source.replace(MARK, ""))
        return path, line, col

    def cursor_cmd(self, cmd, source, *extra, rel="main.py"):
        path, line, col = self.prepare(rel, source)
        return run_sith(cmd, path, line, col, *extra, "--project", self.root)

    def signatures(self, source, rel="main.py"):
        sigs = parse_list(self.cursor_cmd("signatures", source, rel=rel))
        for s in sigs:
            assert set(s.keys()) == SIG_FIELDS, s
        return sigs

    def references(self, source, rel="main.py", scope=None):
        extra = ["--scope", scope] if scope else []
        refs = parse_list(self.cursor_cmd("references", source, *extra, rel=rel))
        for r in refs:
            assert set(r.keys()) == REF_FIELDS, r
        return refs

    def infer(self, source, rel="main.py"):
        return parse_list(self.cursor_cmd("infer", source, rel=rel))

    def goto(self, source, rel="main.py", follow=True):
        extra = ["--follow-imports"] if follow else []
        return parse_list(self.cursor_cmd("goto", source, *extra, rel=rel))

    def complete(self, source, rel="main.py"):
        return parse_list(self.cursor_cmd("complete", source, rel=rel))

    def search(self, query):
        res = parse_list(run_sith("search", query, "--project", self.root))
        for r in res:
            assert set(r.keys()) == DEF_FIELDS - {"docstring"}, r
        return res

    def names(self, rel, all_scopes=False):
        extra = ["--all-scopes"] if all_scopes else []
        res = parse_list(run_sith("names", self.root / rel, *extra, "--project", self.root))
        for r in res:
            assert set(r.keys()) == DEF_FIELDS | {"is_definition"}, r
            assert r["is_definition"] is True
        return res


@pytest.fixture
def proj(tmp_path):
    return Project(tmp_path)


def one(items):
    assert len(items) == 1, items
    return items[0]


def refs_loc(refs):
    return [(r["module_path"], r["line"], r["column"], r["is_definition"]) for r in refs]


# =============================================================== signatures

def test_signature_basic_second_param(proj):
    s = one(proj.signatures("def add(a, b):\n    return a\nadd(1, <|>)\n"))
    assert s["name"] == "add"
    assert s["params"] == ["a", "b"]
    assert s["index"] == 1
    assert s["description"] == "def add(a, b)"
    assert s["docstring"] == ""


def test_signature_first_param_empty_call(proj):
    s = one(proj.signatures("def add(a, b):\n    return a\nadd(<|>)\n"))
    assert s["index"] == 0


def test_signature_param_rendering_and_return(proj):
    src = ("def f(a, b: int, c=1, d: int=2, *args, **kwargs) -> bool:\n"
           "    return True\n"
           "f(<|>)\n")
    s = one(proj.signatures(src))
    assert s["params"] == ["a", "b: int", "c=1", "d: int=2", "*args", "**kwargs"]
    assert s["description"] == "def f(a, b: int, c=1, d: int=2, *args, **kwargs) -> bool"
    assert s["index"] == 0


def test_signature_annotated_star_params(proj):
    src = "def f(*args: int, **kwargs: str):\n    pass\nf(<|>)\n"
    s = one(proj.signatures(src))
    assert s["params"] == ["*args: int", "**kwargs: str"]
    assert s["description"] == "def f(*args: int, **kwargs: str)"


def test_signature_default_spacing_normalized(proj):
    src = "def f(x: int = 5, y = 3):\n    pass\nf(<|>)\n"
    s = one(proj.signatures(src))
    assert s["params"] == ["x: int=5", "y=3"]


def test_signature_docstring(proj):
    src = 'def f(x):\n    """Does f things."""\n    return x\nf(<|>)\n'
    s = one(proj.signatures(src))
    assert "Does f things." in s["docstring"]


def test_signature_keyword_argument_index(proj):
    src = "def g(a, b, c):\n    pass\ng(1, c=<|>)\n"
    s = one(proj.signatures(src))
    assert s["index"] == 2


def test_signature_keyword_then_cursor_in_keyword_name(proj):
    src = "def g(a, b, c):\n    pass\ng(b=2, a=<|>)\n"
    s = one(proj.signatures(src))
    assert s["index"] == 0


def test_signature_extra_positional_maps_to_star_args(proj):
    src = "def h(a, *args, **kwargs):\n    pass\nh(1, 2, 3, <|>)\n"
    s = one(proj.signatures(src))
    assert s["index"] == 1


def test_signature_extra_positional_without_star_args_is_null(proj):
    src = "def h(a, b):\n    pass\nh(1, 2, <|>)\n"
    s = one(proj.signatures(src))
    assert s["index"] is None


def test_signature_unknown_keyword_maps_to_kwargs(proj):
    src = "def h(a, *args, **kwargs):\n    pass\nh(1, zzz=<|>)\n"
    s = one(proj.signatures(src))
    assert s["index"] == 2


def test_signature_unknown_keyword_without_kwargs_is_null(proj):
    src = "def h(a, b):\n    pass\nh(1, zzz=<|>)\n"
    s = one(proj.signatures(src))
    assert s["index"] is None


def test_signature_outside_call_is_empty(proj):
    src = "def add(a, b):\n    return a\nadd(1, 2)\nx = <|>1\n"
    assert proj.signatures(src) == []


def test_signature_after_closing_paren_is_empty(proj):
    src = "def add(a, b):\n    return a\nadd(1, 2)<|>\n"
    assert proj.signatures(src) == []


def test_signature_method_excludes_self(proj):
    src = ("class C:\n"
           "    def m(self, x, y=0):\n"
           "        pass\n"
           "C().m(<|>)\n")
    s = one(proj.signatures(src))
    assert s["name"] == "m"
    assert s["params"] == ["x", "y=0"]
    assert s["description"] == "def m(x, y=0)"
    assert s["index"] == 0


def test_signature_class_constructor(proj):
    src = ("class P:\n"
           "    def __init__(self, x, y):\n"
           "        pass\n"
           "P(1, <|>)\n")
    s = one(proj.signatures(src))
    assert s["name"] == "P"
    assert s["params"] == ["x", "y"]
    assert s["index"] == 1


def test_signature_nested_call_uses_innermost(proj):
    src = ("def outer(a, b):\n    pass\n"
           "def inner(p, q, r):\n    pass\n"
           "outer(inner(1, <|>))\n")
    s = one(proj.signatures(src))
    assert s["name"] == "inner"
    assert s["index"] == 1


def test_signature_imported_function(proj):
    proj.write("lib.py", "def helper(x, y=1):\n    return x\n")
    s = one(proj.signatures("from lib import helper\nhelper(<|>)\n"))
    assert s["name"] == "helper"
    assert s["params"] == ["x", "y=1"]


def test_signature_overloads(proj):
    src = ("from typing import overload\n"
           "@overload\n"
           "def conv(x: int) -> int: ...\n"
           "@overload\n"
           "def conv(x: str) -> str: ...\n"
           "def conv(x):\n"
           "    return x\n"
           "conv(<|>)\n")
    sigs = proj.signatures(src)
    assert len(sigs) >= 2
    params = [s["params"] for s in sigs]
    assert ["x: int"] in params and ["x: str"] in params
    assert params.index(["x: int"]) < params.index(["x: str"])
    for s in sigs:
        assert s["name"] == "conv"


def test_signature_missing_file(tmp_path):
    proc = run_sith("signatures", tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


# =============================================================== stubs

STUB_RUNTIME = '''\
def compute(x, y):
    return x

class Res:
    pass

def make():
    return None
'''

STUB_PYI = '''\
class Res:
    size: int

def compute(x: int, y: int) -> str: ...
def make() -> Res: ...
def only_in_stub(z: float) -> float: ...
'''


@pytest.fixture(params=["inline", "stubs_file", "stubs_package"])
def stubbed(request, tmp_path):
    p = Project(tmp_path)
    if request.param == "inline":
        p.write("mod.py", STUB_RUNTIME)
        p.write("mod.pyi", STUB_PYI)
    elif request.param == "stubs_file":
        p.write("mod.py", STUB_RUNTIME)
        p.write("stubs/mod.pyi", STUB_PYI)
    else:
        p.write("mod.py", STUB_RUNTIME)
        p.write("stubs/mod/__init__.pyi", STUB_PYI)
    return p


def test_stub_signature_uses_annotations(stubbed):
    s = one(stubbed.signatures("from mod import compute\ncompute(1, <|>)\n"))
    assert s["name"] == "compute"
    assert s["params"] == ["x: int", "y: int"]
    assert s["description"] == "def compute(x: int, y: int) -> str"
    assert s["index"] == 1


def test_stub_infer_return_type(stubbed):
    d = one(stubbed.infer("from mod import compute\nr = compute(1, 2)\n<|>r\n"))
    assert d["full_name"] == "builtins.str"


def test_stub_complete_attribute_from_stub(stubbed):
    comps = stubbed.complete("from mod import make\nmake().<|>\n")
    assert "size" in [c["name"] for c in comps]


def test_stub_goto_navigates_to_source(stubbed):
    d = one(stubbed.goto("from mod import compute\n<|>compute(1, 2)\n"))
    assert d["module_path"] == "mod.py"
    assert (d["line"], d["column"]) == (1, 4)


def test_stub_goto_stub_only_definition(stubbed):
    d = one(stubbed.goto("from mod import only_in_stub\n<|>only_in_stub(1.0)\n"))
    assert d["module_path"].endswith(".pyi")


def test_no_stub_infers_runtime_return(proj):
    proj.write("mod.py", STUB_RUNTIME)
    d = one(proj.infer("from mod import compute\nr = compute(1, 2)\n<|>r\n"))
    assert d["full_name"] == "builtins.int"


# =============================================================== dynamic param inference

def test_dynamic_param_inference_from_call_site(proj):
    src = "def f(x):\n    return <|>x\nf(42)\n"
    d = one(proj.infer(src))
    assert d["full_name"] == "builtins.int"


def test_dynamic_param_inference_return_value(proj):
    src = "def ident(x):\n    return x\nident('s')\nr = ident('t')\n<|>r\n"
    d = one(proj.infer(src))
    assert d["full_name"] == "builtins.str"


def test_annotation_beats_call_site(proj):
    src = "def f(x: str):\n    return <|>x\nf(42)\n"
    d = one(proj.infer(src))
    assert d["full_name"] == "builtins.str"


# =============================================================== references

def test_references_module_variable(proj):
    src = "x = 1\nprint(x)\ny = x + 1\n<|>x\n"
    refs = proj.references(src)
    assert refs_loc(refs) == [
        ("main.py", 1, 0, True),
        ("main.py", 2, 6, False),
        ("main.py", 3, 4, False),
        ("main.py", 4, 0, False),
    ]


def test_references_function_definition(proj):
    src = "def <|>foo():\n    pass\nfoo()\nz = foo\n"
    refs = proj.references(src)
    assert refs_loc(refs) == [
        ("main.py", 1, 4, True),
        ("main.py", 3, 0, False),
        ("main.py", 4, 4, False),
    ]


def test_references_excludes_shadowing_local(proj):
    src = ("x = 1\n"
           "def f():\n"
           "    x = 2\n"
           "    return x\n"
           "print(<|>x)\n")
    refs = proj.references(src)
    assert refs_loc(refs) == [("main.py", 1, 0, True), ("main.py", 5, 6, False)]


def test_references_local_variable_only_in_function(proj):
    src = ("x = 1\n"
           "def f():\n"
           "    x = 2\n"
           "    return <|>x\n"
           "print(x)\n")
    refs = proj.references(src)
    assert refs_loc(refs) == [("main.py", 3, 4, True), ("main.py", 4, 11, False)]


def _ref_project(p):
    p.write("a.py", "def helper():\n    pass\nhelper()\n")
    p.write("b.py", "from a import helper\nhelper()\n")
    p.write("c.py", "def helper():\n    pass\nhelper()\n")
    p.write("d.py", "import a\na.helper()\n")


def test_references_default_scope_is_file(proj):
    _ref_project(proj)
    path, line, col = proj.prepare("a.py", "def <|>helper():\n    pass\nhelper()\n")
    refs = parse_list(run_sith("references", path, line, col, "--project", proj.root))
    assert refs_loc(refs) == [("a.py", 1, 4, True), ("a.py", 3, 0, False)]


def test_references_explicit_file_scope(proj):
    _ref_project(proj)
    refs = proj.references("def <|>helper():\n    pass\nhelper()\n", rel="a.py", scope="file")
    assert refs_loc(refs) == [("a.py", 1, 4, True), ("a.py", 3, 0, False)]


def test_references_project_scope_same_symbol_only(proj):
    _ref_project(proj)
    refs = proj.references("def <|>helper():\n    pass\nhelper()\n", rel="a.py", scope="project")
    assert refs_loc(refs) == [
        ("a.py", 1, 4, True),
        ("a.py", 3, 0, False),
        ("b.py", 1, 14, True),
        ("b.py", 2, 0, False),
        ("d.py", 2, 2, False),
    ]


def test_references_project_scope_from_usage_site(proj):
    _ref_project(proj)
    refs = proj.references("from a import helper\n<|>helper()\n", rel="b.py", scope="project")
    locs = [(m, l, c) for m, l, c, _ in refs_loc(refs)]
    assert ("a.py", 1, 4) in locs
    assert ("b.py", 2, 0) in locs
    assert all(m != "c.py" for m, _, _ in locs)
    assert locs == sorted(locs)


def test_references_missing_file(tmp_path):
    proc = run_sith("references", tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


# =============================================================== search

def _search_project(p):
    p.write("a.py", "class Calculator:\n    pass\n\ndef recalculate():\n    calc_local = 1\n    return calc_local\n")
    p.write("b.py", "calc = 1\nother = 2\n")
    p.write("pkg/__init__.py", "")
    p.write("pkg/deep.py", "def calc_total():\n    pass\n")


def test_search_ranking(proj):
    _search_project(proj)
    res = proj.search("calc")
    assert [(r["name"], r["module_path"], r["line"]) for r in res] == [
        ("calc", "b.py", 1),
        ("Calculator", "a.py", 1),
        ("calc_total", "pkg/deep.py", 1),
        ("recalculate", "a.py", 4),
    ]


def test_search_case_insensitive(proj):
    _search_project(proj)
    res = proj.search("CALC")
    assert [r["name"] for r in res] == ["calc", "Calculator", "calc_total", "recalculate"]


def test_search_excludes_locals(proj):
    _search_project(proj)
    assert all(r["name"] != "calc_local" for r in proj.search("local"))


def test_search_definition_fields(proj):
    _search_project(proj)
    r = one(proj.search("recalculate"))
    assert r["type"] == "function"
    assert r["full_name"] == "a.recalculate"
    assert (r["module_path"], r["line"], r["column"]) == ("a.py", 4, 4)
    assert r["description"] == "def recalculate()"
    c = one(proj.search("calculator"))
    assert c["type"] == "class"
    assert (c["module_path"], c["line"], c["column"]) == ("a.py", 1, 6)


def test_search_no_match(proj):
    _search_project(proj)
    assert proj.search("zzqqnotfound") == []


# =============================================================== names

NAMES_SRC = '''\
import os
from collections import OrderedDict
CONST = 1

def top(a):
    local_var = a
    def nested():
        pass
    return local_var

class Klass:
    attr = 5
    def method(self):
        inner = 1
        return inner
'''


def test_names_module_level(proj):
    proj.write("m.py", NAMES_SRC)
    res = proj.names("m.py")
    assert [(r["name"], r["line"], r["column"]) for r in res] == [
        ("os", 1, 7),
        ("OrderedDict", 2, 24),
        ("CONST", 3, 0),
        ("top", 5, 4),
        ("Klass", 11, 6),
    ]
    by = {r["name"]: r for r in res}
    assert by["top"]["type"] == "function"
    assert by["Klass"]["type"] == "class"
    assert by["top"]["module_path"] == "m.py"


def test_names_all_scopes(proj):
    proj.write("m.py", NAMES_SRC)
    res = proj.names("m.py", all_scopes=True)
    got = [r["name"] for r in res]
    for n in ["os", "OrderedDict", "CONST", "top", "local_var", "nested",
              "Klass", "attr", "method", "inner"]:
        assert n in got, (n, got)
    keys = [(r["line"], r["column"]) for r in res]
    assert keys == sorted(keys)


def test_names_empty_file(proj):
    proj.write("e.py", "")
    assert proj.names("e.py") == []


def test_names_missing_file(tmp_path):
    proc = run_sith("names", tmp_path / "nope.py")
    assert proc.returncode == 1
    assert proc.stderr.strip()
