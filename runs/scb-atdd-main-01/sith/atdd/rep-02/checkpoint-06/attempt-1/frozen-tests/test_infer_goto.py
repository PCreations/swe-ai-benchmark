import json

import pytest

from conftest import run_sith

KEYS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}
NONE_NAMES = {"None", "NoneType"}


def write(tmp_path, source, name="main.py", extra=None):
    for fname, content in (extra or {}).items():
        p = tmp_path / fname
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def locate(source, needle, occurrence=1, offset=0):
    """Return 1-based line and 0-based col of the n-th occurrence of needle."""
    idx = -1
    for _ in range(occurrence):
        idx = source.index(needle, idx + 1)
    idx += offset
    line = source.count("\n", 0, idx) + 1
    col = idx - (source.rfind("\n", 0, idx) + 1)
    return line, col


def run_cmd(cmd, tmp_path, source, needle, occurrence=1, offset=0, extra=None, name="main.py"):
    path = write(tmp_path, source, name=name, extra=extra)
    line, col = locate(source, needle, occurrence, offset)
    return run_sith([cmd, path, line, col], tmp_path)


def defs_of(res):
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert list(data.keys()) == ["definitions"]
    for d in data["definitions"]:
        assert set(d.keys()) == KEYS, d
    return data["definitions"]


def infer(tmp_path, source, needle, occurrence=1, offset=0, **kw):
    return defs_of(run_cmd("infer", tmp_path, source, needle, occurrence, offset, **kw))


def goto(tmp_path, source, needle, occurrence=1, offset=0, **kw):
    return defs_of(run_cmd("goto", tmp_path, source, needle, occurrence, offset, **kw))


def single(defs):
    assert len(defs) == 1, defs
    return defs[0]


def assert_builtin(d, name):
    assert d["name"] == name
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0
    assert d["column"] == 0


def assert_none(d):
    assert d["name"] in NONE_NAMES, d
    assert_builtin(d, d["name"])


def complete_names(tmp_path, source, extra=None):
    path = write(tmp_path, source, extra=extra)
    lines = source.split("\n")
    res = run_sith(["complete", path, len(lines), len(lines[-1])], tmp_path)
    assert res.returncode == 0, res.stderr
    return [c["name"] for c in json.loads(res.stdout)["completions"]]


CALC_SRC = '''\
import os


def helper(a, b=2):
    """Add things."""
    return a + b


class Calculator:
    def __init__(self):
        self.total = 0

    def add(self, n):
        return n


calc = Calculator()
calc
'''


# ---------------------------------------------------------------- output format


def test_output_is_compact_json(tmp_path):
    res = run_cmd("infer", tmp_path, CALC_SRC, "calc\n")
    assert res.returncode == 0, res.stderr
    assert res.stdout.endswith("\n")
    assert res.stdout.count("\n") == 1
    obj = json.loads(res.stdout)
    assert res.stdout == json.dumps(obj, separators=(",", ":")) + "\n"


def test_goto_output_is_compact_json(tmp_path):
    res = run_cmd("goto", tmp_path, CALC_SRC, "calc\n")
    assert res.returncode == 0, res.stderr
    obj = json.loads(res.stdout)
    assert res.stdout == json.dumps(obj, separators=(",", ":")) + "\n"
    assert list(obj.keys()) == ["definitions"]


# ---------------------------------------------------------------- infer: classes/instances


def test_infer_instance_of_class(tmp_path):
    d = single(infer(tmp_path, CALC_SRC, "calc\n"))
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"
    assert d["module_path"] == "main.py"
    assert d["line"] == 9
    assert d["column"] == 6
    assert d["description"] == "instance of Calculator"


def test_infer_class_name_itself(tmp_path):
    d = single(infer(tmp_path, CALC_SRC, "Calculator()"))
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "main.Calculator"
    assert d["line"] == 9
    assert d["column"] == 6
    assert d["description"] == "class Calculator"
    assert d["docstring"] == ""


def test_infer_cursor_in_middle_of_name(tmp_path):
    d = single(infer(tmp_path, CALC_SRC, "calc\n", offset=2))
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"


def test_infer_function_name(tmp_path):
    src = CALC_SRC + "helper\n"
    d = single(infer(tmp_path, src, "helper\n"))
    assert d["name"] == "helper"
    assert d["type"] == "function"
    assert d["full_name"] == "main.helper"
    assert d["module_path"] == "main.py"
    assert d["line"] == 4
    assert d["column"] == 4
    assert d["description"] == "def helper(a, b=2)"
    assert "Add things." in d["docstring"]


