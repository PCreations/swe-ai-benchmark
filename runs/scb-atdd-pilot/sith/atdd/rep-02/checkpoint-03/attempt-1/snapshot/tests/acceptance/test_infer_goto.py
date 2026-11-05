import json

from conftest import by_name, goto, infer, names, nav_raw, run_sith

FIELDS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}

CALC = (
    "class Calculator:\n"            # 1
    "    \"\"\"Simple calculator.\"\"\"\n"  # 2
    "    def add(self, a, b):\n"     # 3
    "        return a + b\n"         # 4
    "    def sub(self, a, b):\n"     # 5
    "        return a - b\n"         # 6
    "\n"                             # 7
    "class Other:\n"                 # 8
    "    def other_only(self):\n"    # 9
    "        pass\n"                 # 10
    "\n"                             # 11
)


def builtin(defs, name):
    full = "builtins." + name
    m = [d for d in defs if d["full_name"] == full]
    assert m, f"{full} not in {[d['full_name'] for d in defs]}"
    d = m[0]
    assert d["type"] == "instance"
    assert d["module_path"] == ""
    assert d["line"] == 0 and d["column"] == 0
    return d


def is_calc_instance(d):
    assert d["name"] == "Calculator"
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Calculator"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 6


# ---------------------------------------------------------------- output format


def test_output_format_compact_json(sith):
    res = nav_raw(sith, "infer", CALC + "c = Calculator()\n<|>c\n")
    assert res.returncode == 0, res.stderr
    assert res.stdout.endswith("\n")
    body = res.stdout[:-1]
    assert "\n" not in body
    data = json.loads(body)
    assert list(data.keys()) == ["definitions"]
    assert body == json.dumps(data, separators=(",", ":")) or body == json.dumps(
        data, separators=(",", ":"), ensure_ascii=False
    )
    assert len(data["definitions"]) == 1
    for d in data["definitions"]:
        assert set(d.keys()) == FIELDS
        assert isinstance(d["line"], int) and isinstance(d["column"], int)


def test_goto_output_fields(sith):
    defs = goto(sith, CALC + "<|>Calculator\n")
    assert len(defs) == 1
    assert set(defs[0].keys()) == FIELDS


# ---------------------------------------------------------------- errors


def test_infer_not_on_name_exits_1(sith):
    res = nav_raw(sith, "infer", "x = 1\n<|>\ny = 2\n")
    assert res.returncode == 1


def test_goto_not_on_name_exits_1(sith):
    res = nav_raw(sith, "goto", "x = 1\n<|>\ny = 2\n")
    assert res.returncode == 1


def test_goto_on_operator_exits_1(sith):
    res = nav_raw(sith, "goto", "x  <|>=  1\n")
    assert res.returncode == 1


def test_infer_unresolved_name_empty(sith):
    assert infer(sith, "<|>undefined_thing_xyz\n") == []


def test_goto_unresolved_name_empty(sith):
    assert goto(sith, "<|>undefined_thing_xyz\n") == []


def test_infer_missing_file_exits_1(tmp_path):
    res = run_sith("infer", tmp_path / "nope.py", 1, 0)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_goto_missing_file_exits_1(tmp_path):
    res = run_sith("goto", tmp_path / "nope.py", 1, 0)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_goto_line_out_of_range_exits_1(sith):
    p = sith.write("m.py", "a = 1\n")
    res = run_sith("goto", p, 10, 0)
    assert res.returncode == 1


def test_complete_still_works(sith):
    comps = sith.complete("value = 1\nval<|>\n")
    assert "value" in names(comps)


# ---------------------------------------------------------------- goto


