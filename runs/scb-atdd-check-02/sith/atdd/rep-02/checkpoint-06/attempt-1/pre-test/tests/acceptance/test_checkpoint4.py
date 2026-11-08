"""Acceptance tests for checkpoint 4: signatures, references, search, names,
stub (.pyi) support and dynamic parameter inference."""

import json

from conftest import locate, names, run_sith


def make_project(root, files):
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return root


def run_json(*args):
    proc = run_sith(*args)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith("\n")
    return json.loads(proc.stdout)


def result_list(data, key):
    """Extract the result array from the JSON object (keyed by ``key``)."""
    if isinstance(data, list):
        return data
    assert isinstance(data, dict)
    if key in data:
        assert isinstance(data[key], list)
        return data[key]
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def end_pos(src):
    lines = src.split("\n")
    return len(lines), len(lines[-1])


# ---------------------------------------------------------------- signatures


def signatures(root, rel, line=None, col=None):
    path = root / rel
    if line is None:
        line, col = end_pos(path.read_text(encoding="utf-8"))
    data = run_json("signatures", path, line, col, "--project", root)
    return result_list(data, "signatures")


def sig_at_end(tmp_path, src, rel="main.py"):
    make_project(tmp_path, {rel: src})
    return signatures(tmp_path, rel)


def test_signature_basic_second_param(tmp_path):
    src = "def add(a, b):\n    '''Add two numbers.'''\n    return a + b\n\nadd(1, "
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "add"
    assert s["params"] == ["a", "b"]
    assert s["index"] == 1
    assert s["description"] == "def add(a, b)"
    assert s["docstring"] == "Add two numbers."


def test_signature_first_param_right_after_paren(tmp_path):
    src = "def add(a, b):\n    return a + b\n\nadd("
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    assert sigs[0]["index"] == 0
    assert sigs[0]["docstring"] == ""


def test_signature_cursor_inside_closed_call(tmp_path):
    src = "def add(a, b):\n    return a + b\n\nadd(1, 2)\n"
    make_project(tmp_path, {"main.py": src})
    line, col = locate(src, "2)", offset=0)
    sigs = signatures(tmp_path, "main.py", line, col)
    assert len(sigs) == 1
    assert sigs[0]["index"] == 1


def test_signature_param_rendering_and_return_annotation(tmp_path):
    src = (
        "def f(a, b: int, c=3, d: str=None, *args: int, **kwargs: str) -> bool:\n"
        "    return True\n\nf("
    )
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["params"] == ["a", "b: int", "c=3", "d: str=None", "*args: int", "**kwargs: str"]
    assert s["description"] == (
        "def f(a, b: int, c=3, d: str=None, *args: int, **kwargs: str) -> bool"
    )


def test_signature_bare_star_params(tmp_path):
    src = "def f(*args, **kwargs):\n    pass\n\nf("
    sigs = sig_at_end(tmp_path, src)
    assert sigs[0]["params"] == ["*args", "**kwargs"]
    assert sigs[0]["description"] == "def f(*args, **kwargs)"


def test_signature_keyword_argument_maps_to_param(tmp_path):
    src = "def f(a, b, c):\n    pass\n\nf(1, c="
    sigs = sig_at_end(tmp_path, src)
    assert sigs[0]["index"] == 2


def test_signature_keyword_argument_before_positional_slot(tmp_path):
    src = "def f(a, b, c):\n    pass\n\nf(b="
    sigs = sig_at_end(tmp_path, src)
    assert sigs[0]["index"] == 1


def test_signature_extra_positional_maps_to_varargs(tmp_path):
    src = "def f(a, *args, **kwargs):\n    pass\n\nf(1, 2, 3, "
    sigs = sig_at_end(tmp_path, src)
    assert sigs[0]["index"] == 1


def test_signature_extra_positional_without_varargs_is_null(tmp_path):
    src = "def f(a, b):\n    pass\n\nf(1, 2, "
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    assert sigs[0]["index"] is None


def test_signature_unknown_keyword_maps_to_kwargs(tmp_path):
    src = "def f(a, *args, **kwargs):\n    pass\n\nf(1, zzz="
    sigs = sig_at_end(tmp_path, src)
    assert sigs[0]["index"] == 2


def test_signature_unknown_keyword_without_kwargs_is_null(tmp_path):
    src = "def f(a, b):\n    pass\n\nf(1, zzz="
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    assert sigs[0]["index"] is None


