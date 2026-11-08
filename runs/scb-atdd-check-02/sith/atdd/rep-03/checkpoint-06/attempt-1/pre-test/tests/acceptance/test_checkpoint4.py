"""Acceptance tests for checkpoint 4: signatures, references, search, names, stubs."""
import pytest

from conftest import ok, run_sith
from test_project import write_tree


DEF_FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
              "description", "docstring"}


def listing(data):
    """The single list payload of a JSON object (key name not pinned by spec)."""
    assert isinstance(data, dict)
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def col_of(text, line, needle, after=False):
    s = text.split("\n")[line - 1]
    i = s.index(needle)
    return i + len(needle) if after else i


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    return r


def run_cmd(root, cmd, files, target, *args):
    write_tree(root, files)
    return ok(run_sith(cmd, root.joinpath(*target.split("/")), *args,
                       "--project", root, cwd=root.parent))


# ======================================================================== signatures

def sigs(root, files, target, line, col, extra=()):
    src = files[target]
    if isinstance(col, tuple):
        col = col_of(src, line, *col)
    r = run_cmd(root, "signatures", files, target, line, col, *extra)
    assert set(r.data.keys()) == {"signatures"}
    return r.data["signatures"]


ADD = "def add(a, b):\n    return a + b\n\nadd(1, 2)\n"


def test_signature_basic_first_param(root):
    s = sigs(root, {"m.py": ADD}, "m.py", 4, ("(", True))
    assert s == [{"name": "add", "params": ["a", "b"], "index": 0,
                  "description": "def add(a, b)", "docstring": ""}]


def test_signature_second_param(root):
    s = sigs(root, {"m.py": ADD}, "m.py", 4, ("2",))
    assert len(s) == 1
    assert s[0]["index"] == 1


def test_signature_in_incomplete_call(root):
    src = "def add(a, b):\n    return a + b\n\nadd(1, "
    s = sigs(root, {"m.py": src}, "m.py", 4, len("add(1, "))
    assert [(x["name"], x["index"]) for x in s] == [("add", 1)]


def test_signature_param_rendering_and_return_annotation(root):
    src = ("def f(a, b: int, c=1, d: str='x', *args, **kwargs) -> bool:\n"
           "    \"\"\"Do f.\"\"\"\n"
           "    return True\n"
           "\n"
           "f(\n")
    s = sigs(root, {"m.py": src}, "m.py", 5, 2)
    assert len(s) == 1
    assert s[0]["name"] == "f"
    assert s[0]["params"] == ["a", "b: int", "c=1", "d: str='x'", "*args", "**kwargs"]
    assert s[0]["description"] == "def f(a, b: int, c=1, d: str='x', *args, **kwargs) -> bool"
    assert s[0]["docstring"] == "Do f."
    assert s[0]["index"] == 0


def test_signature_annotated_varargs(root):
    src = "def f(*args: int, **kwargs: str):\n    pass\n\nf()\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, 2)
    assert s[0]["params"] == ["*args: int", "**kwargs: str"]


def test_signature_method_excludes_self(root):
    src = ("class C:\n"
           "    def m(self, x, y=2):\n"
           "        return x\n"
           "\n"
           "C().m(1, )\n")
    s = sigs(root, {"m.py": src}, "m.py", 5, len("C().m(1, "))
    assert len(s) == 1
    assert s[0]["name"] == "m"
    assert s[0]["params"] == ["x", "y=2"]
    assert s[0]["description"] == "def m(x, y=2)"
    assert s[0]["index"] == 1


KW = "def f(a, b, c=0):\n    pass\n\n"


def test_signature_keyword_argument_maps_to_param(root):
    src = KW + "f(1, c=5)\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, ("5",))
    assert s[0]["index"] == 2


def test_signature_keyword_out_of_order(root):
    src = KW + "f(b=1, a=2)\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, ("2",))
    assert s[0]["index"] == 0


def test_signature_extra_positional_maps_to_varargs(root):
    src = "def g(a, *args):\n    pass\n\ng(1, 2, 3)\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, ("3",))
    assert s[0]["index"] == 1


def test_signature_extra_positional_without_varargs_is_null(root):
    src = "def g(a, b):\n    pass\n\ng(1, 2, 3)\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, ("3",))
    assert len(s) == 1
    assert s[0]["index"] is None


