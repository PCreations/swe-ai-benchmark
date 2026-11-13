"""Acceptance tests for checkpoint 4: signatures, references, search, names, stubs."""
import json

import pytest

from conftest import run_sith

DEF_KEYS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}
SEARCH_KEYS = DEF_KEYS - {"docstring"}
SIG_KEYS = {"name", "params", "index", "description", "docstring"}
REF_KEYS = {"module_path", "line", "column", "is_definition"}


def make_project(tmp_path, files):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def locate(source, needle, occurrence=1, offset=0):
    """1-based line, 0-based col of n-th occurrence of needle (+offset)."""
    idx = -1
    for _ in range(occurrence):
        idx = source.index(needle, idx + 1)
    idx += offset
    line = source.count("\n", 0, idx) + 1
    col = idx - (source.rfind("\n", 0, idx) + 1)
    return line, col


def end_of(source, needle, occurrence=1):
    """Cursor position just after the n-th occurrence of needle."""
    return locate(source, needle, occurrence, len(needle))


def the_list(res, key=None):
    """Output is a JSON object with a single list-valued key."""
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert isinstance(data, dict), data
    if key is not None:
        assert list(data.keys()) == [key], data
    assert len(data) == 1, data
    (value,) = data.values()
    assert isinstance(value, list), data
    return value


def compact(res):
    obj = json.loads(res.stdout)
    assert res.stdout == json.dumps(obj, separators=(",", ":")) + "\n"


# ====================================================================== signatures


def sigs(tmp_path, files, main, pos):
    root = make_project(tmp_path, files)
    line, col = pos
    res = run_sith(["signatures", root / main, line, col, "--project", root], tmp_path)
    out = the_list(res, "signatures")
    for s in out:
        assert set(s.keys()) == SIG_KEYS, s
    return out


def one_sig(tmp_path, files, main, pos):
    out = sigs(tmp_path, files, main, pos)
    assert len(out) == 1, out
    return out[0]


SIG_SRC = '''\
def helper(a, b=2):
    """Add things."""
    return a + b


def typed(x: int, y: int = 3) -> bool:
    return True


def varargs(a, *args, **kwargs):
    pass


def ann_var(*args: int, **kwargs: str):
    pass


def kwonly(a, *, key=None):
    pass


class Calc:
    def __init__(self, start, step=1):
        self.start = start

    def add(self, n):
        """Add n."""
        return n


c = Calc(0)
'''


def sig_case(tmp_path, call, cursor_after=None):
    src = SIG_SRC + call + "\n"
    needle = cursor_after if cursor_after is not None else call
    return one_sig(tmp_path, {"main.py": src}, "main.py", end_of(src, needle, src.count(needle)))


def test_signatures_basic_fields(tmp_path):
    s = sig_case(tmp_path, "helper(")
    assert s["name"] == "helper"
    assert s["params"] == ["a", "b=2"]
    assert s["index"] == 0
    assert s["description"] == "def helper(a, b=2)"
    assert s["docstring"] == "Add things."


def test_signatures_output_compact_json(tmp_path):
    src = SIG_SRC + "helper(\n"
    root = make_project(tmp_path, {"main.py": src})
    line, col = end_of(src, "helper(", 2)
    res = run_sith(["signatures", root / "main.py", line, col, "--project", root], tmp_path)
    assert res.returncode == 0, res.stderr
    compact(res)


def test_signatures_second_positional(tmp_path):
    s = sig_case(tmp_path, "helper(1, ")
    assert s["index"] == 1


def test_signatures_cursor_inside_first_argument(tmp_path):
    src = SIG_SRC + "helper(abc, 5)\n"
    pos = locate(src, "abc, 5", 1, 1)
    s = one_sig(tmp_path, {"main.py": src}, "main.py", pos)
    assert s["name"] == "helper"
    assert s["index"] == 0