def test_goto_class(sith):
    defs = goto(sith, CALC + "<|>Calculator\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Calculator"
    assert d["type"] == "class"
    assert d["full_name"] == "main.Calculator"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 6
    assert d["description"] == "class Calculator"
    assert d["docstring"] == "Simple calculator."


def test_goto_cursor_in_middle_of_name(sith):
    defs = goto(sith, CALC + "Calc<|>ulator\n")
    assert [(d["line"], d["column"]) for d in defs] == [(1, 6)]


def test_goto_function(sith):
    src = "x = 0\n\ndef   add(a, b):\n    return a + b\n\n<|>add(1, 2)\n"
    defs = goto(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "add"
    assert d["type"] == "function"
    assert d["full_name"] == "main.add"
    assert d["line"] == 3
    assert d["column"] == 6
    assert d["description"] == "def add(a, b)"
    assert d["docstring"] == ""


def test_goto_function_docstring(sith):
    src = 'def helper():\n    """Help me."""\n    return 1\n\n<|>helper()\n'
    defs = goto(sith, src)
    assert defs[0]["docstring"] == "Help me."


def test_goto_variable_assignment(sith):
    src = "first = 1\nvalue = first\nprint(<|>value)\n"
    defs = goto(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "value"
    assert d["type"] == "statement"
    assert d["full_name"] == "main.value"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (2, 0)


def test_goto_does_not_follow_assignment_chain(sith):
    src = CALC + "a = Calculator()\nb = a\n<|>b\n"
    defs = goto(sith, src)
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("b", 13, 0)]


def test_goto_conditional_assignments_sorted(sith):
    src = "import sys\nif sys.argv:\n    v = 1\nelse:\n    v = 'x'\n<|>v\n"
    defs = goto(sith, src)
    assert [(d["line"], d["column"]) for d in defs] == [(3, 4), (5, 4)]
    assert all(d["module_path"] == "main.py" for d in defs)


def test_goto_param(sith):
    src = "def f(alpha, beta):\n    return <|>beta\n"
    defs = goto(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "beta"
    assert d["type"] == "param"
    assert (d["line"], d["column"]) == (1, 13)


def test_goto_method_via_attribute(sith):
    src = CALC + "c = Calculator()\nc.<|>sub(1, 2)\n"
    defs = goto(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "sub"
    assert d["type"] == "function"
    assert d["full_name"] == "main.Calculator.sub"
    assert (d["line"], d["column"]) == (5, 8)


def test_goto_import_binding(sith):
    sith.write("helper.py", "class Thing:\n    pass\n")
    src = "x = 1\nfrom helper import Thing\n<|>Thing\n"
    defs = goto(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Thing"
    # goto reports where the name was bound: the import line in main.py,
    # or the definition it binds to in helper.py.
    assert (d["module_path"], d["line"]) in {("main.py", 2), ("helper.py", 1)}


# ---------------------------------------------------------------- infer: literals


def test_infer_int_literal(sith):
    defs = infer(sith, "x = 42\n<|>x\n")
    assert len(defs) == 1
    d = builtin(defs, "int")
    assert d["name"] == "int"


def test_infer_str_literal(sith):
    defs = infer(sith, "s = 'hello'\n<|>s\n")
    assert len(defs) == 1
    builtin(defs, "str")


def test_infer_list_and_dict_literals(sith):
    assert builtin(infer(sith, "l = [1, 2]\n<|>l\n"), "list")
    assert builtin(infer(sith, "d = {'a': 1}\n<|>d\n"), "dict")


def test_infer_none_literal(sith):
    defs = infer(sith, "n = None\n<|>n\n")
    assert len(defs) == 1
    assert defs[0]["full_name"] in ("builtins.None", "builtins.NoneType")
    assert defs[0]["module_path"] == ""
    assert defs[0]["line"] == 0 and defs[0]["column"] == 0


# ---------------------------------------------------------------- infer: assignments/classes


def test_infer_class_instantiation(sith):
    defs = infer(sith, CALC + "c = Calculator()\n<|>c\n")
    assert len(defs) == 1
    is_calc_instance(defs[0])
    assert defs[0]["description"] == "instance of Calculator"


def test_infer_assignment_chain(sith):
    defs = infer(sith, CALC + "a = Calculator()\nb = a\nc = b\n<|>c\n")
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_infer_chain_through_literal(sith):
    defs = infer(sith, "a = 'x'\nb = a\n<|>b\n")
    assert len(defs) == 1
    builtin(defs, "str")


def test_infer_class_name_is_class(sith):
    defs = infer(sith, CALC + "<|>Calculator\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "class"
    assert d["full_name"] == "main.Calculator"
    assert (d["line"], d["column"]) == (1, 6)


def test_infer_function_name_is_function(sith):
    src = "def add(a, b):\n    return a + b\n\n<|>add\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["name"] == "add"
    assert d["full_name"] == "main.add"
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def add(a, b)"


def test_infer_module_path_and_full_name_cross_file(sith):
    sith.write("helper.py", "\n\nclass Thing:\n    \"\"\"A thing.\"\"\"\n")
    defs = infer(sith, "from helper import Thing\nt = Thing()\n<|>t\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Thing"
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.Thing"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (3, 6)


def test_infer_local_module(sith):
    sith.write("helper.py", "X = 1\n")
    defs = infer(sith, "import helper\n<|>helper\n")
    assert len(defs) == 1
    assert defs[0]["type"] == "module"
    assert defs[0]["name"] == "helper"
    assert defs[0]["module_path"] == "helper.py"


def test_infer_conditional_union(sith):
    src = "import sys\nif sys.argv:\n    v = 1\nelse:\n    v = 'x'\n<|>v\n"
    defs = infer(sith, src)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


def test_infer_union_sorted_by_location(sith):
    src = CALC + "import sys\nif sys.argv:\n    v = Other()\nelse:\n    v = Calculator()\n<|>v\n"
    defs = infer(sith, src)
    assert [d["full_name"] for d in defs] == ["main.Calculator", "main.Other"]
    assert all(d["type"] == "instance" for d in defs)


# ---------------------------------------------------------------- infer: functions


def test_infer_function_return(sith):
    src = CALC + "def make():\n    return Calculator()\n\nr = make()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_infer_call_expression_directly(sith):
    src = "def num():\n    return 3\n\nr = num()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    builtin(defs, "int")


def test_infer_multiple_return_types(sith):
    src = (
        "def g(flag):\n"
        "    if flag:\n"
        "        return 1\n"
        "    return 'text'\n"
        "\n"
        "r = g(True)\n"
        "<|>r\n"
    )
    defs = infer(sith, src)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


def test_infer_no_return_is_none(sith):
    src = "def nothing():\n    x = 1\n\nr = nothing()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    assert defs[0]["full_name"] in ("builtins.None", "builtins.NoneType")
    assert defs[0]["type"] == "instance"
    assert defs[0]["module_path"] == ""


def test_infer_bare_return_is_none(sith):
    src = "def nothing():\n    return\n\nr = nothing()\n<|>r\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    assert defs[0]["full_name"] in ("builtins.None", "builtins.NoneType")


def test_infer_method_return_via_instance(sith):
    src = (
        CALC
        + "class Factory:\n"
        "    def build(self):\n"
        "        return Calculator()\n"
        "\n"
        "f = Factory()\n"
        "r = f.build()\n"
        "<|>r\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_infer_method_attribute_is_function(sith):
    src = CALC + "c = Calculator()\nc.<|>add\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "main.Calculator.add"
    assert (d["line"], d["column"]) == (3, 8)
    assert d["description"].startswith("def add(")


# ---------------------------------------------------------------- infer: attributes


def test_infer_instance_attribute_from_init(sith):
    src = (
        CALC
        + "class Holder:\n"
        "    def __init__(self):\n"
        "        self.calc = Calculator()\n"
        "        self.count = 0\n"
        "\n"
        "h = Holder()\n"
        "h.<|>calc\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_infer_instance_attribute_literal(sith):
    src = (
        "class Holder:\n"
        "    def __init__(self):\n"
        "        self.count = 0\n"
        "\n"
        "h = Holder()\n"
        "h.<|>count\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    builtin(defs, "int")


def test_infer_attribute_then_assign(sith):
    src = (
        CALC
        + "class Holder:\n"
        "    def __init__(self):\n"
        "        self.calc = Calculator()\n"
        "\n"
        "x = Holder().calc\n"
        "<|>x\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


# ---------------------------------------------------------------- completion via inference


def test_complete_instance_attributes(sith):
    comps = sith.complete(CALC + "x = Calculator()\nx.<|>\n")
    got = names(comps)
    assert "add" in got and "sub" in got
    assert "other_only" not in got
    assert by_name(comps, "add")["type"] == "function"


def test_complete_instance_attributes_via_chain_and_return(sith):
    src = CALC + "def make():\n    return Calculator()\n\na = make()\nb = a\nb.<|>\n"
    got = names(sith.complete(src))
    assert "add" in got and "sub" in got


def test_complete_includes_init_attributes(sith):
    src = (
        "class Holder:\n"
        "    def __init__(self):\n"
        "        self.count = 0\n"
        "    def meth(self):\n"
        "        pass\n"
        "\n"
        "h = Holder()\n"
        "h.<|>\n"
    )
    got = names(sith.complete(src))
    assert "count" in got and "meth" in got


def test_complete_union_includes_all_types(sith):
    src = CALC + "import sys\nif sys.argv:\n    v = Calculator()\nelse:\n    v = Other()\nv.<|>\n"
    got = names(sith.complete(src))
    assert "add" in got
    assert "other_only" in got


def test_complete_nested_attribute(sith):
    src = (
        CALC
        + "class Holder:\n"
        "    def __init__(self):\n"
        "        self.calc = Calculator()\n"
        "\n"
        "h = Holder()\n"
        "h.calc.<|>\n"
    )
    got = names(sith.complete(src))
    assert "add" in got and "sub" in got


# ---------------------------------------------------------------- dataclasses

DC_BODY = (
    "class Point:\n"
    "    x: int\n"
    "    label: str = 'p'\n"
    "    def norm(self):\n"
    "        return 0\n"
    "\n"
    "p = Point(1)\n"
)


def test_dataclass_fields_completion_from_import(sith):
    src = "from dataclasses import dataclass\n\n@dataclass\n" + DC_BODY + "p.<|>\n"
    got = names(sith.complete(src))
    assert {"x", "label", "norm"} <= set(got)


def test_dataclass_module_form(sith):
    src = "import dataclasses\n\n@dataclasses.dataclass\n" + DC_BODY + "p.<|>\n"
    got = names(sith.complete(src))
    assert {"x", "label"} <= set(got)


def test_dataclass_aliased_frozen(sith):
    src = "from dataclasses import dataclass as dc\n\n@dc(frozen=True)\n" + DC_BODY + "p.<|>\n"
    got = names(sith.complete(src))
    assert {"x", "label"} <= set(got)


def test_dataclass_aliased_module(sith):
    src = "import dataclasses as dcs\n\n@dcs.dataclass(frozen=True)\n" + DC_BODY + "p.<|>\n"
    got = names(sith.complete(src))
    assert {"x", "label"} <= set(got)


def test_dataclass_field_infer(sith):
    src = "from dataclasses import dataclass\n\n@dataclass\n" + DC_BODY + "p.<|>x\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    builtin(defs, "int")


def test_dataclass_field_infer_str(sith):
    src = "from dataclasses import dataclass\n\n@dataclass(frozen=True)\n" + DC_BODY + "p.<|>label\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    builtin(defs, "str")


def test_dataclass_field_class_type(sith):
    src = (
        CALC
        + "from dataclasses import dataclass\n"
        "@dataclass\n"
        "class Box:\n"
        "    calc: Calculator\n"
        "\n"
        "b = Box(Calculator())\n"
        "b.calc.<|>\n"
    )
    got = names(sith.complete(src))
    assert "add" in got and "sub" in got


def test_dataclass_instance_infer(sith):
    src = "from dataclasses import dataclass\n\n@dataclass\n" + DC_BODY + "<|>p\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    assert defs[0]["type"] == "instance"
    assert defs[0]["full_name"] == "main.Point"
    assert defs[0]["line"] == 4


# ---------------------------------------------------------------- narrowing


def test_isinstance_narrowing_infer(sith):
    src = (
        CALC
        + "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = Other()\n"
        "if isinstance(v, Calculator):\n"
        "    print(<|>v)\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_isinstance_narrowing_completion(sith):
    src = (
        CALC
        + "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = Other()\n"
        "if isinstance(v, Other):\n"
        "    v.<|>\n"
    )
    got = names(sith.complete(src))
    assert "other_only" in got
    assert "add" not in got


def test_isinstance_narrowing_param_completion(sith):
    src = CALC + "def use(obj):\n    if isinstance(obj, Calculator):\n        obj.<|>\n"
    got = names(sith.complete(src))
    assert "add" in got and "sub" in got


def test_isinstance_narrowing_param_infer(sith):
    src = CALC + "def use(obj):\n    if isinstance(obj, Calculator):\n        return <|>obj\n"
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_is_not_none_narrowing(sith):
    src = (
        CALC
        + "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = None\n"
        "if v is not None:\n"
        "    print(<|>v)\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    is_calc_instance(defs[0])


def test_is_none_narrowing(sith):
    src = (
        CALC
        + "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = None\n"
        "if v is None:\n"
        "    print(<|>v)\n"
    )
    defs = infer(sith, src)
    assert len(defs) == 1
    assert defs[0]["full_name"] in ("builtins.None", "builtins.NoneType")


def test_without_narrowing_union_both(sith):
    src = (
        CALC
        + "import sys\n"
        "if sys.argv:\n"
        "    v = Calculator()\n"
        "else:\n"
        "    v = None\n"
        "print(<|>v)\n"
    )
    defs = infer(sith, src)
    fulls = sorted(d["full_name"] for d in defs)
    assert len(fulls) == 2
    assert "main.Calculator" in fulls
    assert fulls[0] in ("builtins.None", "builtins.NoneType")


# ---------------------------------------------------------------- subdirectory project root


def test_module_path_relative_to_file_dir(sith, tmp_path):
    sub = tmp_path / "pkgdir"
    sub.mkdir()
    (sub / "lib.py").write_text("class Gadget:\n    pass\n")
    (sub / "app.py").write_text("from lib import Gadget\ng = Gadget()\ng\n")
    res = run_sith("infer", sub / "app.py", 3, 0, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    defs = json.loads(res.stdout)["definitions"]
    assert len(defs) == 1
    assert defs[0]["module_path"] == "lib.py"
    assert defs[0]["full_name"] == "lib.Gadget"