def test_signature_not_in_call_is_empty(tmp_path):
    src = "def f(a, b):\n    pass\n\nx = 1\nx"
    sigs = sig_at_end(tmp_path, src)
    assert sigs == []


def test_signature_after_closing_paren_is_empty(tmp_path):
    src = "def f(a, b):\n    pass\n\nf(1, 2) "
    sigs = sig_at_end(tmp_path, src)
    assert sigs == []


def test_signature_nested_call_uses_innermost(tmp_path):
    src = "def outer(a, b):\n    pass\n\ndef inner(x, y, z):\n    pass\n\nouter(1, inner(1, "
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    assert sigs[0]["name"] == "inner"
    assert sigs[0]["index"] == 1


def test_signature_method_excludes_self(tmp_path):
    src = (
        "class Calc:\n"
        "    def add(self, x, y=0) -> int:\n"
        "        '''Add.'''\n"
        "        return x + y\n\n"
        "c = Calc()\nc.add("
    )
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "add"
    assert s["params"] == ["x", "y=0"]
    assert s["description"] == "def add(x, y=0) -> int"
    assert s["index"] == 0
    assert s["docstring"] == "Add."


def test_signature_class_constructor(tmp_path):
    src = (
        "class Point:\n"
        "    def __init__(self, x, y):\n"
        "        self.x = x\n"
        "        self.y = y\n\n"
        "Point(1, "
    )
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "Point"
    assert s["params"] == ["x", "y"]
    assert s["index"] == 1


def test_signature_imported_function(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def helper(name, count=1):\n    return name * count\n",
        "main.py": "from helper import helper\n\nhelper('a', ",
    })
    sigs = signatures(tmp_path, "main.py")
    assert len(sigs) == 1
    assert sigs[0]["name"] == "helper"
    assert sigs[0]["params"] == ["name", "count=1"]
    assert sigs[0]["index"] == 1


def test_signature_overloads_return_multiple(tmp_path):
    src = (
        "from typing import overload\n\n"
        "@overload\n"
        "def conv(x: int) -> int: ...\n"
        "@overload\n"
        "def conv(x: str) -> str: ...\n"
        "def conv(x):\n"
        "    return x\n\n"
        "conv("
    )
    sigs = sig_at_end(tmp_path, src)
    assert len(sigs) >= 2
    descs = [s["description"] for s in sigs]
    assert "def conv(x: int) -> int" in descs
    assert "def conv(x: str) -> str" in descs
    assert descs.index("def conv(x: int) -> int") < descs.index("def conv(x: str) -> str")
    for s in sigs:
        assert s["name"] == "conv"
        assert s["index"] == 0


def test_signature_multiple_candidates_sorted(tmp_path):
    src = (
        "def first(a):\n    pass\n\n"
        "def second(a, b):\n    pass\n\n"
        "import sys\n"
        "if sys.argv:\n    fn = first\nelse:\n    fn = second\n\n"
        "fn("
    )
    sigs = sig_at_end(tmp_path, src)
    assert [s["name"] for s in sigs] == ["first", "second"]


def test_signature_output_format(tmp_path):
    src = "def add(a, b):\n    return a + b\n\nadd("
    make_project(tmp_path, {"main.py": src})
    line, col = end_pos(src)
    data = run_json("signatures", tmp_path / "main.py", line, col, "--project", tmp_path)
    assert isinstance(data, dict)
    assert isinstance(data["signatures"], list)
    s = data["signatures"][0]
    assert set(s) >= {"name", "params", "index", "description", "docstring"}


# ---------------------------------------------------------------- references


def references(root, rel, needle, occurrence=-1, offset=0, scope=None):
    path = root / rel
    line, col = locate(path.read_text(encoding="utf-8"), needle, occurrence, offset)
    args = ["references", path, line, col, "--project", root]
    if scope:
        args += ["--scope", scope]
    return result_list(run_json(*args), "references")


def refpos(refs):
    return [(r["module_path"], r["line"], r["column"], r["is_definition"]) for r in refs]


def test_references_file_scope_basic(tmp_path):
    src = "x = 1\nprint(x)\n\ndef g():\n    return x + 1\n"
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "x", occurrence=1)
    assert refpos(refs) == [
        ("main.py", 1, 0, True),
        ("main.py", 2, 6, False),
        ("main.py", 5, 11, False),
    ]