def test_signatures_too_many_positionals_is_null(tmp_path):
    s = sig_case(tmp_path, "helper(1, 2, ")
    assert s["index"] is None


def test_signatures_annotated_params_and_return(tmp_path):
    s = sig_case(tmp_path, "typed(")
    assert s["params"] == ["x: int", "y: int=3"]
    assert s["description"] == "def typed(x: int, y: int=3) -> bool"
    assert s["docstring"] == ""


def test_signatures_keyword_argument_maps_to_param(tmp_path):
    s = sig_case(tmp_path, "typed(1, y=")
    assert s["index"] == 1


def test_signatures_keyword_first_maps_by_name(tmp_path):
    s = sig_case(tmp_path, "helper(b=")
    assert s["index"] == 1


def test_signatures_unknown_keyword_without_kwargs_is_null(tmp_path):
    s = sig_case(tmp_path, "helper(1, zzz=")
    assert s["index"] is None


def test_signatures_star_params_rendering(tmp_path):
    s = sig_case(tmp_path, "varargs(")
    assert s["params"] == ["a", "*args", "**kwargs"]
    assert s["description"] == "def varargs(a, *args, **kwargs)"


def test_signatures_annotated_star_params(tmp_path):
    s = sig_case(tmp_path, "ann_var(")
    assert s["params"] == ["*args: int", "**kwargs: str"]


def test_signatures_extra_positional_maps_to_args(tmp_path):
    s = sig_case(tmp_path, "varargs(1, 2, 3, ")
    assert s["index"] == 1


def test_signatures_unknown_keyword_maps_to_kwargs(tmp_path):
    s = sig_case(tmp_path, "varargs(1, other=")
    assert s["index"] == 2


def test_signatures_keyword_only_param(tmp_path):
    s = sig_case(tmp_path, "kwonly(1, key=")
    assert s["index"] is not None
    assert s["params"][s["index"]] == "key=None"


def test_signatures_method_excludes_self(tmp_path):
    s = sig_case(tmp_path, "c.add(")
    assert s["name"] == "add"
    assert s["params"] == ["n"]
    assert s["index"] == 0
    assert s["description"] == "def add(n)"
    assert s["docstring"] == "Add n."


def test_signatures_class_constructor(tmp_path):
    s = sig_case(tmp_path, "Calc(1, ")
    assert s["name"] == "Calc"
    assert s["params"] == ["start", "step=1"]
    assert s["index"] == 1


def test_signatures_nested_call_uses_innermost(tmp_path):
    s = sig_case(tmp_path, "helper(typed(")
    assert s["name"] == "typed"
    assert s["index"] == 0


def test_signatures_after_inner_call_closed(tmp_path):
    s = sig_case(tmp_path, "helper(typed(1), ")
    assert s["name"] == "helper"
    assert s["index"] == 1


def test_signatures_outside_call_is_empty(tmp_path):
    src = SIG_SRC + "helper(1, 2)\nx = 1\n"
    pos = end_of(src, "x = 1")
    assert sigs(tmp_path, {"main.py": src}, "main.py", pos) == []


def test_signatures_after_closing_paren_is_empty(tmp_path):
    src = SIG_SRC + "helper(1, 2)\n"
    pos = end_of(src, "helper(1, 2)")
    assert sigs(tmp_path, {"main.py": src}, "main.py", pos) == []


def test_signatures_multiline_call(tmp_path):
    src = SIG_SRC + "helper(\n    1,\n    "
    lines = src.split("\n")
    s = one_sig(tmp_path, {"main.py": src}, "main.py", (len(lines), len(lines[-1])))
    assert s["name"] == "helper"
    assert s["index"] == 1


def test_signatures_imported_function(tmp_path):
    files = {
        "lib.py": 'def scale(value, factor=10):\n    """Scale it."""\n    return value * factor\n',
        "main.py": "from lib import scale\nscale(1, \n",
    }
    s = one_sig(tmp_path, files, "main.py", end_of(files["main.py"], "scale(1, "))
    assert s["name"] == "scale"
    assert s["params"] == ["value", "factor=10"]
    assert s["index"] == 1
    assert s["docstring"] == "Scale it."


