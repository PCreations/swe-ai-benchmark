import json

import pytest

from conftest import ok, run_sith


FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
          "description", "docstring"}


def _locate(source, line, needle, occurrence=0):
    """Column of the `occurrence`-th appearance of needle on 1-based line."""
    text = source.split("\n")[line - 1]
    idx = -1
    for _ in range(occurrence + 1):
        idx = text.index(needle, idx + 1)
    return idx


@pytest.fixture
def query(tmp_path):
    def _query(cmd, source, line, col, filename="mod.py"):
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        if isinstance(col, str):
            col = _locate(source, line, col)
        return run_sith(cmd, path, line, col, cwd=tmp_path)

    return _query


@pytest.fixture
def infer(query):
    def _infer(source, line, col, **kw):
        r = ok(query("infer", source, line, col, **kw))
        return r.data["definitions"]

    return _infer


@pytest.fixture
def goto(query):
    def _goto(source, line, col, **kw):
        r = ok(query("goto", source, line, col, **kw))
        return r.data["definitions"]

    return _goto


def _sort_key(d):
    return (d["module_path"], d["line"], d["column"])


def _check_shape(defs):
    for d in defs:
        assert set(d.keys()) == FIELDS
        assert d["type"] in {"module", "class", "function", "instance",
                             "statement", "param"}
        assert isinstance(d["line"], int) and isinstance(d["column"], int)
    assert defs == sorted(defs, key=_sort_key)


CALC = (
    "class Calculator:\n"                       # 1
    "    \"\"\"Adds numbers.\"\"\"\n"           # 2
    "    def __init__(self):\n"                 # 3
    "        self.total = 0\n"                  # 4
    "        self.label = 'calc'\n"             # 5
    "\n"                                        # 6
    "    def add(self, a, b):\n"                # 7
    "        \"\"\"Add two numbers.\"\"\"\n"    # 8
    "        return a + b\n"                    # 9
    "\n"                                        # 10
    "calc = Calculator()\n"                     # 11
)


# ---------------------------------------------------------------- output format

@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_output_is_compact_json_with_definitions(query, cmd):
    src = CALC + "calc\n"
    r = ok(query(cmd, src, 12, 0))
    assert r.stdout.endswith("\n")
    body = r.stdout[:-1]
    assert "\n" not in body
    data = json.loads(body)
    assert set(data.keys()) == {"definitions"}
    assert json.dumps(data, separators=(",", ":")) == body or \
        json.dumps(data, separators=(",", ":"), ensure_ascii=False) == body
    assert len(data["definitions"]) >= 1
    _check_shape(data["definitions"])


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_cursor_not_on_name_exits_1(query, cmd):
    src = "x = 1\n"
    r = query(cmd, src, 1, 2)  # on '='
    assert r.returncode == 1


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_cursor_on_blank_line_exits_1(query, cmd):
    src = "x = 1\n\ny = 2\n"
    r = query(cmd, src, 2, 0)
    assert r.returncode == 1


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_unresolved_name_returns_empty(query, cmd):
    src = "value = undefined_thing_xyz\n"
    r = ok(query(cmd, src, 1, "undefined_thing_xyz"))
    assert r.stdout == '{"definitions":[]}\n'


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_missing_file_exits_1(tmp_path, cmd):
    r = run_sith(cmd, tmp_path / "nope.py", 1, 0, cwd=tmp_path)
    assert r.returncode == 1


# ---------------------------------------------------------------- goto

def test_goto_class_usage(goto):
    src = CALC
    defs = goto(src, 11, "Calculator")
    assert defs == [{
        "name": "Calculator", "type": "class",
        "full_name": "mod.Calculator", "module_path": "mod.py",
        "line": 1, "column": 6, "description": "class Calculator",
        "docstring": "Adds numbers.",
    }]


def test_goto_cursor_in_middle_of_name(goto):
    src = CALC
    defs = goto(src, 11, _locate(src, 11, "Calculator") + 4)
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("Calculator", 1, 6)]