def test_references_from_definition_site(tmp_path):
    src = "def helper():\n    pass\n\nhelper()\nhelper()\n"
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "helper", occurrence=0)
    assert refpos(refs) == [
        ("main.py", 1, 4, True),
        ("main.py", 4, 0, False),
        ("main.py", 5, 0, False),
    ]


def test_references_exclude_shadowed_local(tmp_path):
    src = (
        "value = 1\n"
        "def f():\n"
        "    value = 2\n"
        "    return value\n"
        "print(value)\n"
    )
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "print(value)", offset=6)
    assert refpos(refs) == [
        ("main.py", 1, 0, True),
        ("main.py", 5, 6, False),
    ]
    local = references(tmp_path, "main.py", "return value", offset=7)
    assert refpos(local) == [
        ("main.py", 3, 4, True),
        ("main.py", 4, 11, False),
    ]


def test_references_default_scope_is_file(tmp_path):
    make_project(tmp_path, {
        "a.py": "def helper():\n    return 1\n",
        "b.py": "from a import helper\n\nhelper()\n",
    })
    refs = references(tmp_path, "b.py", "helper", occurrence=-1)
    assert {r["module_path"] for r in refs} == {"b.py"}
    assert refpos(refs) == [
        ("b.py", 1, 14, True),
        ("b.py", 3, 0, False),
    ]
    explicit = references(tmp_path, "b.py", "helper", occurrence=-1, scope="file")
    assert explicit == refs


def test_references_project_scope(tmp_path):
    make_project(tmp_path, {
        "a.py": "def helper():\n    return 1\n\nhelper()\n",
        "b.py": "from a import helper\n\nhelper()\n",
        "c.py": "def helper():\n    return 2\n\nhelper()\n",
        "pkg/__init__.py": "",
        "pkg/d.py": "import a\n\na.helper()\n",
    })
    refs = references(tmp_path, "b.py", "helper", occurrence=-1, scope="project")
    assert refpos(refs) == [
        ("a.py", 1, 4, True),
        ("a.py", 4, 0, False),
        ("b.py", 1, 14, True),
        ("b.py", 3, 0, False),
        ("pkg/d.py", 3, 2, False),
    ]


def test_references_attribute_method(tmp_path):
    src = (
        "class A:\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "class B:\n"
        "    def run(self):\n"
        "        return 2\n\n"
        "a = A()\n"
        "a.run()\n"
        "b = B()\n"
        "b.run()\n"
    )
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "a.run", offset=2)
    assert refpos(refs) == [
        ("main.py", 2, 8, True),
        ("main.py", 10, 2, False),
    ]


# ---------------------------------------------------------------- search


def search(root, query):
    return result_list(run_json("search", query, "--project", root), "definitions")


SEARCH_PROJECT = {
    "alpha.py": (
        "calc = 1\n"
        "\n"
        "def recalculate(x):\n"
        "    calc_local = x\n"
        "    return calc_local\n"
    ),
    "beta.py": (
        "class Calculator:\n"
        "    '''A calculator.'''\n"
        "    def calc_total(self):\n"
        "        return 0\n"
        "\n"
        "CALC = 2\n"
        "unrelated = 3\n"
    ),
}


def test_search_ranking_and_fields(tmp_path):
    make_project(tmp_path, SEARCH_PROJECT)
    res = search(tmp_path, "calc")
    got = [(r["name"], r["module_path"], r["line"], r["column"]) for r in res]
    assert got == [
        ("calc", "alpha.py", 1, 0),
        ("CALC", "beta.py", 6, 0),
        ("Calculator", "beta.py", 1, 6),
        ("calc_total", "beta.py", 3, 8),
        ("recalculate", "alpha.py", 3, 4),
    ]
    for r in res:
        assert "docstring" not in r
        assert set(r) >= {"name", "type", "full_name", "module_path", "line",
                          "column", "description"}
    calc_cls = res[2]
    assert calc_cls["type"] == "class"
    assert calc_cls["full_name"] == "beta.Calculator"
    assert calc_cls["description"] == "class Calculator"
    rec = res[4]
    assert rec["type"] == "function"
    assert rec["full_name"] == "alpha.recalculate"
    assert rec["description"] == "def recalculate(x)"


def test_search_excludes_function_locals(tmp_path):
    make_project(tmp_path, SEARCH_PROJECT)
    res = search(tmp_path, "local")
    assert res == []


def test_search_case_insensitive(tmp_path):
    make_project(tmp_path, SEARCH_PROJECT)
    res = search(tmp_path, "CULATOR")
    assert [r["name"] for r in res] == ["Calculator"]