def test_signature_unknown_keyword_maps_to_kwargs(root):
    src = "def h(a, *args, **kw):\n    pass\n\nh(1, zzz=4)\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, ("4",))
    assert s[0]["index"] == 2


def test_signature_unknown_keyword_without_kwargs_is_null(root):
    src = "def h(a, b):\n    pass\n\nh(1, zzz=4)\n"
    s = sigs(root, {"m.py": src}, "m.py", 4, ("4",))
    assert s[0]["index"] is None


def test_signature_outside_call_is_empty(root):
    s = sigs(root, {"m.py": ADD}, "m.py", 2, 4)
    assert s == []


def test_signature_after_closing_paren_is_empty(root):
    s = sigs(root, {"m.py": ADD}, "m.py", 4, len("add(1, 2)"))
    assert s == []


def test_signature_nested_call_uses_innermost(root):
    src = ("def outer(p, q):\n    pass\n\n"
           "def inner(z):\n    pass\n\n"
           "outer(1, inner(5))\n")
    s = sigs(root, {"m.py": src}, "m.py", 7, ("5",))
    assert [(x["name"], x["index"]) for x in s] == [("inner", 0)]


def test_signature_after_nested_call_returns_outer(root):
    src = ("def outer(p, q):\n    pass\n\n"
           "def inner(z):\n    pass\n\n"
           "outer(inner(5), 7)\n")
    s = sigs(root, {"m.py": src}, "m.py", 7, ("7",))
    assert [(x["name"], x["index"]) for x in s] == [("outer", 1)]


def test_signature_class_constructor(root):
    src = ("class Point:\n"
           "    def __init__(self, x, y):\n"
           "        self.x = x\n"
           "\n"
           "Point(1, 2)\n")
    s = sigs(root, {"m.py": src}, "m.py", 5, ("2",))
    assert len(s) == 1
    assert s[0]["name"] == "Point"
    assert s[0]["params"] == ["x", "y"]
    assert s[0]["index"] == 1


def test_signature_imported_function(root):
    files = {"helper.py": "def make(size, color='red'):\n    \"\"\"Make.\"\"\"\n    return 1\n",
             "main.py": "from helper import make\nmake(3, )\n"}
    s = sigs(root, files, "main.py", 2, len("make(3, "))
    assert s == [{"name": "make", "params": ["size", "color='red'"], "index": 1,
                  "description": "def make(size, color='red')", "docstring": "Make."}]


def test_signature_overloads(root):
    src = ("from typing import overload\n"           # 1
           "\n"                                     # 2
           "@overload\n"                            # 3
           "def conv(x: int) -> str: ...\n"         # 4
           "@overload\n"                            # 5
           "def conv(x: str) -> int: ...\n"         # 6
           "def conv(x):\n"                         # 7
           "    return x\n"                         # 8
           "\n"                                     # 9
           "conv(1)\n")                             # 10
    s = sigs(root, {"m.py": src}, "m.py", 10, ("1",))
    assert len(s) >= 2
    assert all(x["name"] == "conv" for x in s)
    assert s[0]["params"] == ["x: int"]
    assert s[0]["description"] == "def conv(x: int) -> str"
    assert s[1]["params"] == ["x: str"]
    assert s[1]["description"] == "def conv(x: str) -> int"
    assert all(x["index"] == 0 for x in s)


# ======================================================================== references

def refs(root, files, target, line, col, *extra):
    src = files[target]
    if isinstance(col, str):
        col = col_of(src, line, col)
    r = run_cmd(root, "references", files, target, line, col, *extra)
    out = listing(r.data)
    for x in out:
        assert set(x.keys()) == {"module_path", "line", "column", "is_definition"}
    assert out == sorted(out, key=lambda x: (x["module_path"], x["line"], x["column"]))
    return [(x["module_path"], x["line"], x["column"], x["is_definition"]) for x in out]


def test_references_variable_in_file(root):
    src = "x = 1\nprint(x)\nx = x + 1\n"
    assert refs(root, {"m.py": src}, "m.py", 2, "x") == [
        ("m.py", 1, 0, True), ("m.py", 2, 6, False),
        ("m.py", 3, 0, True), ("m.py", 3, 4, False)]


