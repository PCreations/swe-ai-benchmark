"""Acceptance tests for `python sith.py infer|goto <file> <line> <col>` and
inference-driven completion enhancements."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
TIMEOUT = 50

FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
          "description", "docstring"}


def run(args, cwd):
    return subprocess.run(
        [sys.executable, SITH] + [str(a) for a in args],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(cwd),
    )


def write(directory, source, name="sample.py"):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def locate(source, line, token, occurrence=0, offset=0):
    """Column (0-based) of the `occurrence`-th `token` on 1-based `line`."""
    text = textwrap.dedent(source).split("\n")[line - 1]
    col = -1
    for _ in range(occurrence + 1):
        col = text.index(token, col + 1)
    return col + offset


def query(cmd, tmp_path, source, line, token, occurrence=0, offset=0,
          name="sample.py", extra=None):
    for fname, content in (extra or {}).items():
        write(tmp_path, content, fname)
    path = write(tmp_path, source, name)
    col = locate(source, line, token, occurrence, offset)
    proc = run([cmd, path, line, col], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert list(data.keys()) == ["definitions"]
    for d in data["definitions"]:
        assert set(d.keys()) == FIELDS
    return data["definitions"]


def infer(*a, **k):
    return query("infer", *a, **k)


def goto(*a, **k):
    return query("goto", *a, **k)


def complete(tmp_path, source, line=None, col=None, name="sample.py"):
    path = write(tmp_path, source, name)
    lines = textwrap.dedent(source).rstrip("\n").split("\n")
    if line is None:
        line, col = len(lines), len(lines[-1])
    proc = run(["complete", path, line, col], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    return {c["name"]: c for c in json.loads(proc.stdout)["completions"]}


def assert_builtin(d, name):
    assert d["name"] == name
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0
    assert d["column"] == 0


def builtin_names(defs):
    return sorted(d["full_name"] for d in defs)


CALC = """\
class Calculator:
    \"\"\"A simple calculator.\"\"\"

    def __init__(self):
        self.total = 0
        self.label = "calc"

    def add(self, a, b):
        \"\"\"Adds numbers.\"\"\"
        return a + b

    def get_label(self):
        return self.label
