"""Acceptance tests for checkpoint 4: signatures, references, search, names,
stub (.pyi) support and dynamic parameter inference."""
import json

import pytest

from conftest import MARK, run_sith

DEF_KEYS = {"name", "type", "full_name", "module_path", "line", "column", "description"}


def put(base, rel, text):
    p = base.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def locate(src):
    assert src.count(MARK) == 1
    idx = src.index(MARK)
    before = src[:idx]
    return before.count("\n") + 1, len(before.split("\n")[-1]), src.replace(MARK, "")


def ok_json(r):
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    out = r.stdout.decode("utf-8")
    assert out.endswith("\n")
    data = json.loads(out)
    assert isinstance(data, dict)
    return data


def the_list(data, preferred):
    """Return the result array (prefer the documented key)."""
    if preferred in data:
        assert isinstance(data[preferred], list)
        return data[preferred]
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


# ---------------------------------------------------------------- signatures


def sigs(tmp_path, src, rel="main.py"):
    line, col, text = locate(src)
    path = put(tmp_path, rel, text)
    data = ok_json(run_sith("signatures", path, line, col, "--project", tmp_path, cwd=tmp_path))
    assert "signatures" in data and isinstance(data["signatures"], list)
    for s in data["signatures"]:
        assert {"name", "params", "index", "description", "docstring"} <= set(s), s
    return data["signatures"]


FOO = (
    "def foo(a, b, c=1):\n"
    '    """Foo doc."""\n'
    "    return a\n"
    "\n"
)


def test_signature_basic_and_index(tmp_path):
    s = sigs(tmp_path, FOO + "foo(1, <|>)\n")
    assert len(s) == 1
    s = s[0]
    assert s["name"] == "foo"
    assert s["params"] == ["a", "b", "c=1"]
    assert s["index"] == 1
    assert s["description"] == "def foo(a, b, c=1)"
    assert s["docstring"] == "Foo doc."


def test_signature_index_first_param(tmp_path):
    s = sigs(tmp_path, FOO + "foo(<|>)\n")
    assert [x["index"] for x in s] == [0]


def test_signature_index_third_positional(tmp_path):
    s = sigs(tmp_path, FOO + "foo(1, 2, 3<|>)\n")
    assert [x["index"] for x in s] == [2]


def test_signature_keyword_argument_index(tmp_path):
    s = sigs(tmp_path, FOO + "foo(1, c=<|>)\n")
    assert [x["index"] for x in s] == [2]


def test_signature_too_many_positional_is_null(tmp_path):
    s = sigs(tmp_path, FOO + "foo(1, 2, 3, 4<|>)\n")
    assert len(s) == 1
    assert s[0]["index"] is None


def test_signature_unknown_keyword_is_null(tmp_path):
    s = sigs(tmp_path, FOO + "foo(1, zz=<|>)\n")
    assert len(s) == 1
    assert s[0]["index"] is None


def test_signature_star_args_and_kwargs(tmp_path):
    src = "def g(a, *args, **kwargs):\n    pass\n\n"
    s = sigs(tmp_path, src + "g(1, 2, 3<|>)\n")
    assert len(s) == 1
    assert s[0]["params"] == ["a", "*args", "**kwargs"]
    assert s[0]["description"] == "def g(a, *args, **kwargs)"
    assert s[0]["index"] == 1
    s = sigs(tmp_path, src + "g(1, zz=<|>)\n")
    assert [x["index"] for x in s] == [2]


def test_signature_annotations_and_return(tmp_path):
    src = (
        "def f(x: int, y: int = 3, *args: str, **kw: float) -> bool:\n"
        "    return True\n"
        "\n"
        "f(1, <|>)\n"
    )
    s = sigs(tmp_path, src)
    assert len(s) == 1
    s = s[0]
    assert s["params"] == ["x: int", "y: int=3", "*args: str", "**kw: float"]
    assert s["description"] == "def f(x: int, y: int=3, *args: str, **kw: float) -> bool"
    assert s["index"] == 1
    assert s["docstring"] == ""