def test_goto_function_usage(goto):
    src = (
        "def helper(a, b=2):\n"
        "    \"\"\"Help.\"\"\"\n"
        "    return a\n"
        "\n"
        "helper(1)\n"
    )
    defs = goto(src, 5, 0)
    assert defs == [{
        "name": "helper", "type": "function",
        "full_name": "mod.helper", "module_path": "mod.py",
        "line": 1, "column": 4, "description": "def helper(a, b=2)",
        "docstring": "Help.",
    }]


def test_goto_variable_usage_points_at_assignment(goto):
    src = "x = 1\nprint(x)\n"
    defs = goto(src, 2, "x")
    assert len(defs) == 1
    d = defs[0]
    assert (d["name"], d["module_path"], d["line"], d["column"]) == ("x", "mod.py", 1, 0)
    assert d["full_name"] == "mod.x"


def test_goto_does_not_follow_assignment_chain(goto):
    src = "a = 1\nb = a\nprint(b)\n"
    defs = goto(src, 3, "b")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("b", 2, 0)]


def test_goto_conditional_assignments_returns_all_sorted(goto):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    val = 1\n"
        "else:\n"
        "    val = 'a'\n"
        "print(val)\n"
    )
    defs = goto(src, 6, "val")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [
        ("val", 3, 4), ("val", 5, 4)]


def test_goto_method_via_instance(goto):
    src = CALC + "calc.add(1, 2)\n"
    defs = goto(src, 12, "add")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "mod.Calculator.add"
    assert (d["module_path"], d["line"], d["column"]) == ("mod.py", 7, 8)
    assert d["description"] == "def add(self, a, b)"
    assert d["docstring"] == "Add two numbers."


def test_goto_on_definition_name_itself(goto):
    src = "def foo():\n    pass\n"
    defs = goto(src, 1, "foo")
    assert [(d["name"], d["type"], d["line"], d["column"]) for d in defs] == [
        ("foo", "function", 1, 4)]


def test_goto_param_usage(goto):
    src = "def f(alpha, beta):\n    return beta\n"
    defs = goto(src, 2, "beta")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert (d["module_path"], d["line"], d["column"]) == ("mod.py", 1, 13)


def test_goto_import_binding(tmp_path, goto):
    (tmp_path / "helper.py").write_text(
        "def thing():\n    return 1\n", encoding="utf-8")
    src = "from helper import thing\nthing()\n"
    defs = goto(src, 2, 0)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "thing"
    assert d["module_path"] == "mod.py"
    assert d["line"] == 1


# ---------------------------------------------------------------- infer: literals

@pytest.mark.parametrize("literal,builtin", [
    ("1", "int"), ("'s'", "str"), ("1.5", "float"), ("[1]", "list"),
    ("{'a': 1}", "dict"), ("True", "bool"),
])
def test_infer_literal_assignment(infer, literal, builtin):
    src = "v = %s\nv\n" % literal
    defs = infer(src, 2, 0)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == builtin
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + builtin
    assert d["module_path"] == ""
    assert d["line"] == 0 and d["column"] == 0


def test_infer_none_is_builtin(infer):
    defs = infer("v = None\nv\n", 2, 0)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert d["full_name"].startswith("builtins.")
    assert d["module_path"] == "" and d["line"] == 0 and d["column"] == 0


# ---------------------------------------------------------------- infer: assignments

def test_infer_follows_assignment_chain(infer):
    src = "a = 'x'\nb = a\nc = b\nc\n"
    defs = infer(src, 4, 0)
    assert [(d["full_name"], d["type"]) for d in defs] == [("builtins.str", "instance")]


def test_infer_class_instantiation(infer):
    src = CALC + "calc\n"
    defs = infer(src, 12, 0)
    assert defs == [{
        "name": "Calculator", "type": "instance",
        "full_name": "mod.Calculator", "module_path": "mod.py",
        "line": 1, "column": 6, "description": "instance of Calculator",
        "docstring": "Adds numbers.",
    }]