def test_search_no_match(tmp_path):
    make_project(tmp_path, SEARCH_PROJECT)
    assert search(tmp_path, "zzzznothing") == []


def test_search_subdirectory_paths(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/tools.py": "def widget_maker():\n    pass\n",
        "widget.py": "WIDGET_COUNT = 0\n",
    })
    res = search(tmp_path, "widget")
    got = [(r["name"], r["module_path"], r["line"]) for r in res]
    assert got == [
        ("widget_maker", "pkg/tools.py", 1),
        ("WIDGET_COUNT", "widget.py", 1),
    ]


# ---------------------------------------------------------------- names


NAMES_SRC = (
    "import os\n"
    "from os import path\n"
    "\n"
    "CONST = 1\n"
    "\n"
    "def func(arg):\n"
    "    local_var = arg\n"
    "    return local_var\n"
    "\n"
    "class Klass:\n"
    "    attr = 2\n"
    "    def method(self):\n"
    "        inner = 3\n"
    "        return inner\n"
)


def names_cmd(root, rel, all_scopes=False):
    args = ["names", root / rel, "--project", root]
    if all_scopes:
        args.append("--all-scopes")
    return result_list(run_json(*args), "definitions")


def test_names_module_level(tmp_path):
    make_project(tmp_path, {"mod.py": NAMES_SRC})
    res = names_cmd(tmp_path, "mod.py")
    got = [(r["name"], r["line"], r["column"]) for r in res]
    assert got == [
        ("os", 1, 7),
        ("path", 2, 15),
        ("CONST", 4, 0),
        ("func", 6, 4),
        ("Klass", 10, 6),
    ]
    for r in res:
        assert r["is_definition"] is True
        assert r["module_path"] == "mod.py"
    func = res[3]
    assert func["type"] == "function"
    assert func["description"] == "def func(arg)"
    assert res[4]["type"] == "class"


def test_names_all_scopes(tmp_path):
    make_project(tmp_path, {"mod.py": NAMES_SRC})
    res = names_cmd(tmp_path, "mod.py", all_scopes=True)
    got = [(r["name"], r["line"], r["column"]) for r in res]
    for expected in [
        ("os", 1, 7), ("path", 2, 15), ("CONST", 4, 0), ("func", 6, 4),
        ("local_var", 7, 4), ("Klass", 10, 6), ("attr", 11, 4),
        ("method", 12, 8), ("inner", 13, 8),
    ]:
        assert expected in got
    assert [(l, c) for _, l, c in got] == sorted((l, c) for _, l, c in got)
    assert all(r["is_definition"] is True for r in res)


def test_names_empty_file(tmp_path):
    make_project(tmp_path, {"empty.py": ""})
    assert names_cmd(tmp_path, "empty.py") == []


# ---------------------------------------------------------------- stubs


def nav_end(command, root, rel, follow=False):
    path = root / rel
    line, col = end_pos(path.read_text(encoding="utf-8").rstrip("\n"))
    args = [command, path, line, col, "--project", root]
    if follow:
        args.append("--follow-imports")
    return result_list(run_json(*args), "definitions")


def nav_at(command, root, rel, needle, occurrence=-1, offset=0, follow=False):
    path = root / rel
    line, col = locate(path.read_text(encoding="utf-8"), needle, occurrence, offset)
    args = [command, path, line, col, "--project", root]
    if follow:
        args.append("--follow-imports")
    return result_list(run_json(*args), "definitions")


STUB_RUNTIME = (
    "def compute(a, b):\n"
    "    return do_magic(a, b)\n"
    "\n"
    "class Box:\n"
    "    def __init__(self):\n"
    "        self.value = do_magic()\n"
)
STUB_PYI = (
    "def compute(a: int, b: str) -> int: ...\n"
    "\n"
    "class Box:\n"
    "    value: str\n"
    "    def __init__(self) -> None: ...\n"
)


def test_stub_adjacent_signature(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "foo.pyi": STUB_PYI,
        "main.py": "from foo import compute\n\ncompute(1, ",
    })
    sigs = signatures(tmp_path, "main.py")
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "compute"
    assert s["params"] == ["a: int", "b: str"]
    assert s["description"] == "def compute(a: int, b: str) -> int"
    assert s["index"] == 1


def test_stub_adjacent_infer_return_type(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "foo.pyi": STUB_PYI,
        "main.py": "from foo import compute\n\nresult = compute(1, 'x')\nresult\n",
    })
    defs = nav_end("infer", tmp_path, "main.py")
    assert len(defs) == 1
    assert defs[0]["type"] == "instance"
    assert defs[0]["full_name"] == "builtins.int"