# ---------------------------------------------------------------- infer: literals and assignments


@pytest.mark.parametrize(
    "literal,typename",
    [("1", "int"), ("'s'", "str"), ("1.5", "float"), ("[1]", "list"), ("{'a': 1}", "dict"),
     ("(1, 2)", "tuple"), ("{1}", "set"), ("True", "bool")],
)
def test_infer_literal_assignment(tmp_path, literal, typename):
    src = "value = %s\nvalue\n" % literal
    d = single(infer(tmp_path, src, "value\n"))
    assert_builtin(d, typename)


def test_infer_none_literal(tmp_path):
    src = "value = None\nvalue\n"
    assert_none(single(infer(tmp_path, src, "value\n")))


def test_infer_follows_assignment_chain(tmp_path):
    src = "a = 'x'\nb = a\nc = b\nc\n"
    assert_builtin(single(infer(tmp_path, src, "c\n")), "str")


def test_infer_chain_to_instance(tmp_path):
    src = CALC_SRC + "other = calc\nother\n"
    d = single(infer(tmp_path, src, "other\n"))
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"


def test_infer_conditional_assignment_returns_all(tmp_path):
    src = "import sys\nif sys.argv:\n    v = 1\nelse:\n    v = 'a'\nv\n"
    defs = infer(tmp_path, src, "v\n")
    assert sorted(d["name"] for d in defs) == ["int", "str"]
    for d in defs:
        assert_builtin(d, d["name"])


def test_infer_unresolved_name_is_empty(tmp_path):
    src = "print(undefined_thing_xyz)\n"
    assert infer(tmp_path, src, "undefined_thing_xyz") == []


# ---------------------------------------------------------------- infer: function return types


def test_infer_function_return_type(tmp_path):
    src = "def make():\n    return 'hi'\nresult = make()\nresult\n"
    assert_builtin(single(infer(tmp_path, src, "result\n")), "str")


def test_infer_function_returning_instance(tmp_path):
    src = CALC_SRC + "def build():\n    return Calculator()\nbuilt = build()\nbuilt\n"
    d = single(infer(tmp_path, src, "built\n"))
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["line"] == 9


def test_infer_multiple_return_types(tmp_path):
    src = (
        "def pick(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'one'\n"
        "res = pick(True)\n"
        "res\n"
    )
    defs = infer(tmp_path, src, "res\n")
    assert sorted(d["name"] for d in defs) == ["int", "str"]


def test_infer_no_return_is_none(tmp_path):
    src = "def nothing():\n    x = 1\nres = nothing()\nres\n"
    assert_none(single(infer(tmp_path, src, "res\n")))


def test_infer_bare_return_is_none(tmp_path):
    src = "def nothing():\n    return\nres = nothing()\nres\n"
    assert_none(single(infer(tmp_path, src, "res\n")))


def test_infer_method_return_type(tmp_path):
    src = (
        "class Box:\n"
        "    def label(self):\n"
        "        return 'box'\n"
        "b = Box()\n"
        "lab = b.label()\n"
        "lab\n"
    )
    assert_builtin(single(infer(tmp_path, src, "lab\n")), "str")


# ---------------------------------------------------------------- infer: attributes


def test_infer_instance_attribute(tmp_path):
    src = CALC_SRC + "calc.total\n"
    assert_builtin(single(infer(tmp_path, src, "total\n")), "int")


def test_infer_instance_attribute_via_assignment(tmp_path):
    src = (
        "class Holder:\n"
        "    def __init__(self):\n"
        "        self.name = 'n'\n"
        "h = Holder()\n"
        "got = h.name\n"
        "got\n"
    )
    assert_builtin(single(infer(tmp_path, src, "got\n")), "str")


def test_infer_method_attribute_is_function(tmp_path):
    src = CALC_SRC + "calc.add\n"
    d = single(infer(tmp_path, src, "add\n"))
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.Calculator.add"
    assert d["line"] == 13
    assert d["column"] == 8
    assert d["description"] == "def add(self, n)"


# ---------------------------------------------------------------- infer: dataclasses


DC_BODY = (
    "class Point:\n"
    "    x: int\n"
    "    label: str = 'p'\n"
    "    def norm(self):\n"
    "        return 1\n"
)


