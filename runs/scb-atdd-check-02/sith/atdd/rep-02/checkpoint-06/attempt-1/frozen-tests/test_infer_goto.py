import json

import pytest

from conftest import locate, names, nav, nav_raw, run_sith

FIELDS = {
    "name",
    "type",
    "full_name",
    "module_path",
    "line",
    "column",
    "description",
    "docstring",
}

NONE_NAMES = {"builtins.None", "builtins.NoneType"}

CALC = (
    '"""Example module."""\n'  # 1
    "import os\n"  # 2
    "\n"  # 3
    "DEFAULT = 10\n"  # 4
    "\n"  # 5
    "\n"  # 6
    "class Calculator:\n"  # 7
    '    """A simple calculator."""\n'  # 8
    "\n"  # 9
    "    def __init__(self, start):\n"  # 10
    "        self.value = 0\n"  # 11
    "        self.label = 'calc'\n"  # 12
    "\n"  # 13
    "    def add(self, amount):\n"  # 14
    '        """Add an amount."""\n'  # 15
    "        self.value = self.value + amount\n"  # 16
    "        return self.value\n"  # 17
    "\n"  # 18
    "    def clone(self):\n"  # 19
    "        return Calculator(self.value)\n"  # 20
    "\n"  # 21
    "\n"  # 22
)


def write(tmp_path, name, source):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return path


def at(tmp_path, command, source, needle, occurrence=-1, offset=0, filename="main.py"):
    path = write(tmp_path, filename, source)
    line, col = locate(source, needle, occurrence, offset)
    return nav(command, path, line, col)


def full_names(defs):
    return sorted(d["full_name"] for d in defs)


def assert_builtin(d, name):
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0
    assert d["column"] == 0


# ---------------------------------------------------------------- output format


def test_goto_class_output_format(tmp_path):
    src = CALC + "Calculator\n"
    path = write(tmp_path, "example.py", src)
    line, col = locate(src, "Calculator", -1)
    proc = run_sith("goto", path, line, col)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith("\n")
    data = json.loads(proc.stdout)
    assert proc.stdout == json.dumps(data, separators=(",", ":")) + "\n"
    assert list(data) == ["definitions"]
    assert data["definitions"] == [
        {
            "name": "Calculator",
            "type": "class",
            "full_name": "example.Calculator",
            "module_path": "example.py",
            "line": 7,
            "column": 6,
            "description": "class Calculator",
            "docstring": "A simple calculator.",
        }
    ]


def test_all_fields_present_with_types(tmp_path):
    src = CALC + "c = Calculator(1)\nc\n"
    for command in ("infer", "goto"):
        defs = at(tmp_path, command, src, "c\n", -1, filename="example.py")
        assert defs
        for d in defs:
            assert set(d) == FIELDS
            for key in ("name", "type", "full_name", "module_path", "description", "docstring"):
                assert isinstance(d[key], str)
            assert isinstance(d["line"], int) and isinstance(d["column"], int)
            assert d["type"] in {"module", "class", "function", "instance", "statement", "param"}


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_cursor_not_on_name_exits_1(tmp_path, command):
    src = "x = 1\n\ny = x\n"
    path = write(tmp_path, "main.py", src)
    assert nav_raw(command, path, 1, 2).returncode == 1  # on '='
    assert nav_raw(command, path, 2, 0).returncode == 1  # blank line


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_missing_file_exits_1(tmp_path, command):
    proc = nav_raw(command, tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_line_out_of_range_exits_1(tmp_path, command):
    path = write(tmp_path, "main.py", "x = 1\nx\n")
    assert nav_raw(command, path, 20, 0).returncode == 1


def test_unresolvable_name_returns_empty(tmp_path):
    src = "y = unknown_func()\ny\n"
    assert at(tmp_path, "infer", src, "y\n") == []
    src = "undefined_name_zz\n"
    assert at(tmp_path, "goto", src, "undefined_name_zz", offset=2) == []
    assert at(tmp_path, "infer", src, "undefined_name_zz", offset=2) == []


def test_empty_definitions_output_exact(tmp_path):
    src = "undefined_name_zz\n"
    path = write(tmp_path, "main.py", src)
    proc = run_sith("goto", path, 1, 3)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == '{"definitions":[]}\n'


# ---------------------------------------------------------------- goto


def test_goto_function_column_is_name(tmp_path):
    src = "def foo_fn(a, b=2):\n    '''Doc of foo.'''\n    return a\n\nfoo_fn(1)\n"
    defs = at(tmp_path, "goto", src, "foo_fn", -1, offset=1)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "foo_fn"
    assert d["type"] == "function"
    assert d["full_name"] == "main.foo_fn"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def foo_fn(a, b=2)"
    assert d["docstring"] == "Doc of foo."


def test_goto_and_infer_bare_function_agree(tmp_path):
    src = "def foo_fn(a):\n    return a\n\nfoo_fn\n"
    g = at(tmp_path, "goto", src, "foo_fn")
    i = at(tmp_path, "infer", src, "foo_fn")
    assert len(g) == 1 and len(i) == 1
    for d in (g[0], i[0]):
        assert d["type"] == "function"
        assert d["full_name"] == "main.foo_fn"
        assert (d["line"], d["column"]) == (1, 4)


def test_goto_assignment(tmp_path):
    src = "a = 1\nb = 2\nmy_var = a + b\nprint(my_var)\n"
    defs = at(tmp_path, "goto", src, "my_var", -1)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "my_var"
    assert d["module_path"] == "main.py"
    assert d["full_name"] == "main.my_var"
    assert (d["line"], d["column"]) == (3, 0)
    assert d["description"] in {"a + b", "my_var = a + b"}


def test_goto_assignment_does_not_follow_chain(tmp_path):
    src = "orig = 1\nalias = orig\nalias\n"
    defs = at(tmp_path, "goto", src, "alias", -1)
    assert [(d["line"], d["column"]) for d in defs] == [(2, 0)]


def test_goto_on_definition_itself(tmp_path):
    src = "class Bar:\n    pass\n"
    defs = at(tmp_path, "goto", src, "Bar", offset=1)
    assert len(defs) == 1
    assert defs[0]["type"] == "class"
    assert (defs[0]["line"], defs[0]["column"]) == (1, 6)


def test_goto_conditional_assignments_sorted(tmp_path):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    choice = 1\n"
        "else:\n"
        "    choice = 'one'\n"
        "choice\n"
    )
    defs = at(tmp_path, "goto", src, "choice", -1)
    assert [(d["line"], d["column"]) for d in defs] == [(3, 4), (5, 4)]
    assert all(d["name"] == "choice" for d in defs)