def test_references_function_def_and_calls(root):
    src = "def foo():\n    pass\n\nfoo()\ny = foo\n"
    assert refs(root, {"m.py": src}, "m.py", 4, 0) == [
        ("m.py", 1, 4, True), ("m.py", 4, 0, False), ("m.py", 5, 4, False)]


def test_references_from_definition_site(root):
    src = "class K:\n    pass\n\nk = K()\n"
    assert refs(root, {"m.py": src}, "m.py", 1, "K") == [
        ("m.py", 1, 6, True), ("m.py", 4, 4, False)]


def test_references_local_shadowing_excluded(root):
    src = ("def f():\n"
           "    x = 2\n"
           "    return x\n"
           "x = 1\n"
           "x\n")
    assert refs(root, {"m.py": src}, "m.py", 5, "x") == [
        ("m.py", 4, 0, True), ("m.py", 5, 0, False)]


def test_references_local_variable(root):
    src = ("def f():\n"
           "    x = 2\n"
           "    return x\n"
           "x = 1\n")
    assert refs(root, {"m.py": src}, "m.py", 3, "x") == [
        ("m.py", 2, 4, True), ("m.py", 3, 11, False)]


def test_references_param(root):
    src = "def f(a):\n    return a + a\n"
    assert refs(root, {"m.py": src}, "m.py", 2, "a") == [
        ("m.py", 1, 6, True), ("m.py", 2, 11, False), ("m.py", 2, 15, False)]


PROJ = {
    "helper.py": "def make():\n    return 1\n",
    "main.py": "from helper import make\nmake()\n",
    "other.py": "def make():\n    return 2\n\nmake()\n",
    "user.py": "import helper\nhelper.make()\n",
}


def test_references_default_scope_is_file(root):
    assert refs(root, PROJ, "main.py", 2, 0) == [
        ("main.py", 1, 19, True), ("main.py", 2, 0, False)]


def test_references_explicit_file_scope(root):
    assert refs(root, PROJ, "main.py", 2, 0, "--scope", "file") == [
        ("main.py", 1, 19, True), ("main.py", 2, 0, False)]


def test_references_project_scope_same_identity_only(root):
    got = refs(root, PROJ, "main.py", 2, 0, "--scope", "project")
    assert ("helper.py", 1, 4, True) in got
    assert ("main.py", 1, 19, True) in got
    assert ("main.py", 2, 0, False) in got
    assert ("user.py", 2, 7, False) in got
    assert not any(m == "other.py" for m, *_ in got)
    assert set(got) <= {("helper.py", 1, 4, True), ("main.py", 1, 19, True),
                        ("main.py", 2, 0, False), ("user.py", 2, 7, False)}


def test_references_project_scope_from_definition(root):
    got = refs(root, PROJ, "other.py", 1, "make", "--scope", "project")
    assert got == [("other.py", 1, 4, True), ("other.py", 4, 0, False)]


# ======================================================================== search

SEARCH_FILES = {
    "a.py": ("class Calculator:\n"            # 1
             "    def calculate(self):\n"     # 2
             "        inner_calc = 1\n"       # 3
             "        return inner_calc\n"    # 4
             "\n"                             # 5
             "def recalculate():\n"           # 6
             "    calc_local = 2\n"           # 7
             "    return calc_local\n"        # 8
             "\n"                             # 9
             "calc = 1\n"                     # 10
             "other = 2\n"),                  # 11
    "b.py": "def calc():\n    pass\n",
}


def search(root, files, query):
    write_tree(root, files)
    r = ok(run_sith("search", query, "--project", root, cwd=root.parent))
    out = listing(r.data)
    for x in out:
        assert set(x.keys()) == DEF_FIELDS - {"docstring"}
    return out


def test_search_ranking_and_exclusions(root):
    out = search(root, SEARCH_FILES, "calc")
    assert [(x["name"], x["module_path"], x["line"]) for x in out] == [
        ("calc", "a.py", 10), ("calc", "b.py", 1),
        ("Calculator", "a.py", 1), ("calculate", "a.py", 2),
        ("recalculate", "a.py", 6)]


def test_search_case_insensitive(root):
    out = search(root, SEARCH_FILES, "CALC")
    assert [x["name"] for x in out] == ["calc", "calc", "Calculator", "calculate", "recalculate"]


