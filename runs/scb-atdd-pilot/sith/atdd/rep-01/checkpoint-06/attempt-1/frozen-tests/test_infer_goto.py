import json

import pytest

from conftest import MARK, names, run_sith


FIELDS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}


def _locate(source):
    assert source.count(MARK) == 1
    idx = source.index(MARK)
    before = source[:idx]
    line = before.count("\n") + 1
    col = len(before) - (before.rfind("\n") + 1)
    return line, col, source.replace(MARK, "")


class Query:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def write(self, name, content):
        p = self.tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def raw(self, cmd, source, filename="main.py"):
        line, col, text = _locate(source)
        path = self.write(filename, text)
        return run_sith(cmd, path, line, col)

    def __call__(self, cmd, source, filename="main.py"):
        proc = self.raw(cmd, source, filename)
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
        out = proc.stdout.decode("utf-8")
        data = json.loads(out)
        assert list(data.keys()) == ["definitions"]
        defs = data["definitions"]
        assert isinstance(defs, list)
        for d in defs:
            assert set(d.keys()) == FIELDS, d
        return defs


@pytest.fixture
def q(tmp_path):
    return Query(tmp_path)


@pytest.fixture
def infer(q):
    return lambda src, filename="main.py": q("infer", src, filename)


@pytest.fixture
def goto(q):
    return lambda src, filename="main.py": q("goto", src, filename)


@pytest.fixture
def complete_(tmp_path):
    from conftest import Completer
    return Completer(tmp_path)


def one(defs):
    assert len(defs) == 1, defs
    return defs[0]


def loc(d):
    return (d["module_path"], d["line"], d["column"])


CALC = (
    "class Calculator:\n"            # 1
    "    def add(self, a, b):\n"     # 2
    "        return a + b\n"         # 3
    "    def reset(self):\n"         # 4
    "        self.total = 0\n"       # 5
    "\n"                             # 6
    "def make():\n"                  # 7
    "    return Calculator()\n"      # 8
)


# ---------------------------------------------------------------- output format / errors

