import json
import shutil

from conftest import CURSOR, DATA, names, run_sith

C = CURSOR

FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
          "description", "docstring"}

CALC = (
    "class Calculator:\n"          # line 1
    "    def __init__(self):\n"     # line 2
    "        self.total = 0\n"      # line 3
    "    def add(self, a, b):\n"    # line 4
    "        return a + b\n"        # line 5
    "\n"                            # line 6
)


def full_names(defs):
    return [d["full_name"] for d in defs]


def is_none_type(d):
    return d["full_name"] in ("builtins.None", "builtins.NoneType")


def assert_builtin(d, name):
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0
    assert d["column"] == 0


def assert_calc_instance(d):
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "mod.Calculator"
    assert d["module_path"] == "mod.py"
    assert d["line"] == 1
    assert d["column"] == 6
    assert d["description"] == "instance of Calculator"


def sort_key(d):
    return (d["module_path"], d["line"], d["column"])


# ---------------------------------------------------------------- output format

def test_infer_output_compact_json(nav):
    proc = nav.raw("infer", "class Calculator:\n    pass\n\n" + C + "Calculator\n")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode("utf-8")
    assert out.endswith("\n") and not out.endswith("\n\n")
    data = json.loads(out)
    assert list(data.keys()) == ["definitions"]
    assert out == json.dumps(data, separators=(",", ":")) + "\n"


def test_goto_output_compact_json(nav):
    proc = nav.raw("goto", "value = 1\n" + C + "value\n")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode("utf-8")
    data = json.loads(out)
    assert list(data.keys()) == ["definitions"]
    assert out == json.dumps(data, separators=(",", ":")) + "\n"


def test_infer_class_name_full_object(nav):
    src = "import os\n\n\n\n\n\nclass Calculator:\n    pass\n\n" + C + "Calculator\n"
    defs = nav.infer(src, name="example.py")
    assert defs == [{
        "name": "Calculator", "type": "class", "full_name": "example.Calculator",
        "module_path": "example.py", "line": 7, "column": 0,
        "description": "class Calculator", "docstring": "",
    }]


def test_goto_class_name_full_object(nav):
    src = "class Calculator:\n    pass\n\nx = " + C + "Calculator\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert set(d.keys()) == FIELDS
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "mod.Calculator"
    assert d["module_path"] == "mod.py"
    assert (d["line"], d["column"]) == (1, 6)
    assert d["description"] == "class Calculator"
    assert d["docstring"] == ""


def test_cursor_in_middle_of_name(nav):
    src = "class Calculator:\n    pass\n\nCalcu" + C + "lator\n"
    defs = nav.infer(src)
    assert [d["full_name"] for d in defs] == ["mod.Calculator"]


# ---------------------------------------------------------------- errors / empty

def test_infer_not_on_name_blank_line(nav):
    proc = nav.raw("infer", "x = 1\n" + C + "\ny = 2\n")
    assert proc.returncode == 1


def test_goto_not_on_name_operator(nav):
    proc = nav.raw("goto", "x = 1\ny = x " + C + "+ 2\n")
    assert proc.returncode == 1


def test_infer_not_on_name_operator(nav):
    proc = nav.raw("infer", "x = 1\ny = x " + C + "+ 2\n")
    assert proc.returncode == 1


def test_infer_unresolved_name_empty(nav):
    proc = nav.raw("infer", "print(" + C + "undefined_thing_xyz)\n")
    assert proc.returncode == 0
    assert json.loads(proc.stdout.decode()) == {"definitions": []}


def test_goto_unresolved_name_empty(nav):
    proc = nav.raw("goto", "print(" + C + "undefined_thing_xyz)\n")
    assert proc.returncode == 0
    assert json.loads(proc.stdout.decode()) == {"definitions": []}


def test_infer_missing_file(tmp_path):
    proc = run_sith("infer", tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1


def test_goto_line_out_of_range(tmp_path):
    p = tmp_path / "mod.py"
    p.write_text("x = 1\n")
    assert run_sith("goto", p, 50, 0).returncode == 1


# ---------------------------------------------------------------- goto

def test_goto_assignment(nav):
    src = "\nvalue = 1\nprint(" + C + "value)\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "value"
    assert d["type"] == "statement"
    assert d["full_name"] == "mod.value"
    assert d["module_path"] == "mod.py"
    assert (d["line"], d["column"]) == (2, 0)


def test_goto_function_column_is_name(nav):
    src = "def my_func(a, b):\n    return a\n\n" + C + "my_func(1, 2)\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "mod.my_func"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def my_func(a, b)"


def test_goto_and_infer_bare_function_same(nav):
    src = "def my_func(a, b):\n    return a\n\n" + C + "my_func\n"
    assert nav.goto(src) == nav.infer(src)


def test_goto_parameter(nav):
    src = "def fn(alpha, beta):\n    return " + C + "beta\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert (d["line"], d["column"]) == (1, 14)


def test_goto_vs_infer_on_instance_variable(nav):
    src = CALC + "calc = Calculator()\nprint(" + C + "calc)\n"
    g = nav.goto(src)
    assert len(g) == 1
    assert g[0]["name"] == "calc"
    assert g[0]["type"] == "statement"
    assert (g[0]["line"], g[0]["column"]) == (7, 0)
    i = nav.infer(src)
    assert len(i) == 1
    assert_calc_instance(i[0])


def test_goto_conditional_assignments_multiple(nav):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    thing = 1\n"
        "else:\n"
        "    thing = 'a'\n"
        "print(" + C + "thing)\n"
    )
    defs = nav.goto(src)
    assert [(d["line"], d["column"]) for d in defs] == [(3, 4), (5, 4)]
    assert all(d["name"] == "thing" for d in defs)