def test_signature_method_excludes_self(tmp_path):
    src = (
        "class K:\n"
        "    def m(self, p, q):\n"
        "        pass\n"
        "\n"
        "k = K()\n"
        "k.m(1, <|>)\n"
    )
    s = sigs(tmp_path, src)
    assert len(s) == 1
    assert s[0]["name"] == "m"
    assert s[0]["params"] == ["p", "q"]
    assert s[0]["description"] == "def m(p, q)"
    assert s[0]["index"] == 1


def test_signature_class_constructor(tmp_path):
    src = (
        "class Point:\n"
        "    def __init__(self, x, y=0):\n"
        "        self.x = x\n"
        "\n"
        "Point(<|>)\n"
    )
    s = sigs(tmp_path, src)
    assert len(s) == 1
    assert s[0]["name"] == "Point"
    assert s[0]["params"] == ["x", "y=0"]
    assert s[0]["index"] == 0


def test_signature_nested_call_uses_innermost(tmp_path):
    src = FOO + "def bar(z):\n    pass\n\nfoo(1, bar(<|>))\n"
    s = sigs(tmp_path, src)
    assert [x["name"] for x in s] == ["bar"]
    assert s[0]["index"] == 0


def test_signature_outside_call_is_empty(tmp_path):
    s = sigs(tmp_path, FOO + "x = fo<|>o\n")
    assert s == []


def test_signature_after_closing_paren_is_empty(tmp_path):
    s = sigs(tmp_path, FOO + "foo(1, 2)<|>\n")
    assert s == []


def test_signature_empty_output_exact(tmp_path):
    p = put(tmp_path, "main.py", "x = 1\n")
    r = run_sith("signatures", p, 1, 0, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"signatures": []}


def test_signature_multiple_candidates_sorted(tmp_path):
    src = (
        "import random\n"
        "if random.random() > 0.5:\n"
        "    def h(a):\n"
        "        pass\n"
        "else:\n"
        "    def h(a, b):\n"
        "        pass\n"
        "\n"
        "h(<|>)\n"
    )
    s = sigs(tmp_path, src)
    assert [x["params"] for x in s] == [["a"], ["a", "b"]]


def test_signature_imported_function(tmp_path):
    put(tmp_path, "helper.py", "def hfn(alpha, beta=2):\n    '''Help.'''\n    return alpha\n")
    s = sigs(tmp_path, "from helper import hfn\nhfn(1, <|>)\n")
    assert len(s) == 1
    assert s[0]["name"] == "hfn"
    assert s[0]["params"] == ["alpha", "beta=2"]
    assert s[0]["index"] == 1
    assert s[0]["docstring"] == "Help."


# ---------------------------------------------------------------- stubs

HELPER_PY = (
    "def compute(a, b):\n"          # 1
    "    return None\n"             # 2
    "\n"                            # 3
    "class Widget:\n"               # 4
    "    def spin(self):\n"         # 5
    "        return 1\n"            # 6
    "\n"                            # 7
    "def make():\n"                 # 8
    "    return None\n"             # 9
)

HELPER_PYI = (
    "class Widget:\n"
    "    def spin(self) -> int: ...\n"
    "\n"
    "def compute(a: int, b: str) -> int: ...\n"
    "def make() -> Widget: ...\n"
    "def stub_only(q: int) -> str: ...\n"
)


@pytest.fixture(params=["adjacent", "stubs_file", "stubs_pkg"])
def stubbed(request, tmp_path):
    put(tmp_path, "helper.py", HELPER_PY)
    if request.param == "adjacent":
        put(tmp_path, "helper.pyi", HELPER_PYI)
    elif request.param == "stubs_file":
        put(tmp_path, "stubs/helper.pyi", HELPER_PYI)
    else:
        put(tmp_path, "stubs/helper/__init__.pyi", HELPER_PYI)
    return tmp_path