def test_goto_import_binding(tmp_path):
    src = "import os\nfrom os import path\n\nos\npath\n"
    defs = at(tmp_path, "goto", src, "os\n", -1)
    assert len(defs) == 1
    assert (defs[0]["line"], defs[0]["column"]) == (1, 7)
    assert defs[0]["module_path"] == "main.py"
    assert defs[0]["description"] == "import os"
    defs = at(tmp_path, "goto", src, "path", -1)
    assert len(defs) == 1
    assert (defs[0]["line"], defs[0]["column"]) == (2, 15)
    assert defs[0]["description"] == "from os import path"


def test_goto_param(tmp_path):
    src = "def scale(factor, amount):\n    return amount * factor\n"
    defs = at(tmp_path, "goto", src, "amount", -1)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "param"
    assert d["name"] == "amount"
    assert (d["line"], d["column"]) == (1, 18)


def test_goto_method_full_name(tmp_path):
    src = CALC + "c = Calculator(1)\nc.add(2)\n"
    defs = at(tmp_path, "goto", src, "add", -1, filename="example.py")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["name"] == "add"
    assert d["full_name"] == "example.Calculator.add"
    assert (d["line"], d["column"]) == (14, 8)
    assert d["description"] == "def add(self, amount)"
    assert d["docstring"] == "Add an amount."


def test_goto_local_variable_shadows_global(tmp_path):
    src = "val = 1\n\ndef f():\n    val = 'x'\n    return val\n"
    defs = at(tmp_path, "goto", src, "val", -1)
    assert [(d["line"], d["column"]) for d in defs] == [(4, 4)]
    assert defs[0]["full_name"] in {"main.f.val", "main.val"}


# ---------------------------------------------------------------- infer: literals & assignments


@pytest.mark.parametrize(
    "rhs,builtin",
    [("42", "int"), ("'text'", "str"), ("3.5", "float"), ("[1, 2]", "list"),
     ("{'a': 1}", "dict"), ("True", "bool"), ("None", None)],
)
def test_infer_literal_assignment(tmp_path, rhs, builtin):
    src = f"thing = {rhs}\nthing\n"
    defs = at(tmp_path, "infer", src, "thing", -1)
    assert len(defs) == 1
    d = defs[0]
    if builtin is None:
        assert d["full_name"] in NONE_NAMES
        assert d["type"] == "instance"
        assert d["module_path"] == "" and d["line"] == 0 and d["column"] == 0
    else:
        assert_builtin(d, builtin)
        assert d["name"] == builtin


def test_infer_assignment_chain(tmp_path):
    src = "a = 'hello'\nb = a\nc = b\nc\n"
    defs = at(tmp_path, "infer", src, "c", -1)
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_class_instantiation(tmp_path):
    src = CALC + "calc = Calculator(1)\nother = calc\nother\n"
    defs = at(tmp_path, "infer", src, "other", -1, filename="example.py")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "example.Calculator"
    assert d["module_path"] == "example.py"
    assert (d["line"], d["column"]) == (7, 6)
    assert d["description"] == "instance of Calculator"