"""


# ---------------------------------------------------------------------------
# Output format
# ---------------------------------------------------------------------------


def test_infer_output_compact_single_line_json(tmp_path):
    src = "class Calculator:\n    pass\nc = Calculator()\nc\n"
    path = write(tmp_path, src)
    proc = run(["infer", path, 4, 0], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.endswith("\n") and out.count("\n") == 1
    data = json.loads(out)
    assert json.dumps(data, separators=(",", ":")) == out[:-1]


def test_goto_output_compact_single_line_json(tmp_path):
    src = "value = 1\nprint(value)\n"
    path = write(tmp_path, src)
    proc = run(["goto", path, 2, 6], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.endswith("\n") and out.count("\n") == 1
    data = json.loads(out)
    assert list(data.keys()) == ["definitions"]
    assert json.dumps(data, separators=(",", ":")) == out[:-1]


# ---------------------------------------------------------------------------
# Class / instance
# ---------------------------------------------------------------------------


def test_infer_instance_of_class(tmp_path):
    src = CALC + "c = Calculator()\nc\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "c")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "sample.Calculator"
    assert d["module_path"] == "sample.py"
    assert d["line"] == 1
    assert d["column"] == 6


def test_goto_class_name(tmp_path):
    src = "import os\n\n\nclass Bar:\n    pass\n\nb = Bar()\n"
    defs = goto(tmp_path, src, 7, "Bar")
    assert defs == [{
        "name": "Bar", "type": "class", "full_name": "sample.Bar",
        "module_path": "sample.py", "line": 4, "column": 6,
        "description": "class Bar", "docstring": "",
    }]


def test_infer_class_name_is_class(tmp_path):
    src = CALC + "Calculator\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "Calculator", offset=3)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "class"
    assert d["name"] == "Calculator"
    assert d["full_name"] == "sample.Calculator"
    assert (d["line"], d["column"]) == (1, 6)
    assert d["description"] == "class Calculator"
    assert "A simple calculator." in d["docstring"]


def test_goto_function_name(tmp_path):
    src = "x = 1\n\ndef compute(a, b=2):\n    \"\"\"Compute it.\"\"\"\n    return a\n\ncompute(1)\n"
    defs = goto(tmp_path, src, 7, "compute")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "compute"
    assert d["type"] == "function"
    assert d["full_name"] == "sample.compute"
    assert d["module_path"] == "sample.py"
    assert (d["line"], d["column"]) == (3, 4)
    assert d["description"] == "def compute(a, b=2)"
    assert "Compute it." in d["docstring"]


def test_infer_function_name_is_function(tmp_path):
    src = "def compute(a):\n    return a\n\ncompute\n"
    defs = infer(tmp_path, src, 4, "compute")
    assert len(defs) == 1
    assert defs[0]["type"] == "function"
    assert defs[0]["full_name"] == "sample.compute"
    assert (defs[0]["line"], defs[0]["column"]) == (1, 4)


def test_goto_method_attribute(tmp_path):
    src = CALC + "c = Calculator()\nc.add(1, 2)\n"
    n = src.count("\n")
    defs = goto(tmp_path, src, n, "add")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "sample.Calculator.add"
    assert (d["line"], d["column"]) == (8, 8)
    assert d["description"] == "def add(self, a, b)"
    assert "Adds numbers." in d["docstring"]


def test_goto_on_definition_itself(tmp_path):
    src = "def helper():\n    pass\n"
    defs = goto(tmp_path, src, 1, "helper", offset=2)
    assert len(defs) == 1
    assert (defs[0]["name"], defs[0]["line"], defs[0]["column"]) == ("helper", 1, 4)


def test_cursor_in_middle_of_name(tmp_path):
    src = "class Bar:\n    pass\n\nb = Bar()\n"
    defs = goto(tmp_path, src, 4, "Bar", offset=1)
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("Bar", 1, 6)]


# ---------------------------------------------------------------------------
# Assignments / goto statements / params
# ---------------------------------------------------------------------------


def test_goto_assignment_statement(tmp_path):
    src = "a = 1\nvalue = a + 1\nprint(value)\n"
    defs = goto(tmp_path, src, 3, "value")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "value"
    assert d["type"] == "statement"
    assert d["full_name"] == "sample.value"
    assert d["module_path"] == "sample.py"
    assert (d["line"], d["column"]) == (2, 0)


def test_goto_param(tmp_path):
    src = "def f(alpha, beta):\n    return beta\n"
    defs = goto(tmp_path, src, 2, "beta")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert (d["line"], d["column"]) == (1, 13)


def test_goto_does_not_follow_assignment_chain(tmp_path):
    src = "class K:\n    pass\n\nfirst = K()\nsecond = first\nsecond\n"
    defs = goto(tmp_path, src, 6, "second")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("second", 5, 0)]


def test_infer_literal_int(tmp_path):
    src = "x = 1\nx\n"
    defs = infer(tmp_path, src, 2, "x")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_literal_str_list_dict(tmp_path):
    src = "s = 'a'\nl = [1]\nd = {}\ns\nl\nd\n"
    assert_builtin(infer(tmp_path, src, 4, "s")[0], "str")
    assert_builtin(infer(tmp_path, src, 5, "l")[0], "list")
    assert_builtin(infer(tmp_path, src, 6, "d")[0], "dict")


def test_infer_follows_assignment_chain(tmp_path):
    src = CALC + "a = Calculator()\nb = a\nc = b\nc\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "c")
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [("Calculator", "instance", 1)]


def test_infer_conditional_assignment_union(tmp_path):
    src = "import sys\nif sys.argv:\n    x = 1\nelse:\n    x = 'a'\nx\n"
    defs = infer(tmp_path, src, 6, "x")
    assert builtin_names(defs) == ["builtins.int", "builtins.str"]


def test_goto_conditional_assignment_multiple_sorted(tmp_path):
    src = "import sys\nif sys.argv:\n    x = 1\nelse:\n    x = 'a'\nx\n"
    defs = goto(tmp_path, src, 6, "x")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("x", 3, 4), ("x", 5, 4)]


def test_infer_conditional_classes_sorted_by_line(tmp_path):
    src = ("import sys\nclass B:\n    pass\nclass A:\n    pass\n"
           "if sys.argv:\n    o = A()\nelse:\n    o = B()\no\n")
    defs = infer(tmp_path, src, 10, "o")
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [
        ("B", "instance", 2), ("A", "instance", 4)]


# ---------------------------------------------------------------------------
# Function return types
# ---------------------------------------------------------------------------


def test_infer_function_return_type(tmp_path):
    src = "def f():\n    return 1\n\nr = f()\nr\n"
    defs = infer(tmp_path, src, 5, "r")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_function_returning_instance(tmp_path):
    src = CALC + "def make():\n    return Calculator()\n\nm = make()\nm\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "m")
    assert [(d["name"], d["type"], d["full_name"]) for d in defs] == [
        ("Calculator", "instance", "sample.Calculator")]


def test_infer_multiple_return_paths(tmp_path):
    src = "def g(flag):\n    if flag:\n        return 1\n    return 'no'\n\nr = g(True)\nr\n"
    defs = infer(tmp_path, src, 7, "r")
    assert builtin_names(defs) == ["builtins.int", "builtins.str"]


def _assert_none(defs):
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert d["full_name"] in ("builtins.None", "builtins.NoneType")
    assert d["module_path"] == ""
    assert (d["line"], d["column"]) == (0, 0)


def test_infer_no_return_is_none(tmp_path):
    src = "def h():\n    x = 1\n\nr = h()\nr\n"
    _assert_none(infer(tmp_path, src, 5, "r"))


def test_infer_bare_return_is_none(tmp_path):
    src = "def h():\n    return\n\nr = h()\nr\n"
    _assert_none(infer(tmp_path, src, 5, "r"))


def test_infer_method_return_from_instance_state(tmp_path):
    src = CALC + "c = Calculator()\nlab = c.get_label()\nlab\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "lab")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


# ---------------------------------------------------------------------------
# Attribute access
# ---------------------------------------------------------------------------


def test_infer_instance_attribute(tmp_path):
    src = CALC + "c = Calculator()\nt = c.total\nt\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "t")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_cursor_on_attribute_name(tmp_path):
    src = CALC + "c = Calculator()\nc.label\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "label")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_attribute_holding_instance(tmp_path):
    src = ("class Engine:\n    pass\n\nclass Car:\n    def __init__(self):\n"
           "        self.engine = Engine()\n\ncar = Car()\ne = car.engine\ne\n")
    defs = infer(tmp_path, src, 10, "e")
    assert [(d["name"], d["type"], d["line"], d["column"]) for d in defs] == [
        ("Engine", "instance", 1, 6)]


# ---------------------------------------------------------------------------
# Imports / multi-file
# ---------------------------------------------------------------------------


HELPER = "class Thing:\n    \"\"\"A thing.\"\"\"\n\n\ndef helper_func(x):\n    return x\n"


def test_infer_imported_class_points_to_other_module(tmp_path):
    src = "from helper import Thing\nt = Thing()\nt\n"
    defs = infer(tmp_path, src, 3, "t", extra={"helper.py": HELPER})
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Thing"
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.Thing"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_imported_name_returns_import_binding(tmp_path):
    src = "import os\nfrom helper import helper_func\nhelper_func(1)\n"
    defs = goto(tmp_path, src, 3, "helper_func", extra={"helper.py": HELPER})
    assert len(defs) >= 1
    d = defs[0]
    assert d["module_path"] == "sample.py"
    assert d["line"] == 2
    assert d["name"] == "helper_func"


def test_infer_imported_function(tmp_path):
    src = "from helper import helper_func\nhelper_func\n"
    defs = infer(tmp_path, src, 2, "helper_func", extra={"helper.py": HELPER})
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "helper.helper_func"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (5, 4)
    assert d["description"] == "def helper_func(x)"


def test_module_path_relative_to_file_directory(tmp_path):
    sub = tmp_path / "pkgdir"
    sub.mkdir()
    src = "class Widget:\n    pass\n\nw = Widget()\nw\n"
    path = write(sub, src, "widgets.py")
    proc = run(["infer", path, 5, 0], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    defs = json.loads(proc.stdout)["definitions"]
    assert len(defs) == 1
    assert defs[0]["module_path"] == "widgets.py"
    assert defs[0]["full_name"] == "widgets.Widget"


# ---------------------------------------------------------------------------
# Unresolved / errors
# ---------------------------------------------------------------------------


def test_infer_unresolved_name_empty(tmp_path):
    assert infer(tmp_path, "x = 1\nundefined_thing_zz\n", 2, "undefined_thing_zz") == []


def test_goto_unresolved_name_empty(tmp_path):
    assert goto(tmp_path, "x = 1\nundefined_thing_zz\n", 2, "undefined_thing_zz") == []


def test_cursor_not_on_name_exits_1(tmp_path):
    path = write(tmp_path, "x = 1\n\ny = x\n")
    for cmd in ("infer", "goto"):
        # on blank line
        assert run([cmd, path, 2, 0], cwd=tmp_path).returncode == 1
        # on whitespace / operator
        assert run([cmd, path, 1, 2], cwd=tmp_path).returncode == 1


def test_cursor_on_keyword_exits_1(tmp_path):
    path = write(tmp_path, "def f():\n    return 1\n")
    for cmd in ("infer", "goto"):
        assert run([cmd, path, 2, 5], cwd=tmp_path).returncode == 1


def test_missing_file_exits_1(tmp_path):
    for cmd in ("infer", "goto"):
        proc = run([cmd, tmp_path / "nope.py", 1, 0], cwd=tmp_path)
        assert proc.returncode == 1


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


DC_BODY = """\
class Point:
    x: int
    label: str = "p"

    def norm(self):
        return 0