def test_stub_signature_annotations(stubbed):
    s = sigs(stubbed, "import helper\nhelper.compute(1, <|>)\n")
    assert len(s) == 1
    assert s[0]["name"] == "compute"
    assert s[0]["params"] == ["a: int", "b: str"]
    assert s[0]["description"] == "def compute(a: int, b: str) -> int"
    assert s[0]["index"] == 1


def nav(base, cmd, src, rel="main.py"):
    line, col, text = locate(src)
    path = put(base, rel, text)
    data = ok_json(run_sith(cmd, path, line, col, "--project", base, cwd=base))
    return data["definitions"]


def test_stub_infer_return_type(stubbed):
    defs = nav(stubbed, "infer", "import helper\n<|>x = helper.compute(1, 'a')\n")
    assert [(d["name"], d["full_name"]) for d in defs] == [("int", "builtins.int")]


def test_stub_infer_class_return(stubbed):
    defs = nav(stubbed, "infer", "import helper\n<|>w = helper.make()\n")
    assert len(defs) == 1
    assert defs[0]["name"] == "Widget"
    assert defs[0]["type"] == "instance"


def test_stub_complete_uses_annotations(stubbed):
    line, col, text = locate("import helper\nhelper.make().<|>\n")
    path = put(stubbed, "main.py", text)
    data = ok_json(run_sith("complete", path, line, col, "--project", stubbed, cwd=stubbed))
    assert "spin" in [c["name"] for c in data["completions"]]


def test_stub_complete_method_return(stubbed):
    line, col, text = locate("import helper\nhelper.make().spin().<|>\n")
    path = put(stubbed, "main.py", text)
    data = ok_json(run_sith("complete", path, line, col, "--project", stubbed, cwd=stubbed))
    assert "bit_length" in [c["name"] for c in data["completions"]]


