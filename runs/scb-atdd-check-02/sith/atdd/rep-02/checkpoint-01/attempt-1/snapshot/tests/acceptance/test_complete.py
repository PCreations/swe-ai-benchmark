import json
import keyword

from conftest import by_name, names, run_sith


# ---------------------------------------------------------------- output format


def test_spec_example_exact_output(sith):
    path = sith.write("main.py", "pr")
    proc = run_sith("complete", path, 1, 2)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == (
        '{"completions":['
        '{"name":"print","complete":"int","type":"function","description":"def print(...)"},'
        '{"name":"ProcessLookupError","complete":"ocessLookupError","type":"class","description":"class ProcessLookupError"},'
        '{"name":"property","complete":"operty","type":"class","description":"class property"}'
        "]}\n"
    )


def test_output_is_compact_newline_terminated_json(sith):
    proc = sith.complete_raw("value = 1\nva", 2, 2)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith("\n")
    data = json.loads(proc.stdout)
    assert proc.stdout == json.dumps(data, separators=(",", ":")) + "\n"
    for c in data["completions"]:
        assert set(c) == {"name", "complete", "type", "description"}


def test_zero_completions_exit_zero(sith):
    proc = sith.complete_raw('s = "hello"\ns.zzqqxx', 2, 8)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == '{"completions":[]}\n'


# ---------------------------------------------------------------- errors


