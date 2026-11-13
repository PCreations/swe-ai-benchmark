import json
import keyword

from conftest import run_sith

KEYWORDS = set(keyword.kwlist)


def ok(res):
    assert res.returncode == 0, res.stderr
    return res


def non_keywords(res):
    return [c for c in res.completions if c["type"] != "keyword"]


# ---------------------------------------------------------------- output format


def test_output_is_compact_newline_terminated_json(complete):
    res = ok(complete("pri"))
    assert res.stdout.endswith("\n")
    assert res.stdout.count("\n") == 1
    obj = json.loads(res.stdout)
    assert list(obj.keys()) == ["completions"]
    assert res.stdout == json.dumps(obj, separators=(",", ":")) + "\n"
    for c in obj["completions"]:
        assert set(c.keys()) == {"name", "complete", "type", "description"}


def test_builtin_function_and_class(complete):
    res = ok(complete("pri"))
    p = res.get("print")
    assert p["complete"] == "nt"
    assert p["type"] == "function"
    assert p["description"] == "def print(...)"
    for n in res.names:
        assert n.lower().startswith("pri")
    # "property" does not match prefix "pri"; check it with prefix "pro".
    prop = ok(complete("pro")).get("property")
    assert prop["complete"] == "perty"
    assert prop["type"] == "class"
    assert prop["description"] == "class property"
    both = ok(complete("pr"))
    assert both.names.index("print") < both.names.index("property")


def test_zero_completions_exit_zero(complete):
    res = ok(complete("zzqqxxnotaname"))
    assert res.completions == []
    assert res.stdout == '{"completions":[]}\n'


# ---------------------------------------------------------------- name completion


MODULE_SRC = """\
import os
import json as js
def foo(a, b):
    pass
class Bar:
    pass
num = 1
text = "hi"
items = [1, 2]
mapping = {"a": 1}
inst = Bar()
unknown = foo(1, 2)

"""


def test_module_level_definitions_types_and_descriptions(complete):
    lines = MODULE_SRC.split("\n")
    res = ok(complete(MODULE_SRC, line=len(lines) - 1, col=0))
    assert res.get("os")["type"] == "module"
    assert res.get("os")["description"] == "module os"
    assert res.get("js")["type"] == "module"
    foo = res.get("foo")
    assert foo["type"] == "function"
    assert foo["description"] == "def foo(...)"
    assert foo["complete"] == "foo"
    bar = res.get("Bar")
    assert bar["type"] == "class"
    assert bar["description"] == "class Bar"
    assert res.get("num")["description"] == "instance of int"
    assert res.get("text")["description"] == "instance of str"
    assert res.get("items")["description"] == "instance of list"
    assert res.get("mapping")["description"] == "instance of dict"
    assert res.get("inst")["description"] == "instance of Bar"
    assert res.get("inst")["type"] == "instance"
    assert res.get("num")["type"] == "instance"
    # builtins and keywords are also present with empty prefix
    assert "len" in res.names
    assert "def" in res.names
    assert res.get("def")["type"] == "keyword"
    assert res.get("def")["description"] == "def"
    # no prefix: complete equals name
    for c in res.completions:
        assert c["complete"] == c["name"]


def test_names_defined_after_cursor_not_visible(complete):
    src = "early_name = 1\n\nlate_name = 2\ndef late_func():\n    pass\n"
    res = ok(complete(src, line=2, col=0))
    assert "early_name" in res.names
    assert "late_name" not in res.names
    assert "late_func" not in res.names


def test_def_visible_from_its_line(complete):
    src = "def recurse(n):\n    return rec\n"
    res = ok(complete(src, line=2, col=14))
    assert "recurse" in res.names


def test_function_locals_and_params(complete):
    src = (
        "glob_value = 1\n"
        "def func(param_one, param_two=3):\n"
        "    local_value = 2\n"
        "    \n"
        "    later_local = 4\n"
        "def other():\n"
        "    other_local = 5\n"
    )
    res = ok(complete(src, line=4, col=4))
    assert "local_value" in res.names
    assert "glob_value" in res.names
    assert "func" in res.names
    assert res.get("param_one")["type"] == "param"
    assert res.get("param_two")["type"] == "param"
    assert "later_local" not in res.names
    assert "other_local" not in res.names