def test_infer_bare_class_is_class(tmp_path):
    src = CALC + "Calculator\n"
    defs = at(tmp_path, "infer", src, "Calculator", -1, filename="example.py")
    assert len(defs) == 1
    assert defs[0]["type"] == "class"
    assert defs[0]["full_name"] == "example.Calculator"
    assert defs[0]["description"] == "class Calculator"


def test_infer_conditional_assignment_union(tmp_path):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    choice = 1\n"
        "else:\n"
        "    choice = 'one'\n"
        "choice\n"
    )
    defs = at(tmp_path, "infer", src, "choice", -1)
    assert full_names(defs) == ["builtins.int", "builtins.str"]


def test_infer_uses_latest_assignment(tmp_path):
    src = "v = 1\nv = 'now a string'\nv\n"
    defs = at(tmp_path, "infer", src, "v", -1)
    assert full_names(defs) == ["builtins.str"]


# ---------------------------------------------------------------- infer: function returns


def test_infer_function_return(tmp_path):
    src = "def make():\n    return 1.5\n\nr = make()\nr\n"
    defs = at(tmp_path, "infer", src, "r", -1)
    assert len(defs) == 1
    assert_builtin(defs[0], "float")


def test_infer_function_multiple_returns(tmp_path):
    src = (
        "def pick(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'no'\n"
        "\n"
        "r = pick(True)\n"
        "r\n"
    )
    defs = at(tmp_path, "infer", src, "r", -1)
    assert full_names(defs) == ["builtins.int", "builtins.str"]


@pytest.mark.parametrize("body", ["    pass\n", "    x = 1\n    return\n"])
def test_infer_function_no_return_is_none(tmp_path, body):
    src = "def nothing():\n" + body + "\nr = nothing()\nr\n"
    defs = at(tmp_path, "infer", src, "r", -1)
    assert len(defs) == 1
    assert defs[0]["full_name"] in NONE_NAMES
    assert defs[0]["module_path"] == ""


def test_infer_function_returning_instance(tmp_path):
    src = CALC + "def factory():\n    return Calculator(0)\n\nobj = factory()\nobj\n"
    defs = at(tmp_path, "infer", src, "obj", -1, filename="example.py")
    assert len(defs) == 1
    assert defs[0]["type"] == "instance"
    assert defs[0]["full_name"] == "example.Calculator"


def test_infer_method_return(tmp_path):
    src = CALC + "c = Calculator(1)\nd = c.clone()\nd\n"
    defs = at(tmp_path, "infer", src, "d", -1, filename="example.py")
    assert len(defs) == 1
    assert defs[0]["type"] == "instance"
    assert defs[0]["full_name"] == "example.Calculator"


# ---------------------------------------------------------------- infer: attributes


def test_infer_instance_attribute_from_init(tmp_path):
    src = CALC + "c = Calculator(1)\nlab = c.label\nlab\n"
    defs = at(tmp_path, "infer", src, "lab", -1, filename="example.py")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_cursor_on_attribute_name(tmp_path):
    src = CALC + "c = Calculator(1)\nc.label\n"
    defs = at(tmp_path, "infer", src, "label", -1, offset=2, filename="example.py")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


# ---------------------------------------------------------------- infer: imports


def test_infer_follows_import_to_other_module(tmp_path):
    write(tmp_path, "helper.py", "def helper_fn(x):\n    '''Help.'''\n    return x\n")
    src = "from helper import helper_fn\n\nhelper_fn\n"
    defs = at(tmp_path, "infer", src, "helper_fn", -1)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "helper_fn"
    assert d["type"] == "function"
    assert d["full_name"] == "helper.helper_fn"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def helper_fn(x)"
    assert d["docstring"] == "Help."
    # goto stays at the import binding in the current file
    g = at(tmp_path, "goto", src, "helper_fn", -1)
    assert len(g) == 1
    assert g[0]["module_path"] == "main.py"
    assert (g[0]["line"], g[0]["column"]) == (1, 19)


def test_infer_instance_of_imported_class(tmp_path):
    write(tmp_path, "shapes.py", "\nclass Square:\n    def area(self):\n        return 4\n")
    src = "import shapes\n\nsq = shapes.Square()\nsq\n"
    defs = at(tmp_path, "infer", src, "sq", -1)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert d["full_name"] == "shapes.Square"
    assert d["module_path"] == "shapes.py"
    assert (d["line"], d["column"]) == (2, 6)


# ---------------------------------------------------------------- dataclasses


