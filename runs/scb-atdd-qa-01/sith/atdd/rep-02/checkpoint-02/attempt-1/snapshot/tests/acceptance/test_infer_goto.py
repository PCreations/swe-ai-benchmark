"""Acceptance tests for the `infer` and `goto` subcommands and the
inference-driven completion enhancements (checkpoint 2)."""

import json

import pytest

from conftest import run_sith

DEF_KEYS = {
    "name",
    "type",
    "full_name",
    "module_path",
    "line",
    "column",
    "description",
    "docstring",
}


def _locate(source, line, needle, occurrence=1):
    """Return the 0-based column of the `occurrence`-th `needle` on `line`."""
    text = source.split("\n")[line - 1]
    idx = -1
    for _ in range(occurrence):
        idx = text.index(needle, idx + 1)
    return idx


@pytest.fixture
def query(tmp_path):
    """Run `infer`/`goto` on main.py at (line, needle-or-col).

    `where` may be an int column, or a string to locate on that line (the
    cursor is placed on the first character of the needle).
    """

    def _query(cmd, source, line, where, filename="main.py", expect_ok=True):
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        col = where if isinstance(where, int) else _locate(source, line, where)
        res = run_sith([cmd, str(path), str(line), str(col)], tmp_path)
        if expect_ok:
            assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
            data = json.loads(res.stdout)
            assert list(data.keys()) == ["definitions"]
            for d in data["definitions"]:
                assert set(d.keys()) == DEF_KEYS, d
        return res

    return _query


def defs(res):
    return res.data["definitions"]


def _builtin(d, name):
    assert d["name"] == name
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0
    assert d["column"] == 0


CALC = (
    "class Calculator:\n"                      # 1
    '    """Adds numbers."""\n'                # 2
    "    def __init__(self):\n"                # 3
    "        self.total = 0\n"                 # 4
    "    def add(self, a, b):\n"               # 5
    '        """Return the sum."""\n'          # 6
    "        return a + b\n"                   # 7
    "\n"                                       # 8
)


# ---------------------------------------------------------------------------
# Output format / CLI
# ---------------------------------------------------------------------------

def test_output_is_compact_json(query):
    src = CALC + "c = Calculator()\nc\n"
    res = query("infer", src, 10, 0)
    assert res.stdout.endswith("\n")
    body = res.stdout[:-1]
    assert "\n" not in body
    assert body == json.dumps(json.loads(body), separators=(",", ":"), ensure_ascii=False)


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_not_on_a_name_exits_1(query, cmd):
    src = "x = 1\n\ny = x\n"
    res = query(cmd, src, 2, 0, expect_ok=False)
    assert res.returncode == 1
    res = query(cmd, src, 1, 2, expect_ok=False)  # on '='
    assert res.returncode == 1


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_unresolved_name_returns_empty(query, cmd):
    src = "x = 1\nundefined_thing\n"
    res = query(cmd, src, 2, 3)
    assert res.stdout == '{"definitions":[]}\n'


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_missing_file_exits_1(tmp_path, cmd):
    res = run_sith([cmd, str(tmp_path / "nope.py"), "1", "0"], tmp_path)
    assert res.returncode == 1


def test_complete_still_works(tmp_path):
    p = tmp_path / "main.py"
    p.write_text("alpha = 1\nalp", encoding="utf-8")
    res = run_sith(["complete", str(p), "2", "3"], tmp_path)
    assert res.returncode == 0
    assert "alpha" in res.names


# ---------------------------------------------------------------------------
# infer
# ---------------------------------------------------------------------------

def test_infer_class_instantiation(query):
    src = CALC + "c = Calculator()\nc\n"
    (d,) = defs(query("infer", src, 10, 0))
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 6
    assert d["description"] == "instance of Calculator"
    assert d["docstring"] == "Adds numbers."


def test_infer_class_name_itself(query):
    src = CALC + "Calculator\n"
    (d,) = defs(query("infer", src, 9, 2))
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "main.Calculator"
    assert d["line"] == 1
    assert d["column"] == 6
    assert d["description"] == "class Calculator"


def test_infer_int_literal(query):
    (d,) = defs(query("infer", "x = 1\nx\n", 2, 0))
    _builtin(d, "int")