def test_function_locals_not_visible_at_module_level(complete):
    src = "def func(param_x):\n    inner_value = 1\n\n"
    res = ok(complete(src, line=3, col=0))
    assert "func" in res.names
    assert "inner_value" not in res.names
    assert "param_x" not in res.names


def test_enclosing_scope_names_visible_in_nested_function(complete):
    src = (
        "def outer(outer_arg):\n"
        "    outer_local = 1\n"
        "    def inner():\n"
        "        inner_local = 2\n"
        "        \n"
    )
    res = ok(complete(src, line=5, col=8))
    assert "inner_local" in res.names
    assert "outer_local" in res.names
    assert "outer_arg" in res.names
    assert "inner" in res.names
    assert "outer" in res.names


def test_prefix_is_case_insensitive_and_complete_strips_by_count(complete):
    src = "BarClass = 1\nbar_value = 2\nbaz = 3\nother = 4\nBA"
    res = ok(complete(src))
    assert "BarClass" in res.names
    assert "bar_value" in res.names
    assert "baz" in res.names
    assert "other" not in res.names
    assert res.get("bar_value")["complete"] == "r_value"
    assert res.get("BarClass")["complete"] == "rClass"
    for n in res.names:
        assert n.lower().startswith("ba")


def test_prefix_determined_by_cursor_column(complete):
    src = "printer_value = 1\nprintx\n"
    # cursor after "pri" in "printx"
    res = ok(complete(src, line=2, col=3))
    assert "print" in res.names
    assert "printer_value" in res.names
    assert "property" not in res.names
    assert res.get("print")["complete"] == "nt"


def test_prefix_inside_expression(complete):
    src = "my_variable = 1\nresult = len(my_v"
    res = ok(complete(src))
    assert res.names == ["my_variable"]
    assert res.get("my_variable")["complete"] == "ariable"


def test_fuzzy_matching(complete):
    src = "process_items = 1\npit"
    plain = ok(complete(src))
    assert "process_items" not in plain.names
    fuzzy = ok(complete(src, fuzzy=True))
    assert "process_items" in fuzzy.names


def test_fuzzy_is_case_insensitive_and_ordered(complete):
    src = "MyLongName = 1\nnml"
    res = ok(complete(src, fuzzy=True))
    assert "MyLongName" not in res.names  # order matters: n,m,l not in order
    res2 = ok(complete("MyLongName = 1\nmln", fuzzy=True))
    assert "MyLongName" in res2.names


# ---------------------------------------------------------------- keywords


def test_keyword_completion(complete):
    res = ok(complete("whi"))
    kw = res.get("while")
    assert kw == {"name": "while", "complete": "le", "type": "keyword", "description": "while"}


def test_keywords_sorted_after_names(complete):
    src = "if_value = 1\nimport_me = 2\ni"
    res = ok(complete(src))
    types = [c["type"] for c in res.completions]
    assert "keyword" in types
    first_kw = types.index("keyword")
    assert all(t == "keyword" for t in types[first_kw:])
    kws = [c["name"] for c in res.completions[first_kw:]]
    assert kws == sorted(kws, key=str.lower)
    assert set(kws) == {k for k in KEYWORDS if k.lower().startswith("i")}
    assert "if_value" in res.names[:first_kw]
    assert "isinstance" in res.names[:first_kw]


def _group(name):
    if name.startswith("__") and name.endswith("__"):
        return 2
    if name.startswith("_"):
        return 1
    return 0