@pytest.mark.parametrize(
    "header",
    [
        "import dataclasses\n@dataclasses.dataclass\n",
        "from dataclasses import dataclass\n@dataclass\n",
        "from dataclasses import dataclass\n@dataclass(frozen=True)\n",
        "from dataclasses import dataclass as dc\n@dc\n",
        "import dataclasses as dcs\n@dcs.dataclass()\n",
    ],
)
def test_dataclass_field_completion(tmp_path, header):
    src = header + DC_BODY + "pt = Point(1)\npt."
    names = complete_names(tmp_path, src)
    assert "x" in names
    assert "label" in names
    assert "norm" in names


def test_dataclass_field_inference(tmp_path):
    src = "from dataclasses import dataclass\n@dataclass\n" + DC_BODY + "pt = Point(1)\npt.x\npt.label\n"
    assert_builtin(single(infer(tmp_path, src, "x\n")), "int")
    assert_builtin(single(infer(tmp_path, src, "label\n")), "str")


def test_dataclass_instance_inference(tmp_path):
    src = "import dataclasses\n@dataclasses.dataclass(frozen=True)\n" + DC_BODY + "pt = Point(1)\npt\n"
    d = single(infer(tmp_path, src, "pt\n"))
    assert d["name"] == "Point"
    assert d["type"] == "instance"
    assert d["line"] == 3
    assert d["column"] == 6


# ---------------------------------------------------------------- narrowing


NARROW_SRC = (
    "class Alpha:\n"
    "    def alpha_method(self):\n"
    "        pass\n"
    "class Beta:\n"
    "    def beta_method(self):\n"
    "        pass\n"
    "def use(thing):\n"
    "    if isinstance(thing, Alpha):\n"
    "        thing\n"
)


def test_isinstance_narrowing_infer(tmp_path):
    d = single(infer(tmp_path, NARROW_SRC, "thing\n"))
    assert d["name"] == "Alpha"
    assert d["type"] == "instance"
    assert d["line"] == 1
    assert d["column"] == 6


def test_isinstance_narrowing_union(tmp_path):
    src = (
        "import sys\n"
        "class Alpha:\n"
        "    pass\n"
        "class Beta:\n"
        "    pass\n"
        "if sys.argv:\n"
        "    v = Alpha()\n"
        "else:\n"
        "    v = Beta()\n"
        "if isinstance(v, Beta):\n"
        "    v\n"
    )
    d = single(infer(tmp_path, src, "v\n"))
    assert d["name"] == "Beta"
    assert d["type"] == "instance"


def test_isinstance_narrowing_complete(tmp_path):
    src = NARROW_SRC + "        thing."
    names = complete_names(tmp_path, src)
    assert "alpha_method" in names
    assert "beta_method" not in names


# ---------------------------------------------------------------- completion via inference


def test_completion_uses_function_return_type(tmp_path):
    src = CALC_SRC + "def build():\n    return Calculator()\nmade = build()\nmade."
    names = complete_names(tmp_path, src)
    assert "add" in names
    assert "total" in names


def test_completion_union_includes_all_types(tmp_path):
    src = (
        "import sys\n"
        "class Alpha:\n"
        "    def alpha_method(self):\n"
        "        pass\n"
        "class Beta:\n"
        "    def beta_method(self):\n"
        "        pass\n"
        "if sys.argv:\n"
        "    v = Alpha()\n"
        "else:\n"
        "    v = Beta()\n"
        "v."
    )
    names = complete_names(tmp_path, src)
    assert "alpha_method" in names
    assert "beta_method" in names


def test_completion_instance_attribute_type(tmp_path):
    src = (
        "class Holder:\n"
        "    def __init__(self):\n"
        "        self.name = 'n'\n"
        "h = Holder()\n"
        "h.name.up"
    )
    assert "upper" in complete_names(tmp_path, src)


# ---------------------------------------------------------------- goto


def test_goto_assignment(tmp_path):
    src = "first = 1\nsecond = first\n"
    d = single(goto(tmp_path, src, "first\n"))
    assert d["name"] == "first"
    assert d["line"] == 1
    assert d["column"] == 0
    assert d["module_path"] == "main.py"
    assert d["full_name"] == "main.first"
    assert d["type"] == "statement"


