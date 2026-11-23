import keyword


def test_global_assignment_visible_with_prefix(complete):
    res = complete("my_variable = 42\nmy_v")
    assert res.names == ["my_variable"]
    item = res.get("my_variable")
    assert item["complete"] == "ariable"


def test_name_defined_after_cursor_not_visible(complete):
    src = "early_name = 1\nearl\nearly_later = 2\n"
    res = complete(src, line=2, col=4)
    assert "early_name" in res.names
    assert "early_later" not in res.names


def test_def_visible_from_its_own_line(complete):
    src = "def later_func():\n    pass\n"
    res = complete("lat\n" + src, line=1, col=3)
    assert "later_func" not in res.names
    res2 = complete(src + "late")
    assert "later_func" in res2.names


def test_function_type_and_description(complete):
    res = complete("def my_func(a, b):\n    return a\nmy_f")
    item = res.get("my_func")
    assert item["type"] == "function"
    assert item["description"] == "def my_func(...)"
    assert item["complete"] == "unc"


def test_class_type_and_description(complete):
    res = complete("class MyClass:\n    pass\nMyCl")
    item = res.get("MyClass")
    assert item["type"] == "class"
    assert item["description"] == "class MyClass"


def test_import_module_type_and_description(complete):
    res = complete("import os\no")
    item = res.get("os")
    assert item["type"] == "module"
    assert item["description"] == "module os"
    assert item["complete"] == "s"


def test_literal_assignment_described_as_instance(complete):
    src = "count_a = 5\ncount_b = 'hi'\ncount_c = [1, 2]\ncount_d = {'k': 1}\ncount_"
    res = complete(src)
    assert res.get("count_a")["description"] == "instance of int"
    assert res.get("count_b")["description"] == "instance of str"
    assert res.get("count_c")["description"] == "instance of list"
    assert res.get("count_d")["description"] == "instance of dict"
    for n in ("count_a", "count_b", "count_c", "count_d"):
        assert res.get(n)["type"] == "instance"


def test_constructor_assignment_described_as_instance(complete):
    src = "class Widget:\n    pass\n\nthe_widget = Widget()\nthe_w"
    res = complete(src)
    item = res.get("the_widget")
    assert item["type"] == "instance"
    assert item["description"] == "instance of Widget"


def test_unresolvable_assignment_described_as_statement(complete):
    src = "mystery_val = some_unknown_thing()\nmystery_"
    res = complete(src)
    assert res.get("mystery_val")["description"] == "statement"


def test_builtins_visible(complete):
    res = complete("pr")
    item = res.get("print")
    assert item["type"] == "function"
    assert item["description"] == "def print(...)"
    assert item["complete"] == "int"
    prop = res.get("property")
    assert prop["type"] == "class"
    assert prop["description"] == "class property"
    assert prop["complete"] == "operty"
    assert res.names == ["print", "ProcessLookupError", "property"]


def test_keyword_included_with_type_and_description(complete):
    res = complete("x = 1\nwhi")
    item = res.get("while")
    assert item["type"] == "keyword"
    assert item["description"] == "while"
    assert item["complete"] == "le"


def test_keywords_sorted_after_names(complete):
    # builtins: ImportError, ImportWarning; keyword: import
    res = complete("im")
    assert res.names == ["ImportError", "ImportWarning", "import"]
    assert res.get("import")["type"] == "keyword"


def test_prefix_matching_is_case_insensitive(complete):
    res = complete("class MyClass:\n    pass\nmycl")
    item = res.get("MyClass")
    assert item["complete"] == "ass"


def test_prefix_is_only_identifier_before_cursor(complete):
    # cursor in the middle of an identifier: prefix is the part before the cursor
    src = "token_alpha = 1\ntoken_beta = 2\nx = token_bxyz"
    res = complete(src, line=3, col=len("x = token_b"))
    assert "token_beta" in res.names
    assert "token_alpha" not in res.names


def test_prefix_after_operator(complete):
    src = "apple_count = 3\ntotal = 1 + apple_"
    res = complete(src)
    assert res.names == ["apple_count"]


def test_local_scope_and_params(complete):
    src = (
        "def outer_fn(param_one):\n"
        "    local_one = 1\n"
        "    \n"
    )
    res = complete(src, line=3, col=4)
    assert "local_one" in res.names
    assert "param_one" in res.names
    assert "outer_fn" in res.names
    assert res.get("param_one")["type"] == "param"