p = Point(1)
"""


def _dc_source(header, decorator):
    return header + decorator + "\n" + DC_BODY


def test_dataclass_completion_from_dataclass_import(tmp_path):
    src = _dc_source("from dataclasses import dataclass\n", "@dataclass") + "p.\n"
    comps = complete(tmp_path, src)
    assert {"x", "label", "norm"} <= set(comps)


def test_dataclass_completion_module_import(tmp_path):
    src = _dc_source("import dataclasses\n", "@dataclasses.dataclass") + "p.\n"
    comps = complete(tmp_path, src)
    assert {"x", "label"} <= set(comps)


def test_dataclass_completion_aliased_and_frozen(tmp_path):
    src = _dc_source("from dataclasses import dataclass as dc\n", "@dc(frozen=True)") + "p.\n"
    comps = complete(tmp_path, src)
    assert {"x", "label"} <= set(comps)


def test_dataclass_completion_aliased_module(tmp_path):
    src = _dc_source("import dataclasses as dcs\n", "@dcs.dataclass()") + "p.\n"
    comps = complete(tmp_path, src)
    assert {"x", "label"} <= set(comps)


def test_dataclass_field_inference(tmp_path):
    src = _dc_source("from dataclasses import dataclass\n", "@dataclass") + "v = p.x\nv\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "v")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_dataclass_field_inference_str(tmp_path):
    src = _dc_source("import dataclasses\n", "@dataclasses.dataclass(frozen=True)") + "p.label\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "label")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


# ---------------------------------------------------------------------------
# isinstance narrowing
# ---------------------------------------------------------------------------


NARROW = """\
import sys


