import json

from conftest import goto, infer, nav_raw, names, run_sith

CALC = (
    "import os\n"                                  # 1
    "\n"                                           # 2
    "\n"                                           # 3
    "\n"                                           # 4
    "\n"                                           # 5
    "\n"                                           # 6
    "class Calculator:\n"                          # 7
    '    """A calculator."""\n'                    # 8
    "    def add(self, a, b):\n"                   # 9
    '        """Add numbers."""\n'                 # 10
    "        return a + b\n"                       # 11
)


def _builtin(d, name):
    assert d["name"] == name
    assert d["type"] == "instance"
    assert d["full_name"] == "builtins." + name
    assert d["module_path"] == ""
    assert d["line"] == 0 and d["column"] == 0


# ---------------------------------------------------------------- goto


def test_goto_class(sith):
    defs = goto(sith, CALC + "c = <|>Calculator()\n", name="example.py")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "example.Calculator"
    assert d["module_path"] == "example.py"
    assert (d["line"], d["column"]) == (7, 6)
    assert d["description"] == "class Calculator"
    assert d["docstring"] == "A calculator."


def test_goto_cursor_mid_identifier(sith):
    defs = goto(sith, CALC + "c = Calcu<|>lator()\n", name="example.py")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("Calculator", 7, 6)]