DC_FORMS = [
    ("import dataclasses\n", "@dataclasses.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass"),
    ("from dataclasses import dataclass as dc\n", "@dc"),
    ("import dataclasses as dcs\n", "@dcs.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass(frozen=True)"),
]


def dc_source(imp, deco):
    return (
        imp
        + "\n"
        + deco
        + "\n"
        + "class Point:\n"
        + "    x_coord: int\n"
        + "    y_coord: float\n"
        + "    tag: str = 'p'\n"
        + "\n"
        + "    def norm(self):\n"
        + "        return 0\n"
        + "\n"
        + "pt = Point(1, 2.0)\n"
    )


@pytest.mark.parametrize("imp,deco", DC_FORMS)
def test_dataclass_field_completion(sith, imp, deco):
    comps = sith.complete_at_end(dc_source(imp, deco) + "pt.")
    ns = names(comps)
    for n in ["x_coord", "y_coord", "tag", "norm"]:
        assert n in ns
    comps = sith.complete_at_end(dc_source(imp, deco) + "pt.y_")
    assert names(comps) == ["y_coord"]


@pytest.mark.parametrize("imp,deco", DC_FORMS)
def test_dataclass_field_inference(tmp_path, imp, deco):
    src = dc_source(imp, deco) + "a = pt.x_coord\nb = pt.y_coord\na\nb\n"
    assert full_names(at(tmp_path, "infer", src, "a\n", -1)) == ["builtins.int"]
    assert full_names(at(tmp_path, "infer", src, "b\n", -1)) == ["builtins.float"]


# ---------------------------------------------------------------- narrowing


UNION = (
    "import sys\n"
    "\n"
    "class Alpha:\n"
    "    def alpha_method(self):\n"
    "        pass\n"
    "\n"
    "class Beta:\n"
    "    def beta_method(self):\n"
    "        pass\n"
    "\n"
    "if sys.argv:\n"
    "    item = Alpha()\n"
    "else:\n"
    "    item = Beta()\n"
)


def test_infer_union_of_instances(tmp_path):
    defs = at(tmp_path, "infer", UNION + "item\n", "item", -1)
    assert full_names(defs) == ["main.Alpha", "main.Beta"]
    assert all(d["type"] == "instance" for d in defs)
    assert [d["line"] for d in defs] == [3, 7]


def test_union_completion_includes_all_types(sith):
    comps = sith.complete_at_end(UNION + "item.")
    ns = names(comps)
    assert "alpha_method" in ns and "beta_method" in ns


def test_isinstance_narrowing_infer(tmp_path):
    src = UNION + "if isinstance(item, Beta):\n    item\n"
    defs = at(tmp_path, "infer", src, "item\n", -1)
    assert full_names(defs) == ["main.Beta"]
    assert defs[0]["type"] == "instance"


def test_isinstance_narrowing_param(tmp_path):
    src = (
        "class Alpha:\n"
        "    def alpha_method(self):\n"
        "        pass\n"
        "\n"
        "def handle(obj):\n"
        "    if isinstance(obj, Alpha):\n"
        "        obj\n"
    )
    defs = at(tmp_path, "infer", src, "obj\n", -1)
    assert full_names(defs) == ["main.Alpha"]
    assert defs[0]["type"] == "instance"


def test_isinstance_narrowing_completion(sith):
    comps = sith.complete_at_end(UNION + "if isinstance(item, Alpha):\n    item.")
    ns = names(comps)
    assert "alpha_method" in ns
    assert "beta_method" not in ns


def test_is_not_none_narrowing(tmp_path):
    src = (
        "import sys\n"
        "\n"
        "class Alpha:\n"
        "    pass\n"
        "\n"
        "if sys.argv:\n"
        "    maybe = None\n"
        "else:\n"
        "    maybe = Alpha()\n"
        "\n"
        "if maybe is not None:\n"
        "    maybe\n"
    )
    defs = at(tmp_path, "infer", src, "maybe\n", -1)
    assert full_names(defs) == ["main.Alpha"]
    no_narrow = at(tmp_path, "infer", src, "maybe", 2)  # 'maybe is not None' test
    assert len(no_narrow) == 2


# ---------------------------------------------------------------- completion via inference


def test_completion_through_function_return(sith):
    src = CALC + "def factory():\n    return Calculator(0)\n\nobj = factory()\nobj."
    ns = names(sith.complete_at_end(src))
    for n in ["add", "clone", "value", "label"]:
        assert n in ns


def test_completion_through_assignment_chain(sith):
    src = CALC + "first = Calculator(0)\nsecond = first\nsecond.a"
    assert names(sith.complete_at_end(src)) == ["add"]


def test_completion_through_method_return(sith):
    src = CALC + "c = Calculator(0)\nc.clone().cl"
    assert names(sith.complete_at_end(src)) == ["clone"]