def test_ordering_public_private_dunder(complete):
    src = (
        "zeta = 1\n"
        "Alpha = 2\n"
        "beta = 3\n"
        "_private_b = 4\n"
        "_Private_a = 5\n"
        "__custom__ = 6\n"
        "\n"
    )
    res = ok(complete(src, line=7, col=0))
    names = [c["name"] for c in non_keywords(res)]
    groups = [_group(n) for n in names]
    assert groups == sorted(groups)
    for g in (0, 1, 2):
        sub = [n for n in names if _group(n) == g]
        assert sub == sorted(sub, key=str.lower)
    assert names.index("Alpha") < names.index("beta") < names.index("zeta")
    assert names.index("zeta") < names.index("_Private_a") < names.index("_private_b")
    assert names.index("_private_b") < names.index("__custom__")


# ---------------------------------------------------------------- attributes


def test_module_attribute_completion(complete):
    res = ok(complete("import json\njson.du"))
    assert "dumps" in res.names
    assert "dump" in res.names
    assert res.get("dumps")["complete"] == "mps"
    assert res.get("dumps")["type"] == "function"
    for n in res.names:
        assert n.lower().startswith("du")


def test_module_attribute_only_public_no_keywords(complete):
    res = ok(complete("import os\nos."))
    assert "path" in res.names
    assert "getcwd" in res.names
    assert all(not n.startswith("_") for n in res.names)
    assert all(c["type"] != "keyword" for c in res.completions)
    for c in res.completions:
        assert c["complete"] == c["name"]


def test_aliased_module_attribute(complete):
    res = ok(complete("import json as j\nj.lo"))
    assert "loads" in res.names
    assert "load" in res.names


def test_local_module_attribute(complete):
    helper = "def helper_func():\n    pass\nclass HelperClass:\n    pass\n_secret = 1\n"
    res = ok(complete("import helpermod\nhelpermod.", extra={"helpermod.py": helper}))
    assert res.get("helper_func")["type"] == "function"
    assert res.get("HelperClass")["type"] == "class"
    assert "_secret" not in res.names


CLASS_SRC = """\
class Base:
    base_attr = 1
    def base_method(self):
        pass

class Child(Base):
    child_attr = "x"
    def __init__(self):
        self.inst_attr = 5
    def child_method(self, x):
        return x

"""


def test_class_attribute_completion_includes_inherited(complete):
    res = ok(complete(CLASS_SRC + "Child."))
    for n in ("base_attr", "base_method", "child_attr", "child_method"):
        assert n in res.names
    assert res.get("child_method")["type"] == "function"
    assert res.get("child_method")["description"] == "def child_method(...)"
    assert all(c["type"] != "keyword" for c in res.completions)


def test_instance_attribute_completion(complete):
    res = ok(complete(CLASS_SRC + "obj = Child()\nobj."))
    for n in ("base_attr", "base_method", "child_attr", "child_method", "inst_attr"):
        assert n in res.names
    assert all(c["type"] != "keyword" for c in res.completions)


def test_instance_attribute_with_prefix(complete):
    res = ok(complete(CLASS_SRC + "obj = Child()\nobj.ch"))
    names = res.names
    assert "child_attr" in names
    assert "child_method" in names
    assert "base_attr" not in names
    assert "inst_attr" not in names
    assert names.index("child_attr") < names.index("child_method")
    assert res.get("child_method")["complete"] == "ild_method"


def test_attribute_ordering_groups(complete):
    src = (
        "class K:\n"
        "    def zed(self): pass\n"
        "    def Abc(self): pass\n"
        "    def _hidden(self): pass\n"
        "    def __init__(self): pass\n"
        "K."
    )
    res = ok(complete(src))
    names = res.names
    groups = [_group(n) for n in names]
    assert groups == sorted(groups)
    assert names.index("Abc") < names.index("zed") < names.index("_hidden") < names.index("__init__")


def test_string_literal_attributes(complete):
    res = ok(complete('"abc".up'))
    assert res.names == ["upper"]
    assert res.get("upper")["complete"] == "per"


def test_list_dict_set_literal_attributes(complete):
    assert "append" in ok(complete("[1, 2].app")).names
    assert "keys" in ok(complete("{'a': 1}.ke")).names
    assert "add" in ok(complete("{1, 2}.ad")).names