def test_goto_function_column_and_description(sith):
    src = "def foo(a, b):\n    return a\n\n\nfoo<|>(1, 2)\n"
    defs = goto(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "foo"
    assert d["type"] == "function"
    assert d["full_name"] == "main.foo"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def foo(a, b)"
    assert d["docstring"] == ""


def test_goto_method_full_name(sith):
    defs = goto(sith, CALC + "c = Calculator()\nc.<|>add(1, 2)\n", name="example.py")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "example.Calculator.add"
    assert (d["line"], d["column"]) == (9, 8)
    assert d["description"] == "def add(self, a, b)"
    assert d["docstring"] == "Add numbers."


def test_goto_assignment(sith):
    defs = goto(sith, "zz = 1\nprint(<|>zz)\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "zz"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 0)
    assert d["full_name"] == "main.zz"


def test_goto_follows_latest_assignment_not_value(sith):
    # goto lands on the binding of `b`, not on what it was assigned from
    defs = goto(sith, "a = 1\nb = a\nprint(<|>b)\n")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("b", 2, 0)]


def test_goto_param(sith):
    defs = goto(sith, "def f(x, yy):\n    return <|>yy\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "yy"
    assert d["type"] == "param"
    assert (d["line"], d["column"]) == (1, 9)


def test_goto_import_binding(sith):
    sith.write("helper.py", "def hfn():\n    return 1\n")
    defs = goto(sith, "from helper import hfn\n\nhfn<|>()\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "hfn"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1


def test_goto_conditional_assignments_sorted(sith):
    src = "import sys\nif sys.argv:\n    v = 1\nelse:\n    v = 'a'\nprint(<|>v)\n"
    defs = goto(sith, src)
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("v", 3, 4), ("v", 5, 4)]


def test_goto_unresolved_is_empty(sith):
    assert goto(sith, "print(<|>undefined_zzq)\n") == []


# ---------------------------------------------------------------- infer


def test_infer_class_name(sith):
    defs = infer(sith, CALC + "<|>Calculator\n", name="example.py")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "class"
    assert d["full_name"] == "example.Calculator"
    assert d["module_path"] == "example.py"
    assert (d["line"], d["column"]) == (7, 6)
    assert d["description"] == "class Calculator"


def test_infer_instance(sith):
    defs = infer(sith, CALC + "c = Calculator()\n<|>c\n", name="example.py")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "example.Calculator"
    assert d["module_path"] == "example.py"
    assert (d["line"], d["column"]) == (7, 6)


def test_infer_int_literal_assignment(sith):
    defs = infer(sith, "x = 1\n<|>x\n")
    assert len(defs) == 1
    _builtin(defs[0], "int")


def test_infer_str_list_dict_literals(sith):
    _builtin(infer(sith, "s = 'abc'\n<|>s\n")[0], "str")
    _builtin(infer(sith, "s = [1]\n<|>s\n")[0], "list")
    _builtin(infer(sith, "s = {'a': 1}\n<|>s\n")[0], "dict")


def test_infer_assignment_chain(sith):
    src = "class K:\n    pass\na = K()\nb = a\nc = b\n<|>c\n"
    defs = infer(sith, src)
    assert [(d["name"], d["type"], d["line"], d["column"]) for d in defs] == [("K", "instance", 1, 6)]


def test_infer_function_name(sith):
    defs = infer(sith, "def foo(a):\n    return a\n<|>foo\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "main.foo"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def foo(a)"


def test_infer_function_return(sith):
    src = "class K:\n    pass\ndef make():\n    return K()\nr = make()\n<|>r\n"
    defs = infer(sith, src)
    assert [(d["name"], d["type"], d["full_name"]) for d in defs] == [("K", "instance", "main.K")]


def test_infer_function_return_literal(sith):
    src = "def make():\n    return 'x'\nr = make()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    _builtin(defs[0], "str")


def test_infer_multiple_return_types(sith):
    src = "def make(c):\n    if c:\n        return 1\n    return 'x'\nr = make(0)\n<|>r\n"
    defs = infer(sith, src)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]
    for d in defs:
        assert d["module_path"] == "" and d["line"] == 0 and d["column"] == 0


def test_infer_no_return_is_none(sith):
    src = "def make():\n    x = 1\nr = make()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    assert defs[0]["type"] == "instance"
    assert defs[0]["full_name"] in ("builtins.None", "builtins.NoneType")
    assert defs[0]["module_path"] == ""


def test_infer_bare_return_is_none(sith):
    src = "def make():\n    return\nr = make()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    assert defs[0]["full_name"] in ("builtins.None", "builtins.NoneType")


def test_infer_conditional_assignment_union(sith):
    src = (
        "import sys\nclass A:\n    pass\nclass B:\n    pass\n"
        "if sys.argv:\n    v = A()\nelse:\n    v = B()\n<|>v\n"
    )
    defs = infer(sith, src)
    assert [(d["name"], d["type"], d["line"]) for d in defs] == [("A", "instance", 2), ("B", "instance", 4)]


def test_infer_instance_attribute(sith):
    src = (
        "class Engine:\n    pass\n"
        "class Car:\n    def __init__(self):\n        self.engine = Engine()\n"
        "car = Car()\ne = car.<|>engine\n"
    )
    defs = infer(sith, src)
    assert [(d["name"], d["type"], d["full_name"]) for d in defs] == [("Engine", "instance", "main.Engine")]


def test_infer_method_call_return(sith):
    src = CALC + "c = Calculator()\nr = c.add(1, 2)\n<|>r\n"
    defs = infer(sith, src, name="example.py")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_imported_function(sith):
    sith.write("helper.py", "\n\ndef hfn():\n    '''Help.'''\n    return 1\n")
    defs = infer(sith, "from helper import hfn\n\nhfn<|>()\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "helper.hfn"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (3, 4)
    assert d["docstring"] == "Help."


def test_infer_local_module(sith):
    sith.write("helper.py", "X = 1\n")
    defs = infer(sith, "import helper\n<|>helper\n")
    assert len(defs) == 1
    assert defs[0]["type"] == "module"
    assert defs[0]["name"] == "helper"
    assert defs[0]["module_path"] == "helper.py"


def test_infer_unresolved_is_empty(sith):
    assert infer(sith, "print(<|>undefined_zzq)\n") == []


# ---------------------------------------------------------------- dataclasses

DC_FORMS = [
    "from dataclasses import dataclass\n@dataclass\n",
    "import dataclasses\n@dataclasses.dataclass\n",
    "from dataclasses import dataclass as dc\n@dc\n",
    "import dataclasses as dcs\n@dcs.dataclass(frozen=True)\n",
    "from dataclasses import dataclass\n@dataclass(frozen=True)\n",
]


def _dc(prefix):
    return prefix + "class Point:\n    xx: int\n    yy: str = 'a'\n    def norm(self):\n        return 0\n"


def test_dataclass_field_completion(sith):
    for form in DC_FORMS:
        got = set(names(sith.complete(_dc(form) + "p = Point(1, 'b')\np.<|>\n")))
        assert {"xx", "yy", "norm"} <= got, (form, got)


def test_dataclass_field_infer(sith):
    for form in DC_FORMS:
        defs = infer(sith, _dc(form) + "p = Point(1, 'b')\np.<|>xx\n")
        assert [d["full_name"] for d in defs] == ["builtins.int"], form
        defs = infer(sith, _dc(form) + "p = Point(1, 'b')\np.<|>yy\n")
        assert [d["full_name"] for d in defs] == ["builtins.str"], form


# ---------------------------------------------------------------- narrowing & completion

UNION = (
    "import sys\n"
    "class A:\n    def a_meth(self):\n        pass\n"
    "class B:\n    def b_meth(self):\n        pass\n"
    "if sys.argv:\n    v = A()\nelse:\n    v = B()\n"
)


def test_completion_uses_inferred_instance(sith):
    got = set(names(sith.complete(CALC + "x = Calculator()\nx.<|>\n")))
    assert "add" in got


def test_completion_via_function_return(sith):
    src = CALC + "def mk():\n    return Calculator()\nx = mk()\nx.<|>\n"
    assert "add" in names(sith.complete(src))


def test_completion_union_includes_all(sith):
    got = set(names(sith.complete(UNION + "v.<|>\n")))
    assert {"a_meth", "b_meth"} <= got


def test_isinstance_narrowing_infer(sith):
    defs = infer(sith, UNION + "if isinstance(v, A):\n    <|>v\n")
    assert [(d["name"], d["type"]) for d in defs] == [("A", "instance")]


def test_isinstance_narrowing_completion(sith):
    got = set(names(sith.complete(UNION + "if isinstance(v, B):\n    v.<|>\n")))
    assert "b_meth" in got
    assert "a_meth" not in got


def test_isinstance_narrowing_param(sith):
    src = "class A:\n    def a_meth(self):\n        pass\ndef f(p):\n    if isinstance(p, A):\n        p.<|>\n"
    assert "a_meth" in names(sith.complete(src))


# ---------------------------------------------------------------- errors


def test_not_on_name_exits_1(sith):
    for cmd in ("infer", "goto"):
        r = nav_raw(sith, cmd, "x = 1\n<|>\ny = 2\n")
        assert r.returncode == 1, (cmd, r.stdout)
        r = nav_raw(sith, cmd, "a = 1\nb = a  <|>+  a\n")
        assert r.returncode == 1, (cmd, r.stdout)


def test_missing_file_exits_1(tmp_path):
    for cmd in ("infer", "goto"):
        r = run_sith(cmd, tmp_path / "nope.py", 1, 0)
        assert r.returncode == 1
        assert r.stderr.strip()


def test_output_is_single_json_line(sith):
    r = nav_raw(sith, "infer", "x = 1\n<|>x\n")
    assert r.returncode == 0
    out = r.stdout.decode()
    assert out.count("\n") == 1
    json.loads(out)