@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_output_is_compact_json(q, cmd):
    proc = q.raw(cmd, CALC + "c = Calculator()\n<|>c\n")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode("utf-8")
    assert out.endswith("\n")
    data = json.loads(out)
    assert out == json.dumps(data, separators=(",", ":")) + "\n"
    assert list(data.keys()) == ["definitions"]
    assert len(data["definitions"]) == 1
    assert set(data["definitions"][0].keys()) == FIELDS


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_cursor_not_on_name_exits_1(q, cmd):
    proc = q.raw(cmd, "x = 1\ny <|>= x\n")
    assert proc.returncode == 1
    assert proc.stderr.strip()


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_cursor_on_blank_line_exits_1(q, cmd):
    proc = q.raw(cmd, "x = 1\n<|>\ny = 2\n")
    assert proc.returncode == 1


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_unresolved_name_returns_empty(q, cmd):
    assert q(cmd, "x = 1\n<|>qqzz_undefined_name\n") == []


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_missing_file_exits_1(tmp_path, cmd):
    proc = run_sith(cmd, tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()
    assert proc.stdout.strip() == b""


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_line_out_of_range_exits_1(q, cmd):
    p = q.write("main.py", "x = 1\n")
    proc = run_sith(cmd, p, 40, 0)
    assert proc.returncode == 1


def test_complete_still_works(complete_):
    assert "Calculator" in names(complete_(CALC + "Calc<|>\n"))


# ---------------------------------------------------------------- infer: literals

@pytest.mark.parametrize("literal,builtin", [("1", "int"), ("'s'", "str"), ("1.5", "float"),
                                              ("[1]", "list"), ("{}", "dict")])
def test_infer_literal_builtin(infer, literal, builtin):
    d = one(infer("x = %s\n<|>x\n" % literal))
    assert d["name"] == builtin
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + builtin
    assert d["module_path"] == ""
    assert d["line"] == 0 and d["column"] == 0


def test_infer_none_literal(infer):
    d = one(infer("x = None\n<|>x\n"))
    assert d["type"] == "instance"
    assert d["full_name"].startswith("builtins.")
    assert d["module_path"] == "" and d["line"] == 0 and d["column"] == 0


def test_infer_cursor_inside_name(infer):
    d = one(infer("value = 'abc'\nval<|>ue\n"))
    assert d["full_name"] == "builtins.str"


# ---------------------------------------------------------------- infer: classes / instances

def test_infer_class_instantiation(infer):
    d = one(infer(CALC + "c = Calculator()\n<|>c\n"))
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1 and d["column"] == 6
    assert d["description"] == "instance of Calculator"


def test_infer_class_name(infer):
    d = one(infer(CALC + "<|>Calculator\n"))
    assert d == {
        "name": "Calculator", "type": "class", "full_name": "main.Calculator",
        "module_path": "main.py", "line": 1, "column": 6,
        "description": "class Calculator", "docstring": "",
    }


def test_infer_class_docstring(infer):
    src = 'class Doc:\n    """Documented class."""\n    pass\n<|>Doc\n'
    d = one(infer(src))
    assert d["type"] == "class"
    assert "Documented class." in d["docstring"]


def test_infer_function_name(infer):
    src = "def add(a, b):\n    '''Adds things.'''\n    return a + b\n<|>add\n"
    d = one(infer(src))
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.add"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1 and d["column"] == 4
    assert d["description"] == "def add(a, b)"
    assert "Adds things." in d["docstring"]


def test_infer_and_goto_same_for_bare_function(infer, goto):
    src = "def add(a, b):\n    return a + b\n<|>add(1, 2)\n"
    i, g = one(infer(src)), one(goto(src))
    assert loc(i) == loc(g) == ("main.py", 1, 4)
    assert i["type"] == g["type"] == "function"


def test_infer_method_full_name(infer):
    d = one(infer(CALC + "c = Calculator()\nc.<|>add\n"))
    assert d["type"] == "function"
    assert d["full_name"] == "main.Calculator.add"
    assert d["line"] == 2 and d["column"] == 8
    assert d["description"] == "def add(self, a, b)"


# ---------------------------------------------------------------- infer: assignments / returns

def test_infer_assignment_chain(infer):
    d = one(infer(CALC + "a = Calculator()\nb = a\nc = b\n<|>c\n"))
    assert d["type"] == "instance" and d["full_name"] == "main.Calculator"


def test_infer_function_return(infer):
    d = one(infer(CALC + "x = make()\n<|>x\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"
    assert d["line"] == 1


def test_infer_return_of_literal(infer):
    d = one(infer("def f():\n    return 'text'\nr = f()\n<|>r\n"))
    assert d["full_name"] == "builtins.str"


def test_infer_multiple_return_types(infer):
    src = (
        "def f(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'x'\n"
        "r = f(True)\n"
        "<|>r\n"
    )
    defs = infer(src)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


def test_infer_no_return_is_none(infer):
    d = one(infer("def f():\n    x = 1\nr = f()\n<|>r\n"))
    assert d["full_name"] in ("builtins.None", "builtins.NoneType")
    assert d["module_path"] == "" and d["line"] == 0


def test_infer_bare_return_is_none(infer):
    d = one(infer("def f():\n    return\nr = f()\n<|>r\n"))
    assert d["full_name"] in ("builtins.None", "builtins.NoneType")


def test_infer_conditional_assignment_sorted(infer):
    src = (
        "import sys\n"
        "class B:\n    pass\n"         # B at line 2
        "class A:\n    pass\n"         # A at line 4
        "if sys.argv:\n"
        "    x = A()\n"
        "else:\n"
        "    x = B()\n"
        "<|>x\n"
    )
    defs = infer(src)
    assert [d["name"] for d in defs] == ["B", "A"]
    assert [d["line"] for d in defs] == [2, 4]
    assert all(d["type"] == "instance" for d in defs)


def test_infer_instance_attribute(infer):
    src = (
        "class Engine:\n"
        "    pass\n"
        "class Car:\n"
        "    def __init__(self):\n"
        "        self.engine = Engine()\n"
        "car = Car()\n"
        "car.<|>engine\n"
    )
    d = one(infer(src))
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Engine"
    assert d["line"] == 1 and d["column"] == 6


def test_infer_attribute_via_function_return(infer):
    src = CALC + "obj = make()\nobj.<|>reset\n"
    d = one(infer(src))
    assert d["full_name"] == "main.Calculator.reset"
    assert d["type"] == "function"


def test_infer_across_modules(q, infer):
    q.write("helper.py", "\n\ndef helper_fn(x):\n    '''Help.'''\n    return x\n")
    d = one(infer("from helper import helper_fn\n<|>helper_fn\n"))
    assert d["type"] == "function"
    assert d["module_path"] == "helper.py"
    assert d["full_name"] == "helper.helper_fn"
    assert d["line"] == 3 and d["column"] == 4


def test_infer_imported_class_instance(q, infer):
    q.write("shapes.py", "class Square:\n    pass\n")
    d = one(infer("import shapes\ns = shapes.Square()\n<|>s\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "shapes.Square"
    assert d["module_path"] == "shapes.py"
    assert d["description"] == "instance of Square"


# ---------------------------------------------------------------- isinstance narrowing

NARROW = (
    "import sys\n"
    "class A:\n"
    "    def a_only(self):\n"
    "        pass\n"
    "class B:\n"
    "    def b_only(self):\n"
    "        pass\n"
    "if sys.argv:\n"
    "    x = A()\n"
    "else:\n"
    "    x = B()\n"
)


def test_infer_union_without_narrowing(infer):
    assert sorted(d["name"] for d in infer(NARROW + "<|>x\n")) == ["A", "B"]


def test_infer_isinstance_narrowing(infer):
    d = one(infer(NARROW + "if isinstance(x, B):\n    <|>x\n"))
    assert d["name"] == "B" and d["type"] == "instance"


def test_infer_isinstance_narrowing_param(infer):
    src = (
        "class A:\n    pass\n"
        "def f(v):\n"
        "    if isinstance(v, A):\n"
        "        return <|>v\n"
    )
    d = one(infer(src))
    assert d["full_name"] == "main.A" and d["type"] == "instance"


def test_complete_isinstance_narrowing(complete_):
    n = names(complete_(NARROW + "if isinstance(x, A):\n    x.<|>\n"))
    assert "a_only" in n
    assert "b_only" not in n


def test_complete_union_includes_all(complete_):
    n = names(complete_(NARROW + "x.<|>\n"))
    assert "a_only" in n and "b_only" in n


# ---------------------------------------------------------------- completion via inference

def test_complete_via_function_return(complete_):
    n = names(complete_(CALC + "x = make()\nx.<|>\n"))
    assert "add" in n and "reset" in n and "total" in n


def test_complete_via_assignment_chain(complete_):
    n = names(complete_(CALC + "a = Calculator()\nb = a\nb.re<|>\n"))
    assert n == ["reset"]


def test_complete_via_instance_attribute(complete_):
    src = (
        "class Engine:\n"
        "    def start(self):\n"
        "        pass\n"
        "class Car:\n"
        "    def __init__(self):\n"
        "        self.engine = Engine()\n"
        "Car().engine.<|>\n"
    )
    assert "start" in names(complete_(src))


def test_complete_literal_inferred(complete_):
    n = names(complete_("s = 'abc'\ns.up<|>\n"))
    assert "upper" in n


# ---------------------------------------------------------------- dataclasses

@pytest.mark.parametrize("header,deco", [
    ("from dataclasses import dataclass\n", "@dataclass"),
    ("import dataclasses\n", "@dataclasses.dataclass"),
    ("from dataclasses import dataclass as dc\n", "@dc"),
    ("import dataclasses as dcs\n", "@dcs.dataclass"),
    ("from dataclasses import dataclass\n", "@dataclass(frozen=True)"),
])
def test_dataclass_field_completion(complete_, header, deco):
    src = (
        header
        + deco + "\n"
        "class Point:\n"
        "    x_coord: int\n"
        "    y_coord: str = 'a'\n"
        "    def norm(self):\n"
        "        return 0\n"
        "p = Point(1, 'b')\n"
        "p.<|>\n"
    )
    n = names(complete_(src))
    for f in ["x_coord", "y_coord", "norm"]:
        assert f in n


def test_dataclass_field_infer(infer):
    src = (
        "from dataclasses import dataclass\n"
        "class Inner:\n"
        "    pass\n"
        "@dataclass(frozen=True)\n"
        "class Box:\n"
        "    count: int\n"
        "    inner: Inner\n"
        "b = Box(1, Inner())\n"
        "b.<|>inner\n"
    )
    d = one(infer(src))
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Inner"


def test_dataclass_int_field_infer(infer):
    src = (
        "import dataclasses\n"
        "@dataclasses.dataclass\n"
        "class Box:\n"
        "    count: int\n"
        "b = Box(1)\n"
        "b.<|>count\n"
    )
    d = one(infer(src))
    assert d["full_name"] == "builtins.int"


# ---------------------------------------------------------------- goto

def test_goto_variable_assignment(goto):
    d = one(goto("value = 1\nother = 2\nprint(<|>value)\n"))
    assert d["name"] == "value"
    assert d["type"] == "statement"
    assert d["full_name"] == "main.value"
    assert loc(d) == ("main.py", 1, 0)


def test_goto_variable_chain_stops_at_assignment(goto):
    d = one(goto(CALC + "a = Calculator()\nb = a\n<|>b\n"))
    assert d["name"] == "b"
    assert d["line"] == 10 and d["column"] == 0


def test_goto_function(goto):
    src = "\ndef  add(a, b):\n    return a + b\nx = <|>add(1, 2)\n"
    d = one(goto(src))
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.add"
    assert loc(d) == ("main.py", 2, 5)
    assert d["description"] == "def add(a, b)"


def test_goto_class(goto):
    d = one(goto(CALC + "c = <|>Calculator()\n"))
    assert d["type"] == "class"
    assert d["description"] == "class Calculator"
    assert loc(d) == ("main.py", 1, 6)
    assert d["docstring"] == ""


def test_goto_method(goto):
    d = one(goto(CALC + "c = Calculator()\nc.<|>reset()\n"))
    assert d["name"] == "reset"
    assert d["full_name"] == "main.Calculator.reset"
    assert loc(d) == ("main.py", 4, 8)
    assert d["description"] == "def reset(self)"


def test_goto_param(goto):
    d = one(goto("def f(alpha, beta):\n    return <|>beta\n"))
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert loc(d) == ("main.py", 1, 13)


def test_goto_on_definition_itself(goto):
    d = one(goto("def <|>foo():\n    pass\n"))
    assert d["name"] == "foo" and loc(d) == ("main.py", 1, 4)


def test_goto_conditional_assignment_multiple(goto):
    src = (
        "import sys\n"
        "if sys.argv:\n"
        "    x = 1\n"
        "else:\n"
        "    x = 'a'\n"
        "<|>x\n"
    )
    defs = goto(src)
    assert [loc(d) for d in defs] == [("main.py", 3, 4), ("main.py", 5, 4)]
    assert all(d["name"] == "x" for d in defs)


def test_goto_import_binding(q, goto):
    q.write("helper.py", "def helper_fn():\n    pass\n")
    d = one(goto("import os\nfrom helper import helper_fn\n<|>helper_fn()\n"))
    assert d["name"] == "helper_fn"
    assert loc(d) == ("main.py", 2, 19)
    assert d["description"] == "from helper import helper_fn"


def test_goto_import_module_binding(goto):
    d = one(goto("import os\n<|>os.getcwd()\n"))
    assert d["name"] == "os"
    assert loc(d) == ("main.py", 1, 7)
    assert d["description"] == "import os"


def test_goto_vs_infer_differ_for_instance(goto, infer):
    src = CALC + "obj = Calculator()\n<|>obj\n"
    g = one(goto(src))
    i = one(infer(src))
    assert g["name"] == "obj" and g["line"] == 9
    assert i["name"] == "Calculator" and i["line"] == 1 and i["type"] == "instance"


def test_goto_module_path_relative_to_file_dir(q):
    defs = q("goto", "zz_val = 3\n<|>zz_val\n", filename="sub/dir/mod.py")
    d = one(defs)
    assert d["module_path"] == "mod.py"
    assert d["full_name"] == "mod.zz_val"


def test_goto_nested_function_full_name(goto):
    src = (
        "class Outer:\n"
        "    def method(self):\n"
        "        pass\n"
        "Outer.<|>method\n"
    )
    d = one(goto(src))
    assert d["full_name"] == "main.Outer.method"