def test_variable_bound_to_literal_attributes(complete):
    res = ok(complete("s = 'text'\ns.st"))
    assert "startswith" in res.names
    assert "strip" in res.names
    assert "append" not in res.names
    res = ok(complete("lst = []\nlst."))
    assert "append" in res.names
    assert "upper" not in res.names


def test_attribute_case_insensitive_prefix(complete):
    res = ok(complete('"abc".UP'))
    assert "upper" in res.names
    assert res.get("upper")["complete"] == "per"


def test_attribute_fuzzy(complete):
    res = ok(complete('"abc".sth', fuzzy=True))
    assert "startswith" in res.names
    plain = ok(complete('"abc".sth'))
    assert "startswith" not in plain.names


# ---------------------------------------------------------------- imports


def test_from_import_types(complete):
    src = (
        "from json import dumps\n"
        "from collections import OrderedDict\n"
        "from os import path\n"
        "\n"
    )
    res = ok(complete(src, line=4, col=0))
    assert res.get("dumps")["type"] == "function"
    assert res.get("OrderedDict")["type"] == "class"
    assert res.get("path")["type"] == "module"


def test_star_import_installed_module(complete):
    res = ok(complete("from json import *\ndum"))
    assert "dumps" in res.names
    assert "dump" in res.names


def test_star_import_local_module(complete):
    helper = "def helper_func():\n    pass\nclass HelperClass:\n    pass\nhelper_const = 1\n_helper_private = 2\n"
    res = ok(complete("from helpers import *\nhelper", extra={"helpers.py": helper}))
    assert "helper_func" in res.names
    assert "HelperClass" in res.names
    assert "helper_const" in res.names
    res2 = ok(complete("from helpers import *\n_helper", extra={"helpers.py": helper}))
    assert "_helper_private" not in res2.names


def test_from_local_module_import_type(complete):
    helper = "def helper_func():\n    pass\nclass HelperClass:\n    pass\n"
    res = ok(complete("from helpers2 import helper_func, HelperClass\nHel",
                      extra={"helpers2.py": helper}))
    assert res.get("HelperClass")["type"] == "class"
    assert res.get("helper_func")["type"] == "function"


# ---------------------------------------------------------------- syntax errors


def test_syntax_error_tolerated(complete):
    src = "def good_func():\n    pass\ngood_var = 1\nbroken = (\n\ngoo"
    res = ok(complete(src))
    assert "good_func" in res.names
    assert "good_var" in res.names


def test_syntax_error_after_cursor_tolerated(complete):
    src = "alpha_one = 1\nalp\ndef broken(:\n"
    res = ok(complete(src, line=2, col=3))
    assert "alpha_one" in res.names


# ---------------------------------------------------------------- errors


def test_missing_file(tmp_path):
    res = run_sith(["complete", tmp_path / "nope.py", 1, 0], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_directory_is_error(tmp_path):
    d = tmp_path / "dir.py"
    d.mkdir()
    res = run_sith(["complete", d, 1, 0], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_invalid_utf8(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe'\n")
    res = run_sith(["complete", p, 1, 0], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_line_out_of_range(tmp_path):
    p = tmp_path / "f.py"
    p.write_text("x = 1\ny = 2\n", encoding="utf-8")
    res = run_sith(["complete", p, 50, 0], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_line_zero_out_of_range(tmp_path):
    p = tmp_path / "f.py"
    p.write_text("x = 1\n", encoding="utf-8")
    res = run_sith(["complete", p, 0, 0], tmp_path)
    assert res.returncode == 1


def test_column_out_of_range(tmp_path):
    p = tmp_path / "f.py"
    p.write_text("x = 1\ny = 2\n", encoding="utf-8")
    res = run_sith(["complete", p, 1, 6], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_column_at_end_of_line_is_valid(tmp_path):
    p = tmp_path / "f.py"
    p.write_text("x = 1\nle\n", encoding="utf-8")
    res = run_sith(["complete", p, 2, 2], tmp_path)
    assert res.returncode == 0, res.stderr
    assert "len" in res.names