class Cat:
    def meow(self):
        return 1


class Dog:
    def bark(self):
        return 2


if sys.argv:
    pet = Cat()
else:
    pet = Dog()

if isinstance(pet, Dog):
    pet
"""


def test_infer_union_without_narrowing(tmp_path):
    src = NARROW + "pet\n"
    n = src.count("\n")
    defs = infer(tmp_path, src, n, "pet")
    assert [(d["name"], d["type"]) for d in defs] == [("Cat", "instance"), ("Dog", "instance")]


def test_infer_isinstance_narrowing(tmp_path):
    defs = infer(tmp_path, NARROW, 20, "pet")
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [("Dog", "instance", 9)]


def test_complete_isinstance_narrowing(tmp_path):
    src = NARROW.replace("    pet\n", "    pet.\n")
    comps = complete(tmp_path, src, 20, 8)
    assert "bark" in comps
    assert "meow" not in comps


def test_complete_isinstance_narrowing_to_first_branch_type(tmp_path):
    src = NARROW.replace("isinstance(pet, Dog)", "isinstance(pet, Cat)").replace(
        "    pet\n", "    pet.\n")
    comps = complete(tmp_path, src, 20, 8)
    assert "meow" in comps
    assert "bark" not in comps


def test_infer_isinstance_narrowing_to_first_branch_type(tmp_path):
    src = NARROW.replace("isinstance(pet, Dog)", "isinstance(pet, Cat)")
    defs = infer(tmp_path, src, 20, "pet")
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [("Cat", "instance", 4)]


def test_infer_isinstance_narrowing_param(tmp_path):
    src = ("class A:\n    pass\n\ndef f(v):\n    if isinstance(v, A):\n        v\n")
    defs = infer(tmp_path, src, 6, "v")
    assert [(d["name"], d["type"], d["full_name"]) for d in defs] == [
        ("A", "instance", "sample.A")]


# ---------------------------------------------------------------------------
# Completion enhancements
# ---------------------------------------------------------------------------


def test_complete_attributes_of_inferred_instance(tmp_path):
    src = CALC + "x = Calculator()\nx.\n"
    comps = complete(tmp_path, src)
    assert {"add", "get_label", "total", "label"} <= set(comps)


def test_complete_attributes_through_function_return(tmp_path):
    src = CALC + "def make():\n    return Calculator()\n\ny = make()\ny.\n"
    comps = complete(tmp_path, src)
    assert {"add", "total"} <= set(comps)


def test_complete_union_includes_all_types(tmp_path):
    src = NARROW + "pet.\n"
    comps = complete(tmp_path, src)
    assert {"meow", "bark"} <= set(comps)
