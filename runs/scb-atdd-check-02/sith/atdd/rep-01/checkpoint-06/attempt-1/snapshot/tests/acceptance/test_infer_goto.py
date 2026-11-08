import json

from conftest import names, run_sith

FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
          "description", "docstring"}


def pos(src, needle, occurrence=-1, offset=0):
    """1-based line / 0-based col of `needle` (last occurrence by default)."""
    idxs = []
    start = 0
    while True:
        i = src.find(needle, start)
        if i < 0:
            break
        idxs.append(i)
        start = i + 1
    assert idxs, needle
    i = idxs[occurrence] + offset
    before = src[:i]
    line = before.count("\n") + 1
    col = i - (before.rfind("\n") + 1)
    return line, col


def query(cmd, tmp_path, src, needle, occurrence=-1, offset=0, name="main.py"):
    p = tmp_path / name
    p.write_text(src, encoding="utf-8")
    line, col = pos(src, needle, occurrence, offset)
    r = run_sith(cmd, p, line, col)
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    body = r.stdout[:-1]
    data = json.loads(body)
    assert list(data.keys()) == ["definitions"]
    assert body == json.dumps(data, separators=(",", ":"))
    for d in data["definitions"]:
        assert set(d.keys()) == FIELDS
        assert d["type"] in {"module", "class", "function", "instance",
                             "statement", "param"}
    return data["definitions"]


def infer(tmp_path, src, needle, **kw):
    return query("infer", tmp_path, src, needle, **kw)


def goto(tmp_path, src, needle, **kw):
    return query("goto", tmp_path, src, needle, **kw)


def assert_builtin(d, name):
    assert d["name"] == name
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0
    assert d["column"] == 0


def full_names(defs):
    return sorted(d["full_name"] for d in defs)


# ---------------- infer: literals and assignments ----------------

def test_infer_int_literal_assignment(tmp_path):
    defs = infer(tmp_path, "x = 1\nx\n", "x")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_str_literal_assignment(tmp_path):
    defs = infer(tmp_path, "s = 'hi'\nprint(s)\n", "s")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_follows_assignment_chain(tmp_path):
    src = "a = [1]\nb = a\nc = b\nc\n"
    defs = infer(tmp_path, src, "c")
    assert len(defs) == 1
    assert_builtin(defs[0], "list")


def test_infer_cursor_inside_name(tmp_path):
    defs = infer(tmp_path, "value = 'x'\nvalue\n", "value", offset=2)
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


# ---------------- infer: functions ----------------

def test_infer_function_return_type(tmp_path):
    src = "def f():\n    return 1\nr = f()\nr\n"
    defs = infer(tmp_path, src, "r")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_multiple_return_types(tmp_path):
    src = (
        "def f(a):\n"
        "    if a:\n"
        "        return 1\n"
        "    return 'x'\n"
        "r = f(1)\n"
        "r\n"
    )
    defs = infer(tmp_path, src, "r")
    assert full_names(defs) == ["builtins.int", "builtins.str"]
    for d in defs:
        assert d["type"] == "instance"
        assert d["module_path"] == ""


def test_infer_no_return_is_none(tmp_path):
    src = "def f():\n    pass\nr = f()\nr\n"
    defs = infer(tmp_path, src, "r")
    assert len(defs) == 1
    assert_builtin(defs[0], "None")


def test_infer_bare_return_is_none(tmp_path):
    src = "def f():\n    print(1)\n    return\nr = f()\nr\n"
    defs = infer(tmp_path, src, "r")
    assert len(defs) == 1
    assert_builtin(defs[0], "None")


def test_infer_function_name(tmp_path):
    src = (
        "def add(a, b):\n"
        "    \"\"\"Add two numbers.\"\"\"\n"
        "    return a + b\n"
        "add\n"
    )
    defs = infer(tmp_path, src, "add")
    assert defs == [{
        "name": "add", "type": "function", "full_name": "main.add",
        "module_path": "main.py", "line": 1, "column": 4,
        "description": "def add(a, b)", "docstring": "Add two numbers.",
    }]


def test_infer_function_returning_instance(tmp_path):
    src = (
        "class Calc:\n"
        "    pass\n"
        "def make():\n"
        "    return Calc()\n"
        "c = make()\n"
        "c\n"
    )
    defs = infer(tmp_path, src, "c")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Calc"
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calc"
    assert d["line"] == 1


# ---------------- infer: classes ----------------

def test_infer_class_instantiation(tmp_path):
    src = (
        "class Calculator:\n"
        "    \"\"\"A calculator.\"\"\"\n"
        "    def add(self, a, b):\n"
        "        return a + b\n"
        "c = Calculator()\n"
        "c\n"
    )
    defs = infer(tmp_path, src, "c")
    assert defs == [{
        "name": "Calculator", "type": "instance",
        "full_name": "main.Calculator", "module_path": "main.py",
        "line": 1, "column": 6, "description": "instance of Calculator",
        "docstring": "A calculator.",
    }]