def test_infer_class_name_itself_is_class(infer):
    src = CALC + "Calculator\n"
    defs = infer(src, 12, 0)
    assert len(defs) == 1
    d = defs[0]
    assert (d["name"], d["type"], d["full_name"], d["line"], d["column"]) == (
        "Calculator", "class", "mod.Calculator", 1, 6)
    assert d["description"] == "class Calculator"


def test_infer_bare_function_name(infer):
    src = "def foo(x):\n    return x\n\nfoo\n"
    defs = infer(src, 4, 0)
    assert len(defs) == 1
    d = defs[0]
    assert (d["name"], d["type"], d["full_name"], d["module_path"], d["line"], d["column"]) == (
        "foo", "function", "mod.foo", "mod.py", 1, 4)
    assert d["description"] == "def foo(x)"


def test_infer_conditional_assignment_returns_all(infer):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    val = 1\n"
        "else:\n"
        "    val = 'a'\n"
        "val\n"
    )
    defs = infer(src, 6, 0)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


# ---------------------------------------------------------------- infer: returns

def test_infer_function_return_type(infer):
    src = "def make():\n    return 42\n\nr = make()\nr\n"
    defs = infer(src, 5, 0)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_function_returning_instance(infer):
    src = CALC + "def build():\n    return Calculator()\n\nobj = build()\nobj\n"
    defs = infer(src, 16, 0)
    assert len(defs) == 1
    d = defs[0]
    assert (d["name"], d["type"], d["full_name"], d["line"], d["column"]) == (
        "Calculator", "instance", "mod.Calculator", 1, 6)
    assert d["description"] == "instance of Calculator"


def test_infer_multiple_return_paths(infer):
    src = (
        "def pick(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'one'\n"
        "\n"
        "res = pick(True)\n"
        "res\n"
    )
    defs = infer(src, 7, 0)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]
    _check_shape(defs)


@pytest.mark.parametrize("body", ["    pass\n", "    x = 1\n    return\n"])
def test_infer_no_return_is_none(infer, body):
    src = "def nothing():\n" + body + "\nres = nothing()\nres\n"
    last = src.count("\n")
    defs = infer(src, last, 0)
    assert len(defs) == 1
    d = defs[0]
    assert d["full_name"] in ("builtins.None", "builtins.NoneType")
    assert d["type"] == "instance"
    assert d["module_path"] == ""


def test_infer_return_of_param_through_call(infer):
    src = "def ident(v):\n    return v\n\nz = ident('s')\nz\n"
    defs = infer(src, 5, 0)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


# ---------------------------------------------------------------- infer: attributes

def test_infer_instance_attribute(infer):
    src = CALC + "calc.total\n"
    defs = infer(src, 12, "total")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_instance_attribute_str(infer):
    src = CALC + "calc.label\n"
    defs = infer(src, 12, "label")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_infer_method_call_result(infer):
    src = (
        "class Box:\n"
        "    def get(self):\n"
        "        return 'v'\n"
        "\n"
        "b = Box()\n"
        "out = b.get()\n"
        "out\n"
    )
    defs = infer(src, 7, 0)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_infer_method_full_name_nested(infer):
    src = CALC + "calc.add\n"
    defs = infer(src, 12, "add")
    assert len(defs) == 1
    d = defs[0]
    assert d["full_name"] == "mod.Calculator.add"
    assert d["type"] == "function"
    assert (d["line"], d["column"]) == (7, 8)


# ---------------------------------------------------------------- cross-module