def test_search_result_fields(root):
    out = search(root, SEARCH_FILES, "Calculator")
    assert len(out) == 1
    d = out[0]
    assert (d["name"], d["type"], d["full_name"], d["module_path"], d["line"], d["column"]) == (
        "Calculator", "class", "a.Calculator", "a.py", 1, 6)
    assert d["description"] == "class Calculator"


def test_search_function_type(root):
    out = search(root, SEARCH_FILES, "recalc")
    assert [(x["name"], x["type"], x["column"]) for x in out] == [("recalculate", "function", 4)]


def test_search_no_match_is_empty(root):
    assert search(root, SEARCH_FILES, "zzzz") == []


def test_search_local_variables_not_found(root):
    assert search(root, SEARCH_FILES, "calc_local") == []
    assert search(root, SEARCH_FILES, "inner_calc") == []


def test_search_subpackage_paths(root):
    files = {"pkg/__init__.py": "", "pkg/tools.py": "def hammer():\n    pass\n"}
    out = search(root, files, "hamm")
    assert [(x["name"], x["module_path"], x["full_name"]) for x in out] == [
        ("hammer", "pkg/tools.py", "pkg.tools.hammer")]


# ======================================================================== names

NAMES_SRC = ("import os\n"                     # 1
             "from sys import path\n"          # 2
             "X = 1\n"                         # 3
             "def f(a):\n"                     # 4
             "    y = 2\n"                     # 5
             "    def inner():\n"              # 6
             "        pass\n"                  # 7
             "    return y\n"                  # 8
             "class C:\n"                      # 9
             "    attr = 1\n"                  # 10
             "    def m(self):\n"              # 11
             "        pass\n")                 # 12


def names(root, *extra):
    write_tree(root, {"m.py": NAMES_SRC})
    r = ok(run_sith("names", root / "m.py", *extra, "--project", root, cwd=root.parent))
    out = listing(r.data)
    for x in out:
        assert set(x.keys()) == DEF_FIELDS | {"is_definition"}
        assert x["is_definition"] is True
        assert x["module_path"] == "m.py"
    assert out == sorted(out, key=lambda x: (x["line"], x["column"]))
    return out


def test_names_module_level(root):
    out = names(root)
    assert [(x["name"], x["line"], x["column"]) for x in out] == [
        ("os", 1, 7), ("path", 2, 16), ("X", 3, 0), ("f", 4, 4), ("C", 9, 6)]
    by = {x["name"]: x for x in out}
    assert by["f"]["type"] == "function"
    assert by["C"]["type"] == "class"
    assert by["os"]["type"] == "module"


def test_names_all_scopes(root):
    out = names(root, "--all-scopes")
    got = [(x["name"], x["line"], x["column"]) for x in out]
    for item in [("os", 1, 7), ("path", 2, 16), ("X", 3, 0), ("f", 4, 4),
                 ("y", 5, 4), ("inner", 6, 8), ("C", 9, 6), ("attr", 10, 4),
                 ("m", 11, 8)]:
        assert item in got


def test_names_empty_file(root):
    write_tree(root, {"e.py": ""})
    r = ok(run_sith("names", root / "e.py", "--project", root, cwd=root.parent))
    assert listing(r.data) == []


# ======================================================================== stubs

def infer_defs(root, files, target, line, col):
    src = files[target]
    if isinstance(col, str):
        col = col_of(src, line, col)
    return run_cmd(root, "infer", files, target, line, col).data["definitions"]


STUB_PY = ("def compute(x, y):\n"
           "    return x\n"
           "\n"
           "class Box:\n"
           "    def __init__(self):\n"
           "        self.size = None\n"
           "\n"
           "    def get(self):\n"
           "        return None\n")

STUB_PYI = ("def compute(x: int, y: int) -> str: ...\n"
            "def extra() -> int: ...\n"
            "\n"
            "class Box:\n"
            "    size: int\n"
            "    def get(self) -> str: ...\n")


def stub_files(where="inline"):
    files = {"foo.py": STUB_PY}
    if where == "inline":
        files["foo.pyi"] = STUB_PYI
    elif where == "stubs":
        files["stubs/foo.pyi"] = STUB_PYI
    elif where == "stubs_pkg":
        files["stubs/foo/__init__.pyi"] = STUB_PYI
    return files