def test_infer_str_literal(query):
    (d,) = defs(query("infer", "s = 'hello'\ns\n", 2, 0))
    _builtin(d, "str")


def test_infer_assignment_chain(query):
    src = CALC + "a = Calculator()\nb = a\nc = b\nc\n"
    (d,) = defs(query("infer", src, 12, 0))
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"


def test_infer_function_return_type(query):
    src = "def make():\n    return 'x'\n\nv = make()\nv\n"
    (d,) = defs(query("infer", src, 5, 0))
    _builtin(d, "str")


def test_infer_function_returning_instance(query):
    src = CALC + "def build():\n    return Calculator()\n\nv = build()\nv\n"
    (d,) = defs(query("infer", src, 13, 0))
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"
    assert d["line"] == 1


def test_infer_multiple_return_types(query):
    src = (
        "def pick(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'one'\n"
        "\n"
        "v = pick(True)\n"
        "v\n"
    )
    ds = defs(query("infer", src, 7, 0))
    assert sorted(d["full_name"] for d in ds) == ["builtins.int", "builtins.str"]
    for d in ds:
        assert d["type"] == "instance"
        assert d["module_path"] == ""


def test_infer_no_return_is_none(query):
    src = "def noop():\n    pass\n\nv = noop()\nv\n"
    (d,) = defs(query("infer", src, 5, 0))
    assert d["name"] in ("None", "NoneType")
    assert d["full_name"] == "builtins." + d["name"]
    assert d["type"] == "instance"
    assert d["module_path"] == ""
    assert (d["line"], d["column"]) == (0, 0)


def test_infer_bare_return_is_none(query):
    src = "def noop():\n    return\n\nv = noop()\nv\n"
    (d,) = defs(query("infer", src, 5, 0))
    assert d["name"] in ("None", "NoneType")
    assert d["full_name"] == "builtins." + d["name"]


def test_infer_function_name(query):
    src = 'def add(a, b):\n    """Sum two."""\n    return a + b\n\nadd\n'
    (d,) = defs(query("infer", src, 5, 1))
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.add"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 4
    assert d["description"] == "def add(a, b)"
    assert d["docstring"] == "Sum two."


def test_infer_method_via_attribute(query):
    src = CALC + "c = Calculator()\nc.add\n"
    (d,) = defs(query("infer", src, 10, "add"))
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.Calculator.add"
    assert d["line"] == 5
    assert d["column"] == 8
    assert d["docstring"] == "Return the sum."


def test_infer_instance_attribute_from_init(query):
    src = CALC + "c = Calculator()\nc.total\n"
    (d,) = defs(query("infer", src, 10, "total"))
    _builtin(d, "int")


def test_infer_method_call_result(query):
    src = (
        "class Box:\n"
        "    def label(self):\n"
        "        return 'box'\n"
        "\n"
        "r = Box().label()\n"
        "r\n"
    )
    (d,) = defs(query("infer", src, 6, 0))
    _builtin(d, "str")


def test_infer_conditional_assignment_union_sorted(query):
    src = (
        "class A:\n"
        "    pass\n"
        "class B:\n"
        "    pass\n"
        "import sys\n"
        "if sys.argv:\n"
        "    x = B()\n"
        "else:\n"
        "    x = A()\n"
        "x\n"
    )
    ds = defs(query("infer", src, 10, 0))
    assert [d["full_name"] for d in ds] == ["main.A", "main.B"]
    assert [d["line"] for d in ds] == [1, 3]
    assert all(d["type"] == "instance" for d in ds)


def test_infer_isinstance_narrowing(query):
    src = (
        "class A:\n"
        "    pass\n"
        "class B:\n"
        "    pass\n"
        "import sys\n"
        "if sys.argv:\n"
        "    x = A()\n"
        "else:\n"
        "    x = B()\n"
        "if isinstance(x, B):\n"
        "    x\n"
    )
    (d,) = defs(query("infer", src, 11, 4))
    assert d["full_name"] == "main.B"
    assert d["type"] == "instance"


def test_infer_isinstance_narrowing_of_param(query):
    src = (
        "class Dog:\n"
        "    def bark(self):\n"
        "        pass\n"
        "def handle(obj):\n"
        "    if isinstance(obj, Dog):\n"
        "        obj\n"
    )
    (d,) = defs(query("infer", src, 6, 8))
    assert d["full_name"] == "main.Dog"
    assert d["type"] == "instance"