def test_goto_import_binding(nav):
    src = "import os\n" + C + "os.getcwd()\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "os"
    assert d["type"] == "module"
    assert d["module_path"] == "mod.py"
    assert (d["line"], d["column"]) == (1, 7)
    assert d["description"] == "import os"


def test_goto_from_import_binding(nav):
    src = "from os.path import join\n" + C + "join('a', 'b')\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "join"
    assert d["module_path"] == "mod.py"
    assert (d["line"], d["column"]) == (1, 20)
    assert d["description"] == "from os.path import join"


def test_goto_method_attribute(nav):
    src = CALC + "c = Calculator()\nc." + C + "add(1, 2)\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "mod.Calculator.add"
    assert (d["line"], d["column"]) == (4, 8)


def test_goto_on_definition_name_itself(nav):
    src = "def " + C + "foo():\n    pass\n"
    defs = nav.goto(src)
    assert len(defs) == 1
    assert defs[0]["full_name"] == "mod.foo"
    assert (defs[0]["line"], defs[0]["column"]) == (1, 4)


# ---------------------------------------------------------------- infer: literals / builtins

def test_infer_int_literal_assignment(nav):
    defs = nav.infer("num = 42\nprint(" + C + "num)\n")
    assert len(defs) == 1
    assert defs[0]["name"] == "int"
    assert_builtin(defs[0], "int")


def test_infer_various_literals(nav):
    for literal, tname in (("'s'", "str"), ("[1]", "list"), ("{}", "dict"),
                           ("{1}", "set"), ("(1, 2)", "tuple"), ("1.5", "float"),
                           ("True", "bool")):
        defs = nav.infer("v = %s\nprint(%sv)\n" % (literal, C))
        assert len(defs) == 1, literal
        assert_builtin(defs[0], tname)