def test_infer_class_name_is_class(tmp_path):
    src = "class Foo:\n    pass\nFoo\n"
    defs = infer(tmp_path, src, "Foo")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Foo"
    assert d["type"] == "class"
    assert d["full_name"] == "main.Foo"
    assert d["line"] == 1
    assert d["column"] == 6
    assert d["description"] == "class Foo"
    assert d["docstring"] == ""


def test_infer_method_full_name(tmp_path):
    src = (
        "class C:\n"
        "    def meth(self, x):\n"
        "        return x\n"
        "C().meth\n"
    )
    defs = infer(tmp_path, src, "meth")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "main.C.meth"
    assert d["line"] == 2
    assert d["column"] == 8
    assert d["description"] == "def meth(self, x)"


def test_infer_method_return_value(tmp_path):
    src = (
        "class C:\n"
        "    def get(self):\n"
        "        return 'v'\n"
        "res = C().get()\n"
        "res\n"
    )
    defs = infer(tmp_path, src, "res")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_instance_attribute(tmp_path):
    src = (
        "class P:\n"
        "    def __init__(self):\n"
        "        self.name = 'x'\n"
        "p = P()\n"
        "p.name\n"
    )
    defs = infer(tmp_path, src, "name")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_infer_class_from_other_module(tmp_path):
    (tmp_path / "helper.py").write_text(
        "import os\n\nclass Thing:\n    \"\"\"T.\"\"\"\n", encoding="utf-8")
    src = "from helper import Thing\nt = Thing()\nt\n"
    defs = infer(tmp_path, src, "t")
    assert defs == [{
        "name": "Thing", "type": "instance", "full_name": "helper.Thing",
        "module_path": "helper.py", "line": 3, "column": 6,
        "description": "instance of Thing", "docstring": "T.",
    }]


# ---------------- infer: dataclasses ----------------

def test_infer_dataclass_field(tmp_path):
    src = (
        "from dataclasses import dataclass\n"
        "@dataclass\n"
        "class D:\n"
        "    n: int\n"
        "    s: str = 'a'\n"
        "d = D(1)\n"
        "d.n\n"
    )
    defs = infer(tmp_path, src, "n")
    assert len(defs) == 1
    assert_builtin(defs[0], "int")


def test_infer_dataclass_field_module_import_frozen(tmp_path):
    src = (
        "import dataclasses\n"
        "@dataclasses.dataclass(frozen=True)\n"
        "class D:\n"
        "    label: str\n"
        "d = D('a')\n"
        "d.label\n"
    )
    defs = infer(tmp_path, src, "label")
    assert len(defs) == 1
    assert_builtin(defs[0], "str")


def test_complete_dataclass_fields_aliased_import(comp):
    src = (
        "import dataclasses as dc\n"
        "@dc.dataclass\n"
        "class D:\n"
        "    field_one: int\n"
        "    field_two: str = 'a'\n"
        "d = D(1)\n"
        "d.field_"
    )
    assert names(comp.complete_at_end(src)) == ["field_one", "field_two"]


def test_complete_dataclass_fields_from_import_alias(comp):
    src = (
        "from dataclasses import dataclass as dcls\n"
        "@dcls(frozen=True)\n"
        "class D:\n"
        "    field_one: int\n"
        "d = D(1)\n"
        "d.field_"
    )
    assert names(comp.complete_at_end(src)) == ["field_one"]


# ---------------- narrowing / unions ----------------

UNION_SRC = (
    "class A:\n"
    "    def a_meth(self):\n"
    "        pass\n"
    "class B:\n"
    "    def b_meth(self):\n"
    "        pass\n"
    "def f(flag):\n"
    "    if flag:\n"
    "        x = A()\n"
    "    else:\n"
    "        x = B()\n"
)


def test_infer_conditional_assignment_union_sorted(tmp_path):
    src = UNION_SRC + "    x\n"
    defs = infer(tmp_path, src, "x")
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [
        ("A", "instance", 1), ("B", "instance", 4)]


def test_infer_isinstance_narrowing(tmp_path):
    src = UNION_SRC + "    if isinstance(x, B):\n        x\n"
    defs = infer(tmp_path, src, "x")
    assert len(defs) == 1
    assert defs[0]["name"] == "B"
    assert defs[0]["full_name"] == "main.B"
    assert defs[0]["type"] == "instance"


def test_complete_union_includes_all_types(comp):
    src = UNION_SRC + "    x."
    n = names(comp.complete_at_end(src))
    assert "a_meth" in n
    assert "b_meth" in n


def test_complete_isinstance_narrowing(comp):
    src = UNION_SRC + "    if isinstance(x, A):\n        x."
    n = names(comp.complete_at_end(src))
    assert "a_meth" in n
    assert "b_meth" not in n


def test_complete_uses_function_return_type(comp):
    src = (
        "class Calculator:\n"
        "    def add(self, a, b):\n"
        "        return a + b\n"
        "def make():\n"
        "    return Calculator()\n"
        "x = make()\n"
        "x.ad"
    )
    assert names(comp.complete_at_end(src)) == ["add"]