def test_infer_imported_function_from_project_module(query, tmp_path):
    (tmp_path / "helper.py").write_text(
        "def helper_fn(x):\n    return x\n", encoding="utf-8"
    )
    src = "from helper import helper_fn\nhelper_fn\n"
    (d,) = defs(query("infer", src, 2, 0))
    assert d["name"] == "helper_fn"
    assert d["type"] == "function"
    assert d["full_name"] == "helper.helper_fn"
    assert d["module_path"] == "helper.py"
    assert d["line"] == 1
    assert d["column"] == 4


def test_infer_module(query):
    (d,) = defs(query("infer", "import os\nos\n", 2, 0))
    assert d["name"] == "os"
    assert d["type"] == "module"


# ---------------------------------------------------------------------------
# goto
# ---------------------------------------------------------------------------

def test_goto_variable_assignment(query):
    src = CALC + "c = Calculator()\nc\n"
    (d,) = defs(query("goto", src, 10, 0))
    assert d["name"] == "c"
    assert d["type"] == "statement"
    assert d["full_name"] == "main.c"
    assert d["module_path"] == "main.py"
    assert d["line"] == 9
    assert d["column"] == 0
    assert "Calculator()" in d["description"]


def test_goto_does_not_follow_assignment_chain(query):
    src = "a = 1\nb = a\nb\n"
    (d,) = defs(query("goto", src, 3, 0))
    assert d["name"] == "b"
    assert d["line"] == 2
    assert d["column"] == 0


def test_goto_class(query):
    src = CALC + "Calculator()\n"
    (d,) = defs(query("goto", src, 9, 3))
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "main.Calculator"
    assert d["line"] == 1
    assert d["column"] == 6
    assert d["description"] == "class Calculator"
    assert d["docstring"] == "Adds numbers."


def test_goto_function(query):
    src = "x = 0\n\ndef   compute(a, b=2):\n    return a\n\ncompute(1)\n"
    (d,) = defs(query("goto", src, 6, 2))
    assert d["name"] == "compute"
    assert d["type"] == "function"
    assert d["full_name"] == "main.compute"
    assert d["line"] == 3
    assert d["column"] == 6
    assert d["description"].startswith("def compute(")


def test_goto_method_via_attribute(query):
    src = CALC + "c = Calculator()\nc.add(1, 2)\n"
    (d,) = defs(query("goto", src, 10, "add"))
    assert d["name"] == "add"
    assert d["full_name"] == "main.Calculator.add"
    assert d["line"] == 5
    assert d["column"] == 8


def test_goto_param(query):
    src = "def f(alpha, beta):\n    return beta\n"
    (d,) = defs(query("goto", src, 2, "beta"))
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert d["line"] == 1
    assert d["column"] == 13


def test_goto_conditional_assignments_sorted(query):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    v = 1\n"
        "else:\n"
        "    v = 'a'\n"
        "v\n"
    )
    ds = defs(query("goto", src, 6, 0))
    assert [(d["line"], d["column"]) for d in ds] == [(3, 4), (5, 4)]
    assert all(d["name"] == "v" for d in ds)


def test_goto_import_binding(query, tmp_path):
    (tmp_path / "helper.py").write_text(
        "def helper_fn(x):\n    return x\n", encoding="utf-8"
    )
    src = "from helper import helper_fn\n\nhelper_fn(1)\n"
    (d,) = defs(query("goto", src, 3, 0))
    assert d["name"] == "helper_fn"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 19
    assert d["description"] == "from helper import helper_fn"


def test_goto_and_infer_differ_for_instance_variable(query):
    src = CALC + "c = Calculator()\nc\n"
    g = defs(query("goto", src, 10, 0))
    i = defs(query("infer", src, 10, 0))
    assert g[0]["line"] == 9 and g[0]["type"] == "statement"
    assert i[0]["line"] == 1 and i[0]["type"] == "instance"


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

DC_FORMS = [
    ("import dataclasses\n", "@dataclasses.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass"),
    ("from dataclasses import dataclass as dc\n", "@dc"),
    ("import dataclasses as dcs\n", "@dcs.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass(frozen=True)"),
]