def test_stub_overrides_inferred_return(tmp_path):
    make_project(tmp_path, {
        "foo.py": "def make():\n    return [1, 2]\n",
        "foo.pyi": "def make() -> str: ...\n",
        "main.py": "from foo import make\n\nr = make()\nr\n",
    })
    defs = nav_end("infer", tmp_path, "main.py")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_stub_attribute_completion(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "foo.pyi": STUB_PYI,
        "main.py": "from foo import Box\n\nb = Box()\nb.value.",
    })
    path = tmp_path / "main.py"
    line, col = end_pos(path.read_text(encoding="utf-8"))
    data = run_json("complete", path, line, col, "--project", tmp_path)
    got = names(data["completions"])
    assert "upper" in got
    assert "startswith" in got


def test_stub_goto_navigates_to_source(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "foo.pyi": STUB_PYI,
        "main.py": "from foo import compute\n\ncompute\n",
    })
    defs = nav_end("goto", tmp_path, "main.py", follow=True)
    assert len(defs) == 1
    assert (defs[0]["module_path"], defs[0]["line"], defs[0]["column"]) == ("foo.py", 1, 4)


def test_stub_only_definition_goto_uses_stub(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "foo.pyi": STUB_PYI + "\ndef stub_only(x: int) -> int: ...\n",
        "main.py": "from foo import stub_only\n\nstub_only\n",
    })
    defs = nav_end("goto", tmp_path, "main.py", follow=True)
    assert len(defs) == 1
    assert (defs[0]["module_path"], defs[0]["line"], defs[0]["column"]) == ("foo.pyi", 7, 4)


def test_stub_in_stubs_directory(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "stubs/foo.pyi": STUB_PYI,
        "main.py": "from foo import compute\n\nr = compute(1, 'x')\nr\n",
    })
    defs = nav_end("infer", tmp_path, "main.py")
    assert [d["full_name"] for d in defs] == ["builtins.int"]
    (tmp_path / "main.py").write_text("from foo import compute\n\ncompute(", encoding="utf-8")
    sigs = signatures(tmp_path, "main.py")
    assert sigs[0]["params"] == ["a: int", "b: str"]


def test_stub_in_stubs_package_init(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "stubs/foo/__init__.pyi": STUB_PYI,
        "main.py": "from foo import compute\n\ncompute(",
    })
    sigs = signatures(tmp_path, "main.py")
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["a: int", "b: str"]
    assert sigs[0]["description"] == "def compute(a: int, b: str) -> int"


def test_adjacent_stub_preferred_over_stubs_dir(tmp_path):
    make_project(tmp_path, {
        "foo.py": STUB_RUNTIME,
        "foo.pyi": "def compute(a: int, b: str) -> int: ...\n",
        "stubs/foo.pyi": "def compute(a: float, b: bytes) -> bytes: ...\n",
        "main.py": "from foo import compute\n\ncompute(",
    })
    sigs = signatures(tmp_path, "main.py")
    assert sigs[0]["params"] == ["a: int", "b: str"]


# ---------------------------------------------------------------- dynamic params


def test_dynamic_param_inference_from_call_site(tmp_path):
    src = "def double(x):\n    return x\n\ndouble(42)\n"
    make_project(tmp_path, {"main.py": src})
    defs = nav_at("infer", tmp_path, "main.py", "return x", offset=7)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_dynamic_param_inference_multiple_call_sites(tmp_path):
    src = "def ident(x):\n    return x\n\nident(1)\nident('s')\n"
    make_project(tmp_path, {"main.py": src})
    defs = nav_at("infer", tmp_path, "main.py", "return x", offset=7)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


def test_dynamic_param_inference_not_from_other_files(tmp_path):
    make_project(tmp_path, {
        "lib.py": "def ident(x):\n    return x\n",
        "user.py": "from lib import ident\n\nident(42)\n",
    })
    defs = nav_at("infer", tmp_path, "lib.py", "return x", offset=7)
    assert defs == []


def test_annotation_beats_dynamic_inference(tmp_path):
    src = "def f(x: str):\n    return x\n\nf(42)\n"
    make_project(tmp_path, {"main.py": src})
    defs = nav_at("infer", tmp_path, "main.py", "return x", offset=7)
    assert [d["full_name"] for d in defs] == ["builtins.str"]