def test_infer_imported_function_module_path(tmp_path, infer):
    (tmp_path / "helper.py").write_text(
        "class Thing:\n    pass\n\ndef make():\n    return Thing()\n",
        encoding="utf-8")
    src = "from helper import make\nt = make()\nt\n"
    defs = infer(src, 3, 0)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Thing"
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.Thing"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_infer_imported_module(infer, tmp_path):
    (tmp_path / "helper.py").write_text("X = 1\n", encoding="utf-8")
    src = "import helper\nhelper\n"
    defs = infer(src, 2, 0)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "module"
    assert d["name"] == "helper"
    assert d["module_path"] == "helper.py"


# ---------------------------------------------------------------- dataclasses

DC_FORMS = [
    ("import dataclasses\n", "@dataclasses.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass"),
    ("from dataclasses import dataclass as dc\n", "@dc"),
    ("import dataclasses as dcs\n", "@dcs.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass(frozen=True)"),
]


def _dc_source(imp, deco, tail):
    return (
        imp
        + deco + "\n"
        + "class Point:\n"
        + "    xpos: int\n"
        + "    name: str = 'p'\n"
        + "\n"
        + "pt = Point(1)\n"
        + tail
    )


@pytest.mark.parametrize("imp,deco", DC_FORMS)
def test_dataclass_field_completion(complete, imp, deco):
    src = _dc_source(imp, deco, "pt.")
    r = ok(complete(src, src.count("\n") + 1))
    assert "xpos" in r.names
    assert "name" in r.names


@pytest.mark.parametrize("imp,deco", DC_FORMS)
def test_dataclass_field_inference(infer, imp, deco):
    src = _dc_source(imp, deco, "pt.xpos\n")
    line = src.count("\n")
    defs = infer(src, line, "xpos")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


# ---------------------------------------------------------------- narrowing

NARROW = (
    "class Alpha:\n"
    "    def alpha_m(self):\n"
    "        pass\n"
    "\n"
    "class Beta:\n"
    "    def beta_m(self):\n"
    "        pass\n"
    "\n"
    "import sys\n"
    "item = Alpha() if sys.argv else Beta()\n"
)


def test_infer_union_without_narrowing(infer):
    src = NARROW + "item\n"
    defs = infer(src, 11, 0)
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [
        ("Alpha", "instance", 1), ("Beta", "instance", 5)]


def test_isinstance_narrowing_infer(infer):
    src = NARROW + "if isinstance(item, Beta):\n    item\n"
    defs = infer(src, 12, "item")
    assert [(d["name"], d["type"], d["full_name"]) for d in defs] == [
        ("Beta", "instance", "mod.Beta")]


def test_isinstance_narrowing_complete(complete):
    src = NARROW + "if isinstance(item, Beta):\n    item."
    r = ok(complete(src, 12))
    assert "beta_m" in r.names
    assert "alpha_m" not in r.names


def test_isinstance_narrowing_param(infer):
    src = (
        "class Dog:\n"
        "    pass\n"
        "\n"
        "def f(pet):\n"
        "    if isinstance(pet, Dog):\n"
        "        return pet\n"
    )
    defs = infer(src, 6, "pet")
    assert [(d["name"], d["type"], d["full_name"]) for d in defs] == [
        ("Dog", "instance", "mod.Dog")]


# ---------------------------------------------------------------- completion

def test_completion_uses_inferred_instance_type(complete):
    src = CALC + "calc.a"
    r = ok(complete(src, 12))
    assert "add" in r.names
    assert r.get("add")["type"] == "function"


def test_completion_on_function_return_value(complete):
    src = CALC + "def build():\n    return Calculator()\n\nobj = build()\nobj."
    r = ok(complete(src, 16))
    for n in ("add", "total", "label"):
        assert n in r.names, n


def test_completion_union_includes_all_types(complete):
    src = NARROW + "item."
    r = ok(complete(src, 11))
    assert "alpha_m" in r.names
    assert "beta_m" in r.names


def test_completion_through_assignment_chain(complete):
    src = CALC + "other = calc\nother.tot"
    r = ok(complete(src, 13))
    assert r.get("total")["complete"] == "al"