def test_goto_function(tmp_path):
    src = CALC_SRC + "helper(1)\n"
    d = single(goto(tmp_path, src, "helper(1)"))
    assert d["name"] == "helper"
    assert d["type"] == "function"
    assert d["line"] == 4
    assert d["column"] == 4
    assert d["full_name"] == "main.helper"
    assert d["description"] == "def helper(a, b=2)"
    assert "Add things." in d["docstring"]


def test_goto_class(tmp_path):
    d = single(goto(tmp_path, CALC_SRC, "Calculator()"))
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["line"] == 9
    assert d["column"] == 6
    assert d["full_name"] == "main.Calculator"
    assert d["description"] == "class Calculator"


def test_goto_variable_bound_to_instance_points_at_assignment(tmp_path):
    d = single(goto(tmp_path, CALC_SRC, "calc\n"))
    assert d["name"] == "calc"
    assert d["line"] == 17
    assert d["column"] == 0
    assert d["full_name"] == "main.calc"


def test_goto_method(tmp_path):
    src = CALC_SRC + "calc.add(1)\n"
    d = single(goto(tmp_path, src, "add(1)"))
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.Calculator.add"
    assert d["line"] == 13
    assert d["column"] == 8


def test_goto_param(tmp_path):
    src = "def func(alpha, beta):\n    return beta\n"
    d = single(goto(tmp_path, src, "beta\n"))
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert d["line"] == 1
    assert d["column"] == 16


def test_goto_conditional_assignments_sorted(tmp_path):
    src = "import sys\nif sys.argv:\n    v = 1\nelse:\n    v = 'a'\nv\n"
    defs = goto(tmp_path, src, "v\n")
    assert [(d["line"], d["column"]) for d in defs] == [(3, 4), (5, 4)]
    assert all(d["name"] == "v" for d in defs)


def test_goto_unresolved_is_empty(tmp_path):
    assert goto(tmp_path, "print(missing_name_qq)\n", "missing_name_qq") == []


def test_goto_import_binding(tmp_path):
    src = "import json\njson.dumps\n"
    d = single(goto(tmp_path, src, "json.dumps"))
    assert d["name"] == "json"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 7
    assert d["type"] == "module"


def test_goto_from_import_binding_and_infer_follows(tmp_path):
    helpers = "X = 1\n\n\ndef helper_func():\n    '''Helps.'''\n    return 1\n"
    src = "from helpers import helper_func\nhelper_func()\n"
    extra = {"helpers.py": helpers}
    g = single(goto(tmp_path, src, "helper_func()", extra=extra))
    assert g["name"] == "helper_func"
    assert g["module_path"] == "main.py"
    assert g["line"] == 1
    assert g["column"] == 20

    i = single(infer(tmp_path, src, "helper_func()", extra=extra))
    assert i["name"] == "helper_func"
    assert i["type"] == "function"
    assert i["module_path"] == "helpers.py"
    assert i["full_name"] == "helpers.helper_func"
    assert i["line"] == 4
    assert i["column"] == 4
    assert i["description"] == "def helper_func()"
    assert "Helps." in i["docstring"]


def test_infer_instance_from_other_module(tmp_path):
    helpers = "class Remote:\n    pass\n"
    src = "from helpers import Remote\nr = Remote()\nr\n"
    d = single(infer(tmp_path, src, "r\n", extra={"helpers.py": helpers}))
    assert d["name"] == "Remote"
    assert d["type"] == "instance"
    assert d["module_path"] == "helpers.py"
    assert d["full_name"] == "helpers.Remote"
    assert d["line"] == 1
    assert d["column"] == 6


def test_module_path_relative_to_file_directory(tmp_path):
    src = "class Thing:\n    pass\nt = Thing()\nt\n"
    path = write(tmp_path, src, name="sub/inner.py")
    res = run_sith(["infer", path, 4, 0], tmp_path)
    d = single(defs_of(res))
    assert d["module_path"] == "inner.py"
    assert d["full_name"] == "inner.Thing"


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_cursor_not_on_name_exits_1(tmp_path, cmd):
    src = "value = 1\n"
    res = run_cmd(cmd, tmp_path, src, "=")
    assert res.returncode == 1


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_cursor_on_empty_line_exits_1(tmp_path, cmd):
    src = "value = 1\n\nvalue\n"
    path = write(tmp_path, src)
    res = run_sith([cmd, path, 2, 0], tmp_path)
    assert res.returncode == 1


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_missing_file_exits_1(tmp_path, cmd):
    res = run_sith([cmd, tmp_path / "nope.py", 1, 0], tmp_path)
    assert res.returncode == 1