def test_complete_attribute_chain_via_instance_state(comp):
    src = (
        "class P:\n"
        "    def __init__(self):\n"
        "        self.label = 'x'\n"
        "p = P()\n"
        "p.label.upp"
    )
    assert names(comp.complete_at_end(src)) == ["upper"]


# ---------------- goto ----------------

def test_goto_variable_assignment(tmp_path):
    src = "x = 1\ny = x\n"
    defs = goto(tmp_path, src, "x")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "x"
    assert d["type"] == "statement"
    assert d["full_name"] == "main.x"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 0)
    assert d["description"] in ("1", "x = 1")


def test_goto_function(tmp_path):
    src = "def add(a, b):\n    return a + b\nadd(1, 2)\n"
    defs = goto(tmp_path, src, "add")
    assert defs == [{
        "name": "add", "type": "function", "full_name": "main.add",
        "module_path": "main.py", "line": 1, "column": 4,
        "description": "def add(a, b)", "docstring": "",
    }]


def test_goto_class(tmp_path):
    src = "class Bar:\n    \"\"\"Bar doc.\"\"\"\nb = Bar()\n"
    defs = goto(tmp_path, src, "Bar")
    assert defs == [{
        "name": "Bar", "type": "class", "full_name": "main.Bar",
        "module_path": "main.py", "line": 1, "column": 6,
        "description": "class Bar", "docstring": "Bar doc.",
    }]


def test_goto_instance_variable_is_assignment_not_class(tmp_path):
    src = "class Bar:\n    pass\nb = Bar()\nb\n"
    defs = goto(tmp_path, src, "b")
    assert len(defs) == 1
    assert defs[0]["name"] == "b"
    assert (defs[0]["line"], defs[0]["column"]) == (3, 0)


def test_goto_import_binding(tmp_path):
    src = "import os\nos.path\n"
    defs = goto(tmp_path, src, "os", occurrence=-1)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "os"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 7)
    assert d["description"] == "import os"


def test_goto_from_import_binding(tmp_path):
    (tmp_path / "helper.py").write_text("def thing():\n    pass\n",
                                        encoding="utf-8")
    src = "from helper import thing\nthing()\n"
    defs = goto(tmp_path, src, "thing")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "thing"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 19)
    assert d["description"] == "from helper import thing"


def test_goto_conditional_assignments_sorted(tmp_path):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    v = 1\n"
        "else:\n"
        "    v = 'a'\n"
        "print(v)\n"
    )
    defs = goto(tmp_path, src, "v")
    assert [(d["line"], d["column"]) for d in defs] == [(3, 4), (5, 4)]
    for d in defs:
        assert d["name"] == "v"


def test_goto_param(tmp_path):
    src = "def f(alpha):\n    return alpha\n"
    defs = goto(tmp_path, src, "alpha")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "alpha"
    assert d["type"] == "param"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_on_definition_name_itself(tmp_path):
    src = "class Outer:\n    def inner(self):\n        pass\n"
    defs = goto(tmp_path, src, "inner")
    assert len(defs) == 1
    d = defs[0]
    assert d["full_name"] == "main.Outer.inner"
    assert d["type"] == "function"
    assert (d["line"], d["column"]) == (2, 8)


def test_goto_attribute_of_instance(tmp_path):
    src = (
        "class P:\n"
        "    def __init__(self):\n"
        "        self.name = 'x'\n"
        "p = P()\n"
        "p.name\n"
    )
    defs = goto(tmp_path, src, "name")
    assert len(defs) == 1
    assert (defs[0]["line"], defs[0]["column"]) == (3, 13)
    assert defs[0]["name"] == "name"


# ---------------- unresolved / errors ----------------

def test_infer_unresolved_name_empty(tmp_path):
    assert infer(tmp_path, "undefined_thing\n", "undefined_thing") == []


def test_goto_unresolved_name_empty(tmp_path):
    assert goto(tmp_path, "undefined_thing\n", "undefined_thing") == []


def _run_raw(cmd, tmp_path, src, line, col):
    p = tmp_path / "main.py"
    p.write_text(src, encoding="utf-8")
    return run_sith(cmd, p, line, col)


def test_not_on_name_exits_1_in_comment(tmp_path):
    src = "x = 1\n# hello world\n"
    for cmd in ("infer", "goto"):
        r = _run_raw(cmd, tmp_path, src, 2, 4)
        assert r.returncode == 1, (cmd, r.stdout)


def test_not_on_name_exits_1_blank_line(tmp_path):
    src = "x = 1\n\ny = 2\n"
    for cmd in ("infer", "goto"):
        r = _run_raw(cmd, tmp_path, src, 2, 0)
        assert r.returncode == 1, (cmd, r.stdout)


def test_infer_missing_file_exits_1(tmp_path):
    for cmd in ("infer", "goto"):
        r = run_sith(cmd, tmp_path / "nope.py", 1, 0)
        assert r.returncode == 1