@pytest.mark.parametrize("where", ["inline", "stubs", "stubs_pkg"])
def test_stub_signature_annotations(root, where):
    files = stub_files(where)
    files["main.py"] = "from foo import compute\ncompute(1, )\n"
    s = sigs(root, files, "main.py", 2, len("compute(1, "))
    assert len(s) == 1
    assert s[0]["name"] == "compute"
    assert s[0]["params"] == ["x: int", "y: int"]
    assert s[0]["description"] == "def compute(x: int, y: int) -> str"
    assert s[0]["index"] == 1


@pytest.mark.parametrize("where", ["inline", "stubs", "stubs_pkg"])
def test_stub_return_type_infer(root, where):
    files = stub_files(where)
    files["main.py"] = "from foo import compute\nr = compute(1, 2)\nr\n"
    defs = infer_defs(root, files, "main.py", 3, 0)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_stub_method_return_type_infer(root):
    files = stub_files()
    files["main.py"] = "from foo import Box\nv = Box().get()\nv\n"
    defs = infer_defs(root, files, "main.py", 3, 0)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_without_stub_runtime_inference_used(root):
    files = stub_files(None)
    files["main.py"] = "from foo import compute\nr = compute(1, 2)\nr\n"
    defs = infer_defs(root, files, "main.py", 3, 0)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_stub_attribute_completion(root):
    files = stub_files()
    files["main.py"] = "from foo import Box\nb = Box()\nb.size.bit_l"
    r = run_cmd(root, "complete", files, "main.py", 3, len("b.size.bit_l"))
    assert [c["name"] for c in r.data["completions"]] == ["bit_length"]


def test_stub_method_return_completion(root):
    files = stub_files()
    files["main.py"] = "from foo import Box\nb = Box()\nb.get().upp"
    r = run_cmd(root, "complete", files, "main.py", 3, len("b.get().upp"))
    assert [c["name"] for c in r.data["completions"]] == ["upper"]


def test_stub_goto_navigates_to_source(root):
    files = stub_files()
    files["main.py"] = "from foo import compute\ncompute(1, 2)\n"
    defs = run_cmd(root, "goto", files, "main.py", 2, 0, "--follow-imports").data["definitions"]
    assert [(d["name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("compute", "foo.py", 1, 4)]


def test_stub_goto_stub_only_definition(root):
    files = stub_files()
    files["main.py"] = "from foo import extra\nextra()\n"
    defs = run_cmd(root, "goto", files, "main.py", 2, 0, "--follow-imports").data["definitions"]
    assert [(d["name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("extra", "foo.pyi", 2, 4)]


def test_stub_annotation_beats_inference(root):
    files = {"foo.py": "def val():\n    return 1\n",
             "foo.pyi": "def val() -> str: ...\n",
             "main.py": "import foo\nz = foo.val()\nz\n"}
    defs = infer_defs(root, files, "main.py", 3, 0)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


# ======================================================================== dynamic params

def test_dynamic_param_inference_from_call_site(root):
    src = "def f(x):\n    return x\n\nf(5)\n"
    defs = infer_defs(root, {"m.py": src}, "m.py", 2, "x")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_dynamic_param_inference_multiple_call_sites(root):
    src = "def f(x):\n    return x\n\nf(5)\nf('s')\n"
    defs = infer_defs(root, {"m.py": src}, "m.py", 2, "x")
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


def test_dynamic_param_inference_keyword_call_site(root):
    src = "def f(a, b):\n    return b\n\nf(1, b='s')\n"
    defs = infer_defs(root, {"m.py": src}, "m.py", 2, "b")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_dynamic_param_inference_ignores_other_files(root):
    files = {"lib.py": "def f(x):\n    return x\n",
             "main.py": "from lib import f\nf(5)\n"}
    defs = infer_defs(root, files, "lib.py", 2, "x")
    assert defs == [] or all(d["type"] == "param" for d in defs)


def test_annotated_param_not_overridden_by_call_site(root):
    src = "def f(x: str):\n    return x\n\nf(5)\n"
    defs = infer_defs(root, {"m.py": src}, "m.py", 2, "x")
    assert [d["full_name"] for d in defs] == ["builtins.str"]