# ======================================================================= stubs


STUB_FILES = {
    "shapes.py": (
        "def area(w, h):\n"
        "    return w * h\n"
        "\n"
        "\n"
        "def label():\n"
        "    return 1\n"
        "\n"
        "\n"
        "class Box:\n"
        "    def __init__(self):\n"
        "        pass\n"
        "\n"
        "\n"
        "def make():\n"
        "    return None\n"
    ),
    "shapes.pyi": (
        "VERSION: str\n"
        "\n"
        "def area(w: float, h: float) -> float: ...\n"
        "def label() -> str: ...\n"
        "\n"
        "class Box:\n"
        "    width: int\n"
        "    height: int\n"
        "    def __init__(self) -> None: ...\n"
        "\n"
        "def make() -> Box: ...\n"
    ),
}


def test_stub_signature_annotations(tmp_path):
    main = "import shapes\nshapes.area(1, \n"
    files = dict(STUB_FILES, **{"main.py": main})
    s = one_sig(tmp_path, files, "main.py", end_of(main, "shapes.area(1, "))
    assert s["name"] == "area"
    assert s["params"] == ["w: float", "h: float"]
    assert s["index"] == 1
    assert s["description"] == "def area(w: float, h: float) -> float"


def nav(cmd, tmp_path, files, main, pos):
    root = make_project(tmp_path, files)
    line, col = pos
    res = run_sith([cmd, root / main, line, col, "--project", root], tmp_path)
    out = the_list(res, "definitions")
    for d in out:
        assert set(d.keys()) == DEF_KEYS, d
    return out


def test_stub_return_type_overrides_inferred(tmp_path):
    main = "import shapes\nres = shapes.label()\nres\n"
    files = dict(STUB_FILES, **{"main.py": main})
    defs = nav("infer", tmp_path, files, "main.py", locate(main, "res\n"))
    assert len(defs) == 1, defs
    assert defs[0]["name"] == "str"
    assert defs[0]["full_name"] == "builtins.str"


def test_stub_return_type_class_instance(tmp_path):
    main = "from shapes import make\nb = make()\nb\n"
    files = dict(STUB_FILES, **{"main.py": main})
    defs = nav("infer", tmp_path, files, "main.py", locate(main, "b\n"))
    assert len(defs) == 1, defs
    assert defs[0]["name"] == "Box"


def test_stub_attributes_used_for_completion(tmp_path):
    main = "import shapes\nshapes.make()."
    files = dict(STUB_FILES, **{"main.py": main})
    root = make_project(tmp_path, files)
    res = run_sith(["complete", root / "main.py", 2, len("shapes.make()."), "--project", root], tmp_path)
    assert res.returncode == 0, res.stderr
    names = [c["name"] for c in json.loads(res.stdout)["completions"]]
    assert "width" in names
    assert "height" in names


def test_stub_goto_navigates_to_source(tmp_path):
    main = "import shapes\nshapes.area\n"
    files = dict(STUB_FILES, **{"main.py": main})
    defs = nav("goto", tmp_path, files, "main.py", locate(main, "area\n"))
    assert len(defs) == 1, defs
    assert defs[0]["module_path"] == "shapes.py"
    assert defs[0]["line"] == 1


def test_stub_goto_stub_only_definition(tmp_path):
    main = "import shapes\nshapes.VERSION\n"
    files = dict(STUB_FILES, **{"main.py": main})
    defs = nav("goto", tmp_path, files, "main.py", locate(main, "VERSION\n"))
    assert len(defs) == 1, defs
    assert defs[0]["module_path"] == "shapes.pyi"
    assert defs[0]["line"] == 1


