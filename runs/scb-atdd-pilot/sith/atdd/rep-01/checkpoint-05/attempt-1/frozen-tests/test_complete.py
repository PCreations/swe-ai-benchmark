import json

import pytest

from conftest import by_name, names, run_sith


# ---------------------------------------------------------------- output format

def test_output_is_compact_json_newline_terminated(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("value_one = 1\nvalue_\n", encoding="utf-8")
    proc = run_sith("complete", p, 2, 6)
    assert proc.returncode == 0
    out = proc.stdout.decode("utf-8")
    assert out.endswith("\n")
    data = json.loads(out)
    assert out == json.dumps(data, separators=(",", ":")) + "\n"
    assert list(data.keys()) == ["completions"]
    comp = data["completions"]
    assert names(comp) == ["value_one"]
    assert set(comp[0].keys()) == {"name", "complete", "type", "description"}
    assert comp[0]["complete"] == "one"


def test_zero_completions_exit_zero(complete):
    assert complete("x = 1\nqqzzxxnotaname<|>\n") == []


# ---------------------------------------------------------------- errors

def test_missing_file(tmp_path):
    proc = run_sith("complete", tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()
    assert proc.stdout.strip() == b""


def test_directory_is_not_regular_file(tmp_path):
    proc = run_sith("complete", tmp_path, 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_non_utf8_file(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe\xfa'\n")
    proc = run_sith("complete", p, 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_line_out_of_range(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("x = 1\ny = 2\n", encoding="utf-8")
    proc = run_sith("complete", p, 50, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_column_out_of_range(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("abc = 1\nab\n", encoding="utf-8")
    proc = run_sith("complete", p, 2, 10)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_column_at_end_of_line_is_valid(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("abc_name = 1\nabc_\n", encoding="utf-8")
    proc = run_sith("complete", p, 2, 4)
    assert proc.returncode == 0
    assert names(json.loads(proc.stdout)["completions"]) == ["abc_name"]


def test_syntax_error_is_tolerated(complete):
    src = "good_value = 1\ndef broken(:\n    pass\ngood_<|>\n"
    assert "good_value" in names(complete(src))


# ---------------------------------------------------------------- name completion

def test_builtin_function_with_prefix(complete):
    comps = complete("pri<|>")
    assert comps == [
        {"name": "print", "complete": "nt", "type": "function", "description": "def print(...)"},
    ]


def test_builtin_class_with_prefix(complete):
    comps = complete("prop<|>")
    assert comps == [
        {"name": "property", "complete": "erty", "type": "class", "description": "class property"},
    ]


def test_spec_example_print_and_property_order(complete):
    comps = complete("p<|>")
    n = names(comps)
    assert n.index("print") < n.index("property")
    assert by_name(comps, "print")["complete"] == "rint"
    assert by_name(comps, "property")["complete"] == "roperty"


def test_prefix_is_case_insensitive_and_complete_by_char_count(complete):
    comps = complete("MyVariable = 1\nmyv<|>\n")
    assert names(comps) == ["MyVariable"]
    assert comps[0]["complete"] == "ariable"


def test_global_names_defined_before_cursor(complete):
    src = (
        "import os\n"
        "gl_value = 1\n"
        "def gl_func():\n    pass\n"
        "class GlClass:\n    pass\n"
        "gl<|>\n"
        "gl_later = 2\n"
    )
    comps = complete(src)
    assert names(comps) == ["gl_func", "gl_value", "GlClass", "globals", "global"]
    assert comps[-1]["type"] == "keyword"
    assert "gl_later" not in names(comps)


def test_name_defined_after_cursor_not_visible(complete):
    comps = complete("early_name = 1\nla<|>\nlate_name = 2\n")
    assert "late_name" not in names(comps)
    assert names(comps) == ["lambda"]


def test_types_and_descriptions(complete):
    src = (
        "import os\n"
        "def tfunc(a, b):\n    pass\n"
        "class TClass:\n    pass\n"
        "t_int = 1\n"
        "t_str = 'x'\n"
        "t_list = [1, 2]\n"
        "t_dict = {}\n"
        "t_obj = TClass()\n"
        "t_unknown = mystery_call()\n"
        "<|>\n"
    )
    comps = complete(src)
    os_ = by_name(comps, "os")
    assert os_["type"] == "module" and os_["description"] == "module os"
    f = by_name(comps, "tfunc")
    assert f["type"] == "function" and f["description"].startswith("def tfunc(")
    c = by_name(comps, "TClass")
    assert c["type"] == "class" and c["description"] == "class TClass"
    assert by_name(comps, "t_int")["description"] == "instance of int"
    assert by_name(comps, "t_str")["description"] == "instance of str"
    assert by_name(comps, "t_list")["description"] == "instance of list"
    assert by_name(comps, "t_dict")["description"] == "instance of dict"
    assert by_name(comps, "t_obj")["description"] == "instance of TClass"
    assert by_name(comps, "t_unknown")["description"] == "statement"
    # no prefix -> complete equals name
    for comp in comps:
        assert comp["complete"] == comp["name"]


def test_builtin_class_and_function(complete):
    comps = complete("<|>")
    assert by_name(comps, "int")["type"] == "class"
    assert by_name(comps, "int")["description"] == "class int"
    assert by_name(comps, "len")["type"] == "function"
    assert by_name(comps, "len")["description"] == "def len(...)"


def test_imported_name_types(complete):
    src = (
        "from collections import OrderedDict\n"
        "from os.path import join\n"
        "from os import path\n"
        "from nonexistent_module_qqq import thingamajig\n"
        "<|>\n"
    )
    comps = complete(src)
    assert by_name(comps, "OrderedDict")["type"] == "class"
    assert by_name(comps, "join")["type"] == "function"
    assert by_name(comps, "path")["type"] == "module"
    assert by_name(comps, "thingamajig")["type"] == "statement"


def test_local_scope_and_params(complete):
    src = (
        "def func(alpha_param, beta):\n"
        "    alpha_local = 1\n"
        "    alp<|>\n"
    )
    comps = complete(src)
    assert names(comps) == ["alpha_local", "alpha_param"]
    assert by_name(comps, "alpha_param")["type"] == "param"


def test_enclosing_scope(complete):
    src = (
        "def outer():\n"
        "    outer_var = 1\n"
        "    def inner():\n"
        "        inner_var = 2\n"
        "        outer_<|>\n"
    )
    assert names(complete(src)) == ["outer_var"]


def test_local_names_not_visible_at_module_level(complete):
    src = (
        "def func():\n"
        "    hidden_local_xyz = 1\n"
        "\n"
        "hidden_local_<|>\n"
    )
    assert complete(src) == []


def test_other_function_locals_not_visible(complete):
    src = (
        "def f1():\n"
        "    zq_one = 1\n"
        "def f2():\n"
        "    zq_two = 2\n"
        "    zq_<|>\n"
    )
    assert names(complete(src)) == ["zq_two"]


# ---------------------------------------------------------------- keywords

def test_keyword_completion(complete):
    comps = complete("wh<|>")
    assert comps == [{"name": "while", "complete": "ile", "type": "keyword", "description": "while"}]


def test_keywords_sorted_after_names(complete):
    comps = complete("cl<|>")
    assert names(comps) == ["classmethod", "class"]
    assert comps[1]["type"] == "keyword"


def test_empty_prefix_includes_names_and_keywords(complete):
    comps = complete("my_thing = 1\n<|>\n")
    n = names(comps)
    for expected in ["my_thing", "print", "len", "if", "for", "def", "return", "import"]:
        assert expected in n
    kw_idx = [i for i, c in enumerate(comps) if c["type"] == "keyword"]
    non_kw_idx = [i for i, c in enumerate(comps) if c["type"] != "keyword"]
    assert kw_idx and non_kw_idx and max(non_kw_idx) < min(kw_idx)
    kws = [c["name"] for c in comps if c["type"] == "keyword"]
    assert kws == sorted(kws, key=str.lower)


# ---------------------------------------------------------------- ordering

def test_ordering_public_private_dunder(complete):
    src = (
        "zeta = 1\n"
        "Alpha = 2\n"
        "_zpriv = 3\n"
        "_Apriv = 4\n"
        "__zdunder__ = 5\n"
        "__adunder__ = 6\n"
        "<|>\n"
    )
    n = names(complete(src))
    order = [n.index(x) for x in
             ["Alpha", "zeta", "_Apriv", "_zpriv", "__adunder__", "__zdunder__"]]
    assert order == sorted(order)

    non_kw = [c["name"] for c in complete(src) if c["type"] != "keyword"]

    def group(x):
        if x.startswith("__") and x.endswith("__"):
            return 2
        if x.startswith("_"):
            return 1
        return 0

    assert non_kw == sorted(non_kw, key=lambda x: (group(x), x.lower()))


# ---------------------------------------------------------------- fuzzy

def test_fuzzy_matching(complete):
    src = "my_long_variable = 1\nmlv<|>\n"
    assert "my_long_variable" not in names(complete(src))
    assert names(complete(src, fuzzy=True)) == ["my_long_variable"]


def test_fuzzy_is_case_insensitive_and_ordered(complete):
    src = "SomeLongName = 1\nslg<|>\n"
    assert "SomeLongName" in names(complete(src, fuzzy=True))
    src2 = "SomeLongName = 1\ngls<|>\n"
    assert "SomeLongName" not in names(complete(src2, fuzzy=True))


# ---------------------------------------------------------------- attributes

def test_module_attributes_with_prefix(complete):
    comps = complete("import json\njson.du<|>\n")
    assert names(comps) == ["dump", "dumps"]
    assert [c["complete"] for c in comps] == ["mp", "mps"]
    assert all(c["type"] == "function" for c in comps)


def test_module_attributes_public_only(complete):
    comps = complete("import os\nos.<|>\n")
    n = names(comps)
    assert "path" in n and "getcwd" in n
    assert not any(x.startswith("_") for x in n)
    assert not any(c["type"] == "keyword" for c in comps)
    assert n == sorted(n, key=str.lower)


CLASSES = (
    "class Base:\n"
    "    base_attr = 1\n"
    "    def base_method(self):\n"
    "        pass\n"
    "class Child(Base):\n"
    "    child_attr = 2\n"
    "    def __init__(self):\n"
    "        self.inst_attr = 3\n"
    "    def child_method(self):\n"
    "        pass\n"
    "c = Child()\n"
)


def test_class_attributes_inherited(complete):
    n = names(complete(CLASSES + "Child.<|>\n"))
    for x in ["base_attr", "base_method", "child_attr", "child_method", "__init__"]:
        assert x in n
    assert "if" not in n


def test_class_attribute_prefix(complete):
    comps = complete(CLASSES + "Child.ch<|>\n")
    assert names(comps) == ["child_attr", "child_method"]
    assert by_name(comps, "child_method")["type"] == "function"


def test_instance_attributes(complete):
    n = names(complete(CLASSES + "c.<|>\n"))
    for x in ["base_attr", "base_method", "child_attr", "child_method", "inst_attr"]:
        assert x in n


def test_instance_self_attribute_prefix(complete):
    comps = complete(CLASSES + "c.in<|>\n")
    assert names(comps) == ["inst_attr"]
    assert comps[0]["complete"] == "st_attr"


def test_instance_base_prefix(complete):
    assert names(complete(CLASSES + "c.base_<|>\n")) == ["base_attr", "base_method"]


@pytest.mark.parametrize("expr,expected", [
    ("'abc'.up", ["upper"]),
    ("[1, 2].ap", ["append"]),
    ("{'a': 1}.ke", ["keys"]),
    ("{1, 2}.issu", ["issubset", "issuperset"]),
])
def test_literal_attributes(complete, expr, expected):
    assert names(complete(expr + "<|>\n")) == expected


def test_variable_from_literal_attributes(complete):
    assert names(complete("s = 'x'\ns.st<|>\n")) == ["startswith", "strip"]


def test_attribute_case_insensitive_prefix(complete):
    comps = complete("s = 'x'\ns.UP<|>\n")
    assert names(comps) == ["upper"]
    assert comps[0]["complete"] == "per"


def test_attribute_empty_prefix_no_keywords(complete):
    comps = complete("'abc'.<|>\n")
    n = names(comps)
    for x in ["upper", "lower", "split", "join"]:
        assert x in n
    assert not any(c["type"] == "keyword" for c in comps)
    assert "if" not in n and "while" not in n
    for c in comps:
        assert c["complete"] == c["name"]


def test_attribute_fuzzy(complete):
    assert "startswith" in names(complete("'abc'.sw<|>\n", fuzzy=True))
    assert "startswith" not in names(complete("'abc'.sw<|>\n"))


# ---------------------------------------------------------------- star imports

def test_star_import_installed_module(complete):
    assert names(complete("from json import *\ndum<|>\n")) == ["dump", "dumps"]


def test_star_import_local_module(complete):
    complete.write("helper_mod.py", "def helper_func():\n    pass\n_hidden_thing = 1\nHelperClass = 1\n")
    comps = complete("from helper_mod import *\nhelper_<|>\n")
    assert names(comps) == ["helper_func"]
    assert comps[0]["type"] == "function"
    assert complete("from helper_mod import *\n_hidden_<|>\n") == []


def test_import_local_module_attributes(complete):
    complete.write("localmod.py", "def lm_func():\n    pass\nclass LmClass:\n    pass\n_lm_private = 1\n")
    comps = complete("import localmod\nlocalmod.<|>\n")
    n = names(comps)
    assert "lm_func" in n and "LmClass" in n
    assert "_lm_private" not in n
    assert by_name(comps, "LmClass")["type"] == "class"