def _dc_src(imp, deco):
    return (
        imp
        + deco + "\n"
        + "class Person:\n"
        + "    name: str\n"
        + "    age: int\n"
        + "    def greet(self):\n"
        + "        return self.name\n"
        + "\n"
        + "p = Person('a', 1)\n"
    )


@pytest.mark.parametrize("imp,deco", DC_FORMS)
def test_dataclass_field_completion(complete, imp, deco):
    src = _dc_src(imp, deco) + "p."
    res = complete(src)
    for n in ("name", "age", "greet"):
        assert n in res.names


@pytest.mark.parametrize("imp,deco", DC_FORMS)
def test_dataclass_field_infer(query, imp, deco):
    src = _dc_src(imp, deco) + "p.age\n"
    line = src.count("\n")
    (d,) = defs(query("infer", src, line, "age"))
    _builtin(d, "int")


# ---------------------------------------------------------------------------
# Completion enhancements
# ---------------------------------------------------------------------------

def test_complete_uses_inferred_function_return(complete):
    src = CALC + "def build():\n    return Calculator()\n\nv = build()\nv."
    res = complete(src)
    assert "add" in res.names
    assert "total" in res.names


def test_complete_union_includes_all_types(complete):
    src = (
        "class A:\n"
        "    def only_a(self):\n"
        "        pass\n"
        "class B:\n"
        "    def only_b(self):\n"
        "        pass\n"
        "import sys\n"
        "if sys.argv:\n"
        "    x = A()\n"
        "else:\n"
        "    x = B()\n"
        "x."
    )
    res = complete(src)
    assert "only_a" in res.names
    assert "only_b" in res.names


def test_complete_isinstance_narrowing(complete):
    src = (
        "class A:\n"
        "    def only_a(self):\n"
        "        pass\n"
        "class B:\n"
        "    def only_b(self):\n"
        "        pass\n"
        "import sys\n"
        "if sys.argv:\n"
        "    x = A()\n"
        "else:\n"
        "    x = B()\n"
        "if isinstance(x, B):\n"
        "    x."
    )
    res = complete(src)
    assert "only_b" in res.names
    assert "only_a" not in res.names


def test_complete_isinstance_narrowing_param(complete):
    src = (
        "class Dog:\n"
        "    def bark(self):\n"
        "        pass\n"
        "def handle(obj):\n"
        "    if isinstance(obj, Dog):\n"
        "        obj."
    )
    res = complete(src)
    assert "bark" in res.names


# ---------------------------------------------------------------------------
# Additional behaviour (implementation phase)
# ---------------------------------------------------------------------------

def test_infer_is_none_narrowing(query):
    src = (
        "import sys\n"
        "def maybe():\n"
        "    if sys.argv:\n"
        "        return None\n"
        "    return 3\n"
        "y = maybe()\n"
        "if y is None:\n"
        "    y\n"
        "if y is not None:\n"
        "    y\n"
    )
    (d,) = defs(query("infer", src, 8, 4))
    assert d["full_name"] in ("builtins.None", "builtins.NoneType")
    (d,) = defs(query("infer", src, 10, 4))
    _builtin(d, "int")


def test_infer_attribute_assigned_outside_init(query):
    src = (
        "class P:\n"
        "    def setup(self):\n"
        "        self.items = [1]\n"
        "p = P()\n"
        "p.items\n"
    )
    (d,) = defs(query("infer", src, 5, "items"))
    _builtin(d, "list")
    (g,) = defs(query("goto", src, 5, "items"))
    assert (g["line"], g["column"]) == (3, 13)


def test_goto_on_definition_name_returns_itself(query):
    src = "def foo():\n    pass\nx = 1\n"
    (d,) = defs(query("goto", src, 1, 4))
    assert (d["name"], d["line"], d["column"]) == ("foo", 1, 4)
    (d,) = defs(query("goto", src, 3, 0))
    assert (d["name"], d["line"], d["column"], d["type"]) == ("x", 3, 0, "statement")


def test_cursor_at_end_of_name(query):
    src = "value = 'a'\nvalue\n"
    (d,) = defs(query("infer", src, 2, 5))
    _builtin(d, "str")