def test_stubs_directory_module_stub(tmp_path):
    files = {
        "geo.py": "def dist(a, b):\n    return 0\n",
        "stubs/geo.pyi": "def dist(a: int, b: int) -> int: ...\n",
        "main.py": "import geo\ngeo.dist(\n",
    }
    s = one_sig(tmp_path, files, "main.py", end_of(files["main.py"], "geo.dist("))
    assert s["params"] == ["a: int", "b: int"]
    assert s["description"] == "def dist(a: int, b: int) -> int"


def test_stubs_directory_package_stub(tmp_path):
    files = {
        "pkg/__init__.py": "def fetch(url):\n    return 1\n",
        "stubs/pkg/__init__.pyi": "def fetch(url: str) -> bytes: ...\n",
        "main.py": "import pkg\ndata = pkg.fetch('x')\ndata\npkg.fetch(\n",
    }
    main = files["main.py"]
    s = one_sig(tmp_path, files, "main.py", end_of(main, "pkg.fetch(", 2))
    assert s["params"] == ["url: str"]
    defs = nav("infer", tmp_path, files, "main.py", locate(main, "data\n", 1))
    assert len(defs) == 1, defs
    assert defs[0]["name"] == "bytes"


def test_inline_stub_preferred_over_stubs_dir(tmp_path):
    files = {
        "geo.py": "def dist(a, b):\n    return 0\n",
        "geo.pyi": "def dist(a: float, b: float) -> float: ...\n",
        "stubs/geo.pyi": "def dist(a: int, b: int) -> int: ...\n",
        "main.py": "import geo\ngeo.dist(\n",
    }
    s = one_sig(tmp_path, files, "main.py", end_of(files["main.py"], "geo.dist("))
    assert s["params"] == ["a: float", "b: float"]


# ============================================================ dynamic param inference


def test_dynamic_param_inference_from_call_site(tmp_path):
    main = "def double(n):\n    return n\n\n\ndouble('ab')\n"
    defs = nav("infer", tmp_path, {"main.py": main}, "main.py", locate(main, "n\n"))
    assert [d["name"] for d in defs] == ["str"]


def test_annotation_wins_over_call_site(tmp_path):
    main = "def double(n: int):\n    return n\n\n\ndouble('ab')\n"
    defs = nav("infer", tmp_path, {"main.py": main}, "main.py", locate(main, "n\n"))
    assert [d["name"] for d in defs] == ["int"]


# ======================================================================= references


def refs(tmp_path, files, main, pos, scope=None):
    root = make_project(tmp_path, files)
    line, col = pos
    args = ["references", root / main, line, col]
    if scope:
        args += ["--scope", scope]
    args += ["--project", root]
    res = run_sith(args, tmp_path)
    out = the_list(res)
    for r in out:
        assert set(r.keys()) == REF_KEYS, r
    return [(r["module_path"], r["line"], r["column"], r["is_definition"]) for r in out]


def test_references_in_file(tmp_path):
    src = "def foo():\n    pass\n\n\nfoo()\ny = foo\n"
    out = refs(tmp_path, {"main.py": src}, "main.py", locate(src, "foo()"))
    assert out == [
        ("main.py", 1, 4, True),
        ("main.py", 5, 0, False),
        ("main.py", 6, 4, False),
    ]


def test_references_from_definition_site(tmp_path):
    src = "value = 1\nprint(value)\nz = value + 1\n"
    out = refs(tmp_path, {"main.py": src}, "main.py", locate(src, "value"))
    assert out == [
        ("main.py", 1, 0, True),
        ("main.py", 2, 6, False),
        ("main.py", 3, 4, False),
    ]


def test_references_output_compact(tmp_path):
    src = "value = 1\nprint(value)\n"
    root = make_project(tmp_path, {"main.py": src})
    res = run_sith(["references", root / "main.py", 1, 0, "--project", root], tmp_path)
    assert res.returncode == 0, res.stderr
    compact(res)


