from conftest import by_name, names


def test_builtin_function_example(sith):
    comps = sith.complete("pr<|>\n")
    p = by_name(comps, "print")
    assert p == {"name": "print", "complete": "int", "type": "function", "description": "def print(...)"}
    prop = by_name(comps, "property")
    assert prop == {"name": "property", "complete": "operty", "type": "class", "description": "class property"}


def test_prefix_filters_names(sith):
    comps = sith.complete("pr<|>\n")
    for n in names(comps):
        assert n.lower().startswith("pr")
    assert "len" not in names(comps)


def test_global_function_and_class(sith):
    src = "def my_func(a, b):\n    return a\n\nclass MyClass:\n    pass\n\nmy<|>\n"
    comps = sith.complete(src)
    f = by_name(comps, "my_func")
    assert f["type"] == "function"
    assert f["description"] == "def my_func(...)"
    assert f["complete"] == "_func"
    c = by_name(comps, "MyClass")
    assert c["type"] == "class"
    assert c["description"] == "class MyClass"
    assert c["complete"] == "Class"


def test_names_defined_after_cursor_not_visible(sith):
    src = "early_name = 1\nearly<|>\nearly_late = 2\ndef early_func():\n    pass\n"
    got = names(sith.complete(src))
    assert "early_name" in got
    assert "early_late" not in got
    assert "early_func" not in got


def test_local_scope_names(sith):
    src = (
        "def outer_fn():\n"
        "    loc_alpha = 1\n"
        "    loc_beta = 'x'\n"
        "    loc<|>\n"
        "    loc_gamma = 3\n"
    )
    got = names(sith.complete(src))
    assert "loc_alpha" in got
    assert "loc_beta" in got
    assert "loc_gamma" not in got


def test_locals_of_other_function_not_visible(sith):
    src = (
        "def first():\n"
        "    hidden_local = 1\n"
        "\n"
        "def second():\n"
        "    hidd<|>\n"
    )
    assert "hidden_local" not in names(sith.complete(src))


def test_function_local_not_visible_at_module_level(sith):
    src = "def f():\n    inner_only = 1\n    return inner_only\n\ninner<|>\n"
    assert "inner_only" not in names(sith.complete(src))


def test_enclosing_scope_names(sith):
    src = (
        "glob_val = 0\n"
        "def outer():\n"
        "    enc_val = 1\n"
        "    def inner():\n"
        "        own_val = 2\n"
        "        <|>\n"
    )
    got = names(sith.complete(src))
    for n in ("own_val", "enc_val", "glob_val", "outer", "inner", "print"):
        assert n in got


def test_parameters_are_params(sith):
    src = "def compute(param_one, param_two=3):\n    param<|>\n"
    comps = sith.complete(src)
    assert by_name(comps, "param_one")["type"] == "param"
    assert by_name(comps, "param_two")["type"] == "param"


def test_assignment_literal_description(sith):
    src = "counter_int = 10\ncounter_str = 'hi'\ncounter_list = [1, 2]\ncounter_dict = {}\ncounter<|>\n"
    comps = sith.complete(src)
    assert by_name(comps, "counter_int")["description"] == "instance of int"
    assert by_name(comps, "counter_int")["type"] == "instance"
    assert by_name(comps, "counter_str")["description"] == "instance of str"
    assert by_name(comps, "counter_list")["description"] == "instance of list"
    assert by_name(comps, "counter_dict")["description"] == "instance of dict"


def test_assignment_constructor_description(sith):
    src = "class Widget:\n    pass\n\nwidget_obj = Widget()\nwidget<|>\n"
    comps = sith.complete(src)
    w = by_name(comps, "widget_obj")
    assert w["description"] == "instance of Widget"
    assert w["type"] == "instance"


def test_unresolvable_assignment_is_statement(sith):
    src = "mystery_val = undefined_thing.whatever()\nmystery<|>\n"
    comps = sith.complete(src)
    assert by_name(comps, "mystery_val")["description"] == "statement"


def test_import_module(sith):
    comps = sith.complete("import os\nimport json\njs<|>\n")
    j = by_name(comps, "json")
    assert j["type"] == "module"
    assert j["description"] == "module json"
    assert j["complete"] == "on"


def test_from_import_function_type(sith):
    comps = sith.complete("from os.path import join\njoi<|>\n")
    j = by_name(comps, "join")
    assert j["type"] == "function"


def test_from_import_class_type(sith):
    comps = sith.complete("from collections import OrderedDict\nOrdered<|>\n")
    assert by_name(comps, "OrderedDict")["type"] == "class"


def test_star_import_installed_module(sith):
    got = names(sith.complete("from os.path import *\nsplitex<|>\n"))
    assert "splitext" in got


def test_star_import_local_module(sith):
    sith.write(
        "helpermod.py",
        "def helper_public():\n    pass\n\nclass HelperClass:\n    pass\n\n_helper_private = 1\nhelper_const = 5\n",
    )
    comps = sith.complete("from helpermod import *\n<|>\n")
    got = names(comps)
    assert "helper_public" in got
    assert "HelperClass" in got
    assert "helper_const" in got
    assert "_helper_private" not in got
    assert by_name(comps, "helper_public")["type"] == "function"
    assert by_name(comps, "HelperClass")["type"] == "class"


def test_prefix_is_identifier_before_cursor_only(sith):
    # cursor in the middle of 'prinXYZ' after 'pr'
    comps = sith.complete("x = 1\npr<|>inXYZ\n")
    assert "print" in names(comps)
    assert by_name(comps, "print")["complete"] == "int"


def test_prefix_after_operator(sith):
    src = "total_count = 1\nresult = 3 + total<|>\n"
    comps = sith.complete(src)
    assert by_name(comps, "total_count")["complete"] == "_count"


def test_case_insensitive_prefix(sith):
    comps = sith.complete("PRI<|>\n")
    p = by_name(comps, "print")
    assert p["complete"] == "nt"


def test_case_insensitive_user_name(sith):
    comps = sith.complete("FooBar = 1\nfoob<|>\n")
    assert by_name(comps, "FooBar")["complete"] == "ar"


def test_fuzzy_matching(sith):
    src = "abc_def_ghi = 1\nadg<|>\n"
    assert "abc_def_ghi" not in names(sith.complete(src))
    fuzzy = sith.complete(src, "--fuzzy")
    assert "abc_def_ghi" in names(fuzzy)


def test_fuzzy_requires_order(sith):
    src = "abc_def_ghi = 1\ngda<|>\n"
    assert "abc_def_ghi" not in names(sith.complete(src, "--fuzzy"))


def test_fuzzy_case_insensitive(sith):
    src = "abc_def_ghi = 1\nADG<|>\n"
    assert "abc_def_ghi" in names(sith.complete(src, "--fuzzy"))


def test_empty_prefix_returns_everything(sith):
    src = "alpha_v = 1\n\n<|>\n"
    comps = sith.complete(src)
    got = names(comps)
    for n in ("alpha_v", "print", "len", "if", "while", "def", "None"):
        assert n in got
    for c in comps:
        assert c["complete"] == c["name"]