def test_stub_goto_navigates_to_source(stubbed):
    defs = nav(stubbed, "goto", "import helper\nhelper.comp<|>ute(1, 'a')\n")
    assert [(d["name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("compute", "helper.py", 1, 4)
    ]


def test_stub_goto_stub_only_definition(stubbed):
    defs = nav(stubbed, "goto", "import helper\nhelper.stub_on<|>ly(1)\n")
    assert len(defs) == 1
    assert defs[0]["name"] == "stub_only"
    assert defs[0]["module_path"].endswith(".pyi")


def test_no_stub_signature_unannotated(tmp_path):
    put(tmp_path, "helper.py", HELPER_PY)
    s = sigs(tmp_path, "import helper\nhelper.compute(1, <|>)\n")
    assert len(s) == 1
    assert s[0]["params"] == ["a", "b"]
    assert s[0]["description"] == "def compute(a, b)"


# ---------------------------------------------------------------- dynamic params


def test_dynamic_param_inference_from_call_site(tmp_path):
    src = "def f(x):\n    return <|>x\n\nf(5)\n"
    defs = nav(tmp_path, "infer", src)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_dynamic_param_inference_flows_to_return(tmp_path):
    src = "def ident(x):\n    return x\n\n<|>y = ident('s')\n"
    defs = nav(tmp_path, "infer", src)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_annotation_beats_call_site(tmp_path):
    src = "def f(x: str):\n    return <|>x\n\nf(5)\n"
    defs = nav(tmp_path, "infer", src)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


# ---------------------------------------------------------------- references


def refs(base, src, rel="main.py", scope=None):
    line, col, text = locate(src)
    path = put(base, rel, text)
    args = ["references", path, line, col, "--project", base]
    if scope:
        args += ["--scope", scope]
    data = ok_json(run_sith(*args, cwd=base))
    out = the_list(data, "references")
    for r in out:
        assert {"module_path", "line", "column", "is_definition"} <= set(r), r
        assert isinstance(r["is_definition"], bool)
    return [(r["module_path"], r["line"], r["column"], r["is_definition"]) for r in out]


def test_references_file_scope(tmp_path):
    src = (
        "def foo():\n"          # 1
        "    pass\n"            # 2
        "\n"                    # 3
        "foo()\n"               # 4
        "x = [foo, <|>foo]\n"   # 5
    )
    assert refs(tmp_path, src) == [
        ("main.py", 1, 4, True),
        ("main.py", 4, 0, False),
        ("main.py", 5, 5, False),
        ("main.py", 5, 10, False),
    ]


def test_references_explicit_file_scope_ignores_other_files(tmp_path):
    put(tmp_path, "other.py", "from main import foo\nfoo()\n")
    src = "def foo():\n    pass\n\nfo<|>o()\n"
    assert refs(tmp_path, src, scope="file") == [
        ("main.py", 1, 4, True),
        ("main.py", 4, 0, False),
    ]


def test_references_local_variable_respects_scope(tmp_path):
    src = (
        "x = 1\n"               # 1
        "def f():\n"            # 2
        "    x = 2\n"           # 3
        "    return <|>x\n"     # 4
        "print(x)\n"            # 5
    )
    assert refs(tmp_path, src) == [
        ("main.py", 3, 4, True),
        ("main.py", 4, 11, False),
    ]


def test_references_module_variable_excludes_shadowing_local(tmp_path):
    src = (
        "<|>x = 1\n"            # 1
        "def f():\n"            # 2
        "    x = 2\n"           # 3
        "    return x\n"        # 4
        "print(x)\n"            # 5
    )
    assert refs(tmp_path, src) == [
        ("main.py", 1, 0, True),
        ("main.py", 5, 6, False),
    ]


def test_references_attribute(tmp_path):
    src = (
        "class A:\n"                 # 1
        "    def run(self):\n"       # 2
        "        pass\n"             # 3
        "\n"                         # 4
        "a = A()\n"                  # 5
        "a.r<|>un()\n"               # 6
    )
    assert refs(tmp_path, src) == [
        ("main.py", 2, 8, True),
        ("main.py", 6, 2, False),
    ]


def test_references_project_scope(tmp_path):
    put(tmp_path, "lib.py", "def func():\n    pass\n\nfunc()\n")
    put(tmp_path, "other.py", "def func():\n    return 2\n\nfunc()\n")
    src = "from lib import func\n\n<|>func()\n"
    assert refs(tmp_path, src, rel="app.py", scope="project") == [
        ("app.py", 1, 16, True),
        ("app.py", 3, 0, False),
        ("lib.py", 1, 4, True),
        ("lib.py", 4, 0, False),
    ]


def test_references_project_scope_subdir_paths(tmp_path):
    put(tmp_path, "pkg/__init__.py", "")
    put(tmp_path, "pkg/mod.py", "VALUE = 1\n")
    put(tmp_path, "pkg/use.py", "from pkg.mod import VALUE\nprint(VALUE)\n")
    src = "from pkg import mod\nprint(mod.VAL<|>UE)\n"
    got = refs(tmp_path, src, rel="app.py", scope="project")
    assert got == [
        ("app.py", 2, 10, False),
        ("pkg/mod.py", 1, 0, True),
        ("pkg/use.py", 1, 20, True),
        ("pkg/use.py", 2, 6, False),
    ]


# ---------------------------------------------------------------- search


def search(base, query):
    data = ok_json(run_sith("search", query, "--project", base, cwd=base))
    out = the_list(data, "definitions")
    for d in out:
        assert DEF_KEYS <= set(d), d
        assert "docstring" not in d
    return out


SEARCH_PROJECT = {
    "a.py": (
        "class Calculator:\n"           # 1
        "    pass\n"                    # 2
        "\n"                            # 3
        "def recalculate():\n"          # 4
        "    calc_local = 1\n"          # 5
        "    return calc_local\n"       # 6
        "\n"                            # 7
        "CALC = 3\n"                    # 8
    ),
    "b.py": (
        "def calc_total():\n"           # 1
        "    pass\n"                    # 2
        "\n"                            # 3
        "def unrelated():\n"            # 4
        "    pass\n"                    # 5
    ),
}


def make_search_project(base):
    for rel, text in SEARCH_PROJECT.items():
        put(base, rel, text)


def test_search_ranking(tmp_path):
    make_search_project(tmp_path)
    got = [(d["name"], d["module_path"], d["line"]) for d in search(tmp_path, "calc")]
    assert got == [
        ("CALC", "a.py", 8),
        ("Calculator", "a.py", 1),
        ("calc_total", "b.py", 1),
        ("recalculate", "a.py", 4),
    ]


def test_search_case_insensitive_and_fields(tmp_path):
    make_search_project(tmp_path)
    got = search(tmp_path, "CALCULATOR")
    assert len(got) == 1
    d = got[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "a.Calculator"
    assert d["module_path"] == "a.py"
    assert (d["line"], d["column"]) == (1, 6)
    assert d["description"] == "class Calculator"


def test_search_function_fields(tmp_path):
    make_search_project(tmp_path)
    got = search(tmp_path, "unrel")
    assert [(d["name"], d["type"], d["full_name"], d["line"], d["column"]) for d in got] == [
        ("unrelated", "function", "b.unrelated", 4, 4)
    ]


def test_search_excludes_locals(tmp_path):
    make_search_project(tmp_path)
    assert search(tmp_path, "calc_local") == []


def test_search_no_match(tmp_path):
    make_search_project(tmp_path)
    assert search(tmp_path, "zzzqqq") == []


# ---------------------------------------------------------------- names

NAMES_SRC = (
    "import os\n"                   # 1
    "from json import dumps\n"      # 2
    "\n"                            # 3
    "TOP = 1\n"                     # 4
    "\n"                            # 5
    "def outer():\n"                # 6
    "    inner_var = 2\n"           # 7
    "    def nested():\n"           # 8
    "        pass\n"                # 9
    "    return inner_var\n"        # 10
    "\n"                            # 11
    "class Box:\n"                  # 12
    "    attr = 3\n"                # 13
)


def names_cmd(base, *extra):
    path = put(base, "mod.py", NAMES_SRC)
    data = ok_json(run_sith("names", path, *extra, "--project", base, cwd=base))
    out = the_list(data, "definitions")
    for d in out:
        assert DEF_KEYS <= set(d), d
        assert d["is_definition"] is True
    return out


def test_names_module_level(tmp_path):
    got = [(d["name"], d["line"], d["column"]) for d in names_cmd(tmp_path)]
    assert got == [
        ("os", 1, 7),
        ("dumps", 2, 17),
        ("TOP", 4, 0),
        ("outer", 6, 4),
        ("Box", 12, 6),
    ]


def test_names_types(tmp_path):
    got = {d["name"]: d for d in names_cmd(tmp_path)}
    assert got["outer"]["type"] == "function"
    assert got["outer"]["full_name"] == "mod.outer"
    assert got["Box"]["type"] == "class"
    assert got["os"]["type"] == "module"
    assert got["outer"]["module_path"] == "mod.py"


def test_names_all_scopes(tmp_path):
    got = [(d["name"], d["line"], d["column"]) for d in names_cmd(tmp_path, "--all-scopes")]
    for item in [
        ("os", 1, 7),
        ("dumps", 2, 17),
        ("TOP", 4, 0),
        ("outer", 6, 4),
        ("inner_var", 7, 4),
        ("nested", 8, 8),
        ("Box", 12, 6),
        ("attr", 13, 4),
    ]:
        assert item in got, got
    assert got == sorted(got, key=lambda t: (t[1], t[2]))


def test_names_empty_file(tmp_path):
    path = put(tmp_path, "empty.py", "")
    data = ok_json(run_sith("names", path, cwd=tmp_path))
    assert the_list(data, "definitions") == []