def test_local_names_not_visible_at_module_level(complete):
    src = (
        "def fn():\n"
        "    inner_secret = 1\n"
        "    return inner_secret\n"
        "inner_"
    )
    res = complete(src)
    assert "inner_secret" not in res.names


def test_local_defined_after_cursor_not_visible(complete):
    src = (
        "def fn():\n"
        "    loc_before = 1\n"
        "    loc_\n"
        "    loc_after = 2\n"
    )
    res = complete(src, line=3, col=8)
    assert "loc_before" in res.names
    assert "loc_after" not in res.names


def test_enclosing_scope_visible_in_nested_function(complete):
    src = (
        "glob_val = 0\n"
        "def outer():\n"
        "    enclosing_val = 1\n"
        "    def inner():\n"
        "        own_val = 2\n"
        "        \n"
    )
    res = complete(src, line=6, col=8)
    for n in ("own_val", "enclosing_val", "glob_val", "outer", "inner"):
        assert n in res.names


def test_empty_prefix_includes_names_builtins_and_keywords(complete):
    src = "some_global = 1\n\n"
    res = complete(src, line=2, col=0)
    names = res.names
    assert "some_global" in names
    assert "len" in names
    for kw in ("def", "class", "return", "if"):
        assert kw in names


def test_ordering_groups(complete):
    src = (
        "Zebra = 1\n"
        "apple = 2\n"
        "_private_b = 3\n"
        "_Private_a = 4\n"
        "__dunder_x__ = 5\n"
        "\n"
    )
    res = complete(src, line=6, col=0)
    comps = res.completions

    def group(c):
        if c["type"] == "keyword":
            return 3
        n = c["name"]
        if n.startswith("__") and n.endswith("__"):
            return 2
        if n.startswith("_"):
            return 1
        return 0

    groups = [group(c) for c in comps]
    assert groups == sorted(groups), "groups out of order"
    for g in range(4):
        names = [c["name"] for c in comps if group(c) == g]
        assert names, f"group {g} empty"
        assert names == sorted(names, key=str.lower), f"group {g} not sorted"

    names = res.names
    assert names.index("apple") < names.index("Zebra")
    assert names.index("Zebra") < names.index("_Private_a")
    assert names.index("_Private_a") < names.index("_private_b")
    assert names.index("_private_b") < names.index("__dunder_x__")


def test_keywords_listed_are_python_keywords(complete):
    res = complete("\n", line=1, col=0)
    kws = [c["name"] for c in res.completions if c["type"] == "keyword"]
    for kw in ("False", "None", "True", "and", "while", "yield", "lambda"):
        assert kw in kws
    for kw in kws:
        assert keyword.iskeyword(kw) or keyword.issoftkeyword(kw)


def test_fuzzy_matching(complete):
    src = "def my_long_function():\n    pass\nmlf"
    res = complete(src, fuzzy=True)
    assert "my_long_function" in res.names
    res_plain = complete(src)
    assert "my_long_function" not in res_plain.names


def test_fuzzy_is_case_insensitive_and_ordered(complete):
    src = "HelloWorld = 1\nhwd"
    res = complete(src, fuzzy=True)
    assert "HelloWorld" in res.names
    res2 = complete("HelloWorld = 1\ndwh", fuzzy=True)
    assert "HelloWorld" not in res2.names


def test_from_import_function_and_class_types(complete):
    src = "from os.path import join\nfrom collections import OrderedDict\n"
    res = complete(src + "jo")
    assert res.get("join")["type"] == "function"
    res2 = complete(src + "Ordered")
    assert res2.get("OrderedDict")["type"] == "class"


def test_star_import_installed_module(complete):
    res = complete("from json import *\ndump")
    assert "dumps" in res.names
    assert "dump" in res.names


def test_star_import_local_module(complete, tmp_path):
    (tmp_path / "helpermod.py").write_text(
        "def helper_func():\n    pass\n\n"
        "class HelperClass:\n    pass\n\n"
        "_hidden_helper = 1\n"
        "helper_const = 3\n",
        encoding="utf-8",
    )
    res = complete("from helpermod import *\nhelper")
    assert "helper_func" in res.names
    assert "helper_const" in res.names
    assert res.get("helper_func")["type"] == "function"
    res2 = complete("from helpermod import *\nHelper")
    assert res2.get("HelperClass")["type"] == "class"
    res3 = complete("from helpermod import *\n_hidden")
    assert "_hidden_helper" not in res3.names