def test_references_excludes_shadowing_local(tmp_path):
    src = (
        "x = 1\n"
        "\n"
        "\n"
        "def f():\n"
        "    x = 2\n"
        "    return x\n"
        "\n"
        "\n"
        "print(x)\n"
    )
    out = refs(tmp_path, {"main.py": src}, "main.py", locate(src, "print(x)", 1, 6))
    assert out == [("main.py", 1, 0, True), ("main.py", 9, 6, False)]


def test_references_local_variable(tmp_path):
    src = (
        "x = 1\n"
        "\n"
        "\n"
        "def f():\n"
        "    x = 2\n"
        "    return x\n"
    )
    out = refs(tmp_path, {"main.py": src}, "main.py", locate(src, "return x", 1, 7))
    assert out == [("main.py", 5, 4, True), ("main.py", 6, 11, False)]


def test_references_method_attribute(tmp_path):
    src = (
        "class C:\n"
        "    def run(self):\n"
        "        pass\n"
        "\n"
        "\n"
        "c = C()\n"
        "c.run()\n"
    )
    out = refs(tmp_path, {"main.py": src}, "main.py", locate(src, "run()"))
    assert out == [("main.py", 2, 8, True), ("main.py", 7, 2, False)]


PROJ_REFS = {
    "lib.py": "def helper():\n    return 1\n",
    "a.py": "from lib import helper\n\nhelper()\n",
    "b.py": "import lib\n\nlib.helper()\n",
    "c.py": "def helper():\n    return 2\n\n\nhelper()\n",
}


def test_references_default_scope_is_file(tmp_path):
    out = refs(tmp_path, PROJ_REFS, "a.py", locate(PROJ_REFS["a.py"], "helper()"))
    assert out == [("a.py", 1, 16, True), ("a.py", 3, 0, False)]


def test_references_explicit_file_scope(tmp_path):
    out = refs(tmp_path, PROJ_REFS, "a.py", locate(PROJ_REFS["a.py"], "helper()"), scope="file")
    assert out == [("a.py", 1, 16, True), ("a.py", 3, 0, False)]


def test_references_project_scope_same_symbol_only(tmp_path):
    out = refs(tmp_path, PROJ_REFS, "a.py", locate(PROJ_REFS["a.py"], "helper()"), scope="project")
    assert out == [
        ("a.py", 1, 16, True),
        ("a.py", 3, 0, False),
        ("b.py", 3, 4, False),
        ("lib.py", 1, 4, True),
    ]


def test_references_project_scope_from_unrelated_definition(tmp_path):
    out = refs(tmp_path, PROJ_REFS, "c.py", locate(PROJ_REFS["c.py"], "helper"), scope="project")
    assert out == [("c.py", 1, 4, True), ("c.py", 5, 0, False)]


# =========================================================================== search


SEARCH_FILES = {
    "a.py": "def recalculate():\n    calc_local = 1\n    return calc_local\n",
    "b.py": "class Calculator:\n    def calculate(self):\n        inner_calc = 2\n        return inner_calc\n",
    "c.py": "calc = 1\nOTHER = 2\n",
    "d.py": "import os\n\n\ndef unrelated():\n    pass\n",
}


def search(tmp_path, files, query):
    root = make_project(tmp_path, files)
    res = run_sith(["search", query, "--project", root], tmp_path)
    out = the_list(res)
    for d in out:
        assert set(d.keys()) == SEARCH_KEYS, d
    return out