def test_infer_none(nav):
    defs = nav.infer("v = None\nprint(" + C + "v)\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert is_none_type(d)
    assert d["module_path"] == ""
    assert (d["line"], d["column"]) == (0, 0)


def test_infer_assignment_chain(nav):
    src = CALC + "a = Calculator()\nb = a\nc = b\nprint(" + C + "c)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_calc_instance(defs[0])


def test_infer_class_instantiation(nav):
    src = CALC + "x = " + C + "Calculator()\n"
    # the bare class name itself is a class
    defs = nav.infer(src)
    assert len(defs) == 1
    assert defs[0]["type"] == "class"
    assert defs[0]["full_name"] == "mod.Calculator"


# ---------------------------------------------------------------- infer: functions

def test_infer_function_return_instance(nav):
    src = CALC + "def make():\n    return Calculator()\n\nr = make()\nprint(" + C + "r)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_calc_instance(defs[0])


def test_infer_function_return_literal(nav):
    src = "def make():\n    return 'x'\n\nr = make()\nprint(" + C + "r)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_function_multiple_returns(nav):
    src = (
        "def pick(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'a'\n"
        "\n"
        "r = pick(True)\n"
        "print(" + C + "r)\n"
    )
    defs = nav.infer(src)
    assert sorted(full_names(defs)) == ["builtins.int", "builtins.str"]


def test_infer_multiple_returns_sorted(nav):
    src = CALC + (
        "def pick(flag):\n"
        "    if flag:\n"
        "        return Calculator()\n"
        "    return 1\n"
        "\n"
        "r = pick(True)\n"
        "print(" + C + "r)\n"
    )
    defs = nav.infer(src)
    assert full_names(defs) == ["builtins.int", "mod.Calculator"]
    assert defs == sorted(defs, key=sort_key)
    assert_calc_instance(defs[1])


def test_infer_function_no_return_is_none(nav):
    src = "def noop():\n    x = 1\n\nr = noop()\nprint(" + C + "r)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert is_none_type(defs[0])


def test_infer_function_bare_return_is_none(nav):
    src = "def noop():\n    return\n\nr = noop()\nprint(" + C + "r)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert is_none_type(defs[0])


def test_infer_function_name_and_docstring(nav):
    src = (
        "def add(a, b):\n"
        "    \"\"\"Add two numbers.\"\"\"\n"
        "    return a + b\n"
        "\n"
        + C + "add(1, 2)\n"
    )
    defs = nav.infer(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "mod.add"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def add(a, b)"
    assert d["docstring"] == "Add two numbers."


def test_infer_class_docstring(nav):
    src = "class Thing:\n    \"\"\"A thing.\"\"\"\n\n" + C + "Thing\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert defs[0]["docstring"] == "A thing."


def test_infer_conditional_assignment_union(nav):
    src = CALC + (
        "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = 'text'\n"
        "print(" + C + "v)\n"
    )
    defs = nav.infer(src)
    assert full_names(defs) == ["builtins.str", "mod.Calculator"]


# ---------------------------------------------------------------- infer: attributes

def test_infer_instance_attribute_from_init(nav):
    src = CALC + "c = Calculator()\nprint(c." + C + "total)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_method_attribute_full_name(nav):
    src = CALC + "c = Calculator()\nc." + C + "add\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "mod.Calculator.add"
    assert (d["line"], d["column"]) == (4, 8)


def test_infer_method_call_return(nav):
    src = (
        "class Factory:\n"
        "    def build(self):\n"
        "        return [1]\n"
        "\n"
        "f = Factory()\n"
        "res = f.build()\n"
        "print(" + C + "res)\n"
    )
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_builtin(defs[0], "list")


def test_infer_cross_module(nav, tmp_path):
    shutil.copy(DATA + "/helpers_mod.py", str(tmp_path / "helpers_mod.py"))
    src = "from helpers_mod import helper_func, HelperClass\nh = HelperClass()\n" + C + "helper_func()\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "helper_func"
    assert d["type"] == "function"
    assert d["full_name"] == "helpers_mod.helper_func"
    assert d["module_path"] == "helpers_mod.py"
    assert (d["line"], d["column"]) == (1, 4)


def test_infer_cross_module_instance(nav, tmp_path):
    shutil.copy(DATA + "/helpers_mod.py", str(tmp_path / "helpers_mod.py"))
    src = "from helpers_mod import HelperClass\nh = HelperClass()\nprint(" + C + "h)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert d["full_name"] == "helpers_mod.HelperClass"
    assert d["module_path"] == "helpers_mod.py"
    assert (d["line"], d["column"]) == (5, 6)


# ---------------------------------------------------------------- dataclasses

def _dc_source(header, deco):
    return header + (
        deco + "\n"
        "class Point:\n"
        "    x: int\n"
        "    label: str = 'p'\n"
        "\n"
        "p = Point(1)\n"
    )


def test_dataclass_field_inference(nav):
    src = _dc_source("from dataclasses import dataclass\n", "@dataclass") + "print(p." + C + "label)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_dataclass_field_inference_int(nav):
    src = _dc_source("import dataclasses\n", "@dataclasses.dataclass") + "print(p." + C + "x)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_dataclass_completion_import_forms(complete):
    variants = [
        ("import dataclasses\n", "@dataclasses.dataclass"),
        ("from dataclasses import dataclass\n", "@dataclass"),
        ("from dataclasses import dataclass\n", "@dataclass(frozen=True)"),
        ("from dataclasses import dataclass as dc\n", "@dc"),
        ("import dataclasses as dcs\n", "@dcs.dataclass()"),
    ]
    for header, deco in variants:
        got = names(complete(_dc_source(header, deco) + "p." + C))
        assert "x" in got, deco
        assert "label" in got, deco


def test_dataclass_frozen_inference(nav):
    src = _dc_source("from dataclasses import dataclass\n", "@dataclass(frozen=True)") + "print(p." + C + "x)\n"
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


# ---------------------------------------------------------------- narrowing

def test_isinstance_narrowing_infer(nav):
    src = CALC + (
        "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = 'text'\n"
        "if isinstance(v, Calculator):\n"
        "    print(" + C + "v)\n"
    )
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_calc_instance(defs[0])


def test_isinstance_narrowing_param(nav):
    src = CALC + (
        "def handle(obj):\n"
        "    if isinstance(obj, Calculator):\n"
        "        return " + C + "obj\n"
    )
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_calc_instance(defs[0])


def test_isinstance_narrowing_complete(complete):
    src = CALC + (
        "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = 'text'\n"
        "if isinstance(v, Calculator):\n"
        "    v." + C + "\n"
    )
    got = names(complete(src))
    assert "add" in got
    assert "total" in got
    assert "upper" not in got


def test_is_not_none_narrowing(nav):
    src = CALC + (
        "import sys\n"
        "v = None\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "if v is not None:\n"
        "    print(" + C + "v)\n"
    )
    defs = nav.infer(src)
    assert len(defs) == 1
    assert_calc_instance(defs[0])


# ---------------------------------------------------------------- completion enhancements

def test_complete_inferred_instance(complete):
    src = CALC + "x = Calculator()\nx." + C
    got = names(complete(src))
    assert "add" in got
    assert "total" in got


def test_complete_via_assignment_chain_and_return(complete):
    src = CALC + "def make():\n    return Calculator()\n\na = make()\nb = a\nb." + C
    got = names(complete(src))
    assert "add" in got
    assert "total" in got


def test_complete_union_includes_all_types(complete):
    src = CALC + (
        "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = 'text'\n"
        "v." + C
    )
    got = names(complete(src))
    assert "add" in got
    assert "upper" in got