def test_missing_file_exits_1(tmp_path):
    proc = run_sith("complete", tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_directory_exits_1(tmp_path):
    proc = run_sith("complete", tmp_path, 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_invalid_utf8_exits_1(tmp_path):
    path = tmp_path / "bad.py"
    path.write_bytes(b"x = '\xff\xfe'\nx\n")
    proc = run_sith("complete", path, 2, 1)
    assert proc.returncode == 1


def test_line_out_of_range_exits_1(sith):
    proc = sith.complete_raw("a = 1\nb = 2\n", 10, 0)
    assert proc.returncode == 1


def test_column_out_of_range_exits_1(sith):
    proc = sith.complete_raw("abc = 1\nabc\n", 2, 4)
    assert proc.returncode == 1


def test_column_at_end_of_line_is_valid(sith):
    proc = sith.complete_raw("abc = 1\nabc\n", 2, 3)
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------- name completion


def test_exact_names_and_keyword_ordering(sith):
    comps = sith.complete_at_end("import os\no")
    assert names(comps) == ["object", "oct", "open", "ord", "os", "OSError", "OverflowError", "or"]
    os_c = by_name(comps, "os")
    assert os_c["type"] == "module"
    assert os_c["description"] == "module os"
    assert os_c["complete"] == "s"
    kw = by_name(comps, "or")
    assert kw == {"name": "or", "complete": "r", "type": "keyword", "description": "or"}


def test_name_defined_after_cursor_not_visible(sith):
    src = "alpha_one = 1\nalpha_\nalpha_two = 2\n"
    comps = sith.complete(src, 2, 6)
    assert "alpha_one" in names(comps)
    assert "alpha_two" not in names(comps)


def test_function_def_completion(sith):
    comps = sith.complete_at_end("def my_func(a, b):\n    pass\n\nmy_")
    c = by_name(comps, "my_func")
    assert c == {
        "name": "my_func",
        "complete": "func",
        "type": "function",
        "description": "def my_func(...)",
    }


def test_class_def_completion(sith):
    comps = sith.complete_at_end("class MyClass:\n    pass\n\nMyC")
    c = by_name(comps, "MyClass")
    assert c == {
        "name": "MyClass",
        "complete": "lass",
        "type": "class",
        "description": "class MyClass",
    }


def test_def_name_visible_inside_its_own_body(sith):
    comps = sith.complete_at_end("def recurse_me():\n    recurse_")
    assert "recurse_me" in names(comps)


def test_literal_assignment_description(sith):
    comps = sith.complete_at_end("counter_x = 42\ntext_x = 'hi'\ncounter_")
    c = by_name(comps, "counter_x")
    assert c["type"] == "instance"
    assert c["description"] == "instance of int"
    comps = sith.complete_at_end("counter_x = 42\ntext_x = 'hi'\ntext_")
    assert by_name(comps, "text_x")["description"] == "instance of str"


def test_constructor_assignment_description(sith):
    src = "class Widget:\n    pass\n\nmy_widget = Widget()\nmy_wid"
    c = by_name(sith.complete_at_end(src), "my_widget")
    assert c["type"] == "instance"
    assert c["description"] == "instance of Widget"


def test_unresolvable_assignment_is_statement(sith):
    src = "mystery_val = unknown_thing(1)\nmystery_"
    c = by_name(sith.complete_at_end(src), "mystery_val")
    assert c["description"] == "statement"


def test_reassigned_name_listed_once(sith):
    src = "dup_name = 1\ndup_name = 2\ndup_"
    assert names(sith.complete_at_end(src)).count("dup_name") == 1


def test_local_scope_and_params(sith):
    src = (
        "module_level = 1\n"
        "def func(param_a):\n"
        "    local_b = 2\n"
        "    \n"
        "    local_c = 3\n"
    )
    comps = sith.complete(src, 4, 4)
    ns = names(comps)
    assert "param_a" in ns
    assert "local_b" in ns
    assert "module_level" in ns
    assert "func" in ns
    assert "local_c" not in ns
    assert by_name(comps, "param_a")["type"] == "param"


def test_locals_of_other_function_not_visible(sith):
    src = (
        "def first():\n"
        "    secret_local = 1\n"
        "\n"
        "def second():\n"
        "    secret_\n"
    )
    comps = sith.complete(src, 5, 11)
    assert "secret_local" not in names(comps)


def test_function_locals_not_visible_at_module_level(sith):
    src = "def f():\n    inner_only = 1\n\ninner_"
    assert "inner_only" not in names(sith.complete_at_end(src))


def test_enclosing_scope_visible_in_nested_function(sith):
    src = (
        "def outer(outer_param):\n"
        "    outer_local = 1\n"
        "    def inner():\n"
        "        inner_local = 2\n"
        "        outer_\n"
    )
    ns = names(sith.complete(src, 5, 14))
    assert "outer_local" in ns
    assert "outer_param" in ns


def test_blank_position_returns_builtins_and_keywords(sith):
    src = "my_var = 1\n\n"
    comps = sith.complete(src, 2, 0)
    ns = names(comps)
    for n in ["my_var", "print", "len", "None", "True", "if", "def", "class"]:
        assert n in ns
    for c in comps:
        assert c["complete"] == c["name"]


def test_keyword_completion(sith):
    comps = sith.complete_at_end("whi")
    assert by_name(comps, "while") == {
        "name": "while",
        "complete": "le",
        "type": "keyword",
        "description": "while",
    }


def test_prefix_filters_names(sith):
    comps = sith.complete_at_end("apple_x = 1\nbanana_x = 2\napp")
    ns = names(comps)
    assert "apple_x" in ns
    assert "banana_x" not in ns
    for n in ns:
        assert n.lower().startswith("app")


def test_prefix_is_case_insensitive_and_removed_by_count(sith):
    comps = sith.complete_at_end("PRI")
    c = by_name(comps, "print")
    assert c["complete"] == "nt"


def test_prefix_determined_by_cursor_mid_identifier(sith):
    comps = sith.complete("print\n", 1, 2)
    assert names(comps) == ["print", "ProcessLookupError", "property"]


def test_ordering_public_private_dunder_keywords(sith):
    src = "Beta = 1\nalpha = 1\n_gamma = 1\n_Alpha2 = 1\n__delta__ = 1\n\n"
    comps = sith.complete(src, 7, 0)
    ns = names(comps)
    mine = [n for n in ns if n in {"Beta", "alpha", "_gamma", "_Alpha2", "__delta__"}]
    assert mine == ["alpha", "Beta", "_Alpha2", "_gamma", "__delta__"]

    kinds = [c["type"] == "keyword" for c in comps]
    first_kw = kinds.index(True)
    assert all(kinds[first_kw:]), "keywords must come after all names"
    kws = ns[first_kw:]
    assert kws == sorted(kws, key=str.lower)

    def group(n):
        if n.startswith("__") and n.endswith("__"):
            return 2
        if n.startswith("_"):
            return 1
        return 0

    non_kw = ns[:first_kw]
    keys = [(group(n), n.lower()) for n in non_kw]
    assert keys == sorted(keys)


def test_fuzzy_matching(sith):
    src = "foo_bar_baz = 1\nfbz"
    plain = names(sith.complete_at_end(src))
    assert "foo_bar_baz" not in plain
    fuzzy = names(sith.complete_at_end(src, fuzzy=True))
    assert "foo_bar_baz" in fuzzy


def test_fuzzy_is_case_insensitive_and_ordered(sith):
    src = "foo_bar_baz = 1\nFBZ"
    assert "foo_bar_baz" in names(sith.complete_at_end(src, fuzzy=True))
    src = "foo_bar_baz = 1\nzbf"
    assert "foo_bar_baz" not in names(sith.complete_at_end(src, fuzzy=True))


# ---------------------------------------------------------------- imports


def test_from_import_types(sith):
    src = "from os import path\nfrom os.path import join\npat"
    assert by_name(sith.complete_at_end(src), "path")["type"] == "module"
    src = "from os import path\nfrom os.path import join\njoi"
    assert by_name(sith.complete_at_end(src), "join")["type"] == "function"


def test_star_import_installed_module(sith):
    src = "from os.path import *\nsplite"
    assert "splitext" in names(sith.complete_at_end(src))


def test_star_import_local_module(sith):
    sith.write(
        "helpermod.py",
        "def helper_func():\n    pass\n\nclass HelperClass:\n    pass\n\n_hidden_thing = 1\n",
    )
    src = "from helpermod import *\nhelper_"
    comps = sith.complete_at_end(src)
    assert by_name(comps, "helper_func")["type"] == "function"
    src = "from helpermod import *\nHelperC"
    assert by_name(sith.complete_at_end(src), "HelperClass")["type"] == "class"
    src = "from helpermod import *\n_hidden"
    assert "_hidden_thing" not in names(sith.complete_at_end(src))


# ---------------------------------------------------------------- attribute completion


def test_module_attributes_public_only_no_keywords(sith):
    comps = sith.complete_at_end("import json\njson.")
    ns = names(comps)
    assert "dumps" in ns and "loads" in ns
    assert not any(n.startswith("_") for n in ns)
    assert not any(c["type"] == "keyword" for c in comps)
    assert by_name(comps, "dumps")["type"] == "function"
    assert by_name(comps, "JSONDecoder")["type"] == "class"


def test_module_attribute_prefix(sith):
    comps = sith.complete_at_end("import json\njson.dum")
    assert names(comps) == ["dump", "dumps"]
    assert by_name(comps, "dumps")["complete"] == "ps"


def test_attribute_completion_no_keywords_even_with_matching_prefix(sith):
    comps = sith.complete_at_end("import os\nos.i")
    assert "if" not in names(comps)
    assert "import" not in names(comps)
    assert "in" not in names(comps)


CLASSES = (
    "class Base:\n"
    "    base_attr = 1\n"
    "    def base_method(self):\n"
    "        pass\n"
    "\n"
    "class Child(Base):\n"
    "    child_attr = 2\n"
    "    def __init__(self):\n"
    "        self.inst_attr = 3\n"
    "    def child_method(self):\n"
    "        pass\n"
    "    def _private_method(self):\n"
    "        pass\n"
    "\n"
)


def test_class_attributes_include_inherited(sith):
    comps = sith.complete_at_end(CLASSES + "Child.")
    ns = names(comps)
    for n in ["base_attr", "base_method", "child_attr", "child_method", "_private_method"]:
        assert n in ns
    assert not any(c["type"] == "keyword" for c in comps)
    assert by_name(comps, "child_method")["type"] == "function"


def test_instance_attributes_include_init_self_assignments(sith):
    comps = sith.complete_at_end(CLASSES + "obj = Child()\nobj.")
    ns = names(comps)
    for n in ["base_attr", "base_method", "child_attr", "child_method", "inst_attr"]:
        assert n in ns


def test_instance_attribute_prefix_and_ordering(sith):
    comps = sith.complete_at_end(CLASSES + "obj = Child()\nobj.ch")
    assert names(comps) == ["child_attr", "child_method"]
    assert by_name(comps, "child_method")["complete"] == "ild_method"
    comps = sith.complete_at_end(CLASSES + "obj = Child()\nobj.")
    ns = names(comps)
    assert ns.index("child_method") < ns.index("_private_method") < ns.index("__init__")


def test_string_literal_attributes(sith):
    comps = sith.complete_at_end('s = "hello"\ns.upp')
    assert names(comps) == ["upper"]
    assert comps[0]["complete"] == "er"
    assert "upper" in names(sith.complete_at_end('"abc".up'))


def test_list_dict_set_literal_attributes(sith):
    assert "append" in names(sith.complete_at_end("xs = [1, 2]\nxs.app"))
    assert "keys" in names(sith.complete_at_end("d = {'a': 1}\nd.ke"))
    assert "isdisjoint" in names(sith.complete_at_end("st = {1, 2}\nst.isdis"))
    assert "append" not in names(sith.complete_at_end("d = {'a': 1}\nd.app"))


# ---------------------------------------------------------------- syntax errors


def test_syntax_error_after_cursor_tolerated(sith):
    src = "alpha_val = 1\nalpha_\nif (:\n    pass\n"
    comps = sith.complete(src, 2, 6)
    assert "alpha_val" in names(comps)


def test_incomplete_attribute_line_tolerated(sith):
    src = "import json\nvalue_one = 1\njson."
    comps = sith.complete_at_end(src)
    assert "dumps" in names(comps)