def test_search_ranking_and_fields(tmp_path):
    out = search(tmp_path, SEARCH_FILES, "calc")
    assert [(d["name"], d["module_path"], d["line"]) for d in out] == [
        ("calc", "c.py", 1),
        ("Calculator", "b.py", 1),
        ("calculate", "b.py", 2),
        ("recalculate", "a.py", 1),
    ]
    by = {d["name"]: d for d in out}
    assert by["Calculator"]["type"] == "class"
    assert by["Calculator"]["column"] == 6
    assert by["Calculator"]["full_name"] == "b.Calculator"
    assert by["recalculate"]["type"] == "function"
    assert by["recalculate"]["column"] == 4
    assert by["recalculate"]["description"] == "def recalculate()"
    assert by["calc"]["full_name"] == "c.calc"


def test_search_case_insensitive(tmp_path):
    out = search(tmp_path, SEARCH_FILES, "CALCULATOR")
    assert [d["name"] for d in out] == ["Calculator"]


def test_search_excludes_locals(tmp_path):
    assert search(tmp_path, SEARCH_FILES, "local") == []
    assert search(tmp_path, SEARCH_FILES, "inner") == []


def test_search_no_match(tmp_path):
    assert search(tmp_path, SEARCH_FILES, "zzzz") == []


def test_search_prefix_group_sorted_by_path(tmp_path):
    files = {
        "z.py": "def make_two():\n    pass\n",
        "m.py": "\n\ndef make_one():\n    pass\n",
        "a.py": "x = 1\nremake = 2\n",
    }
    out = search(tmp_path, files, "make")
    assert [(d["name"], d["module_path"]) for d in out] == [
        ("make_one", "m.py"),
        ("make_two", "z.py"),
        ("remake", "a.py"),
    ]


def test_search_subdirectory_module_path(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/tool.py": "class Hammer:\n    pass\n"}
    out = search(tmp_path, files, "hammer")
    assert len(out) == 1
    assert out[0]["module_path"] == "pkg/tool.py"
    assert out[0]["full_name"] == "pkg.tool.Hammer"


# ============================================================================ names


NAMES_SRC = '''\
import os
from sys import path as sp

LIMIT = 10


def outer(arg):
    inner_var = 1

    def nested():
        pass
    return inner_var


class Box:
    size = 3

    def open(self):
        flag = True
        return flag
'''


def names_cmd(tmp_path, all_scopes=False):
    root = make_project(tmp_path, {"main.py": NAMES_SRC})
    args = ["names", root / "main.py"]
    if all_scopes:
        args.append("--all-scopes")
    args += ["--project", root]
    out = the_list(run_sith(args, tmp_path))
    for d in out:
        assert DEF_KEYS - {"docstring"} <= set(d.keys()), d
        assert d["is_definition"] is True
    return out


def test_names_module_level(tmp_path):
    out = names_cmd(tmp_path)
    assert [(d["name"], d["line"], d["column"]) for d in out] == [
        ("os", 1, 7),
        ("sp", 2, 24),
        ("LIMIT", 4, 0),
        ("outer", 7, 4),
        ("Box", 15, 6),
    ]
    by = {d["name"]: d for d in out}
    assert by["outer"]["type"] == "function"
    assert by["Box"]["type"] == "class"
    assert by["os"]["type"] == "module"
    assert by["LIMIT"]["module_path"] == "main.py"


def test_names_all_scopes(tmp_path):
    out = names_cmd(tmp_path, all_scopes=True)
    pos = [(d["name"], d["line"], d["column"]) for d in out]
    assert pos == sorted(pos, key=lambda t: (t[1], t[2]))
    got = set(pos)
    for item in [
        ("os", 1, 7),
        ("sp", 2, 24),
        ("LIMIT", 4, 0),
        ("outer", 7, 4),
        ("inner_var", 8, 4),
        ("nested", 10, 8),
        ("Box", 15, 6),
        ("size", 16, 4),
        ("open", 18, 8),
        ("flag", 19, 8),
    ]:
        assert item in got, (item, pos)


def test_names_empty_file(tmp_path):
    root = make_project(tmp_path, {"main.py": ""})
    out = the_list(run_sith(["names", root / "main.py", "--project", root], tmp_path))
    assert out == []
