import json
import keyword
import shutil

from conftest import CURSOR, DATA, by_name, names, run_sith

C = CURSOR


# ---------------------------------------------------------------- output format

def test_output_is_compact_json_newline_terminated(complete):
    proc = complete.raw("value = 1\nval" + C)
    assert proc.returncode == 0
    out = proc.stdout.decode("utf-8")
    assert out.endswith("\n")
    assert not out.endswith("\n\n")
    data = json.loads(out)
    assert list(data.keys()) == ["completions"]
    assert out == json.dumps(data, separators=(",", ":")) + "\n"


def test_completion_object_fields(complete):
    comps = complete("value = 1\nval" + C)
    c = by_name(comps, "value")
    assert set(c.keys()) == {"name", "complete", "type", "description"}
    assert c["complete"] == "ue"


def test_zero_completions_exit_zero(complete):
    proc = complete.raw("zqxjzqxj" + C)
    assert proc.returncode == 0
    assert json.loads(proc.stdout.decode()) == {"completions": []}


# ---------------------------------------------------------------- builtins

def test_builtin_function_and_class(complete):
    comps = complete("pr" + C)
    p = by_name(comps, "print")
    assert p == {"name": "print", "complete": "int", "type": "function",
                 "description": "def print(...)"}
    prop = by_name(comps, "property")
    assert prop == {"name": "property", "complete": "operty", "type": "class",
                    "description": "class property"}
    assert "len" not in names(comps)


def test_builtin_completion_inside_function(complete):
    comps = complete("def f():\n    le" + C)
    assert "len" in names(comps)


# ---------------------------------------------------------------- name visibility

def test_global_names_defined_before_cursor(complete):
    src = "alpha_one = 1\nalpha_two = 2\nalpha" + C + "\nalpha_three = 3\n"
    got = names(complete(src))
    assert "alpha_one" in got
    assert "alpha_two" in got
    assert "alpha_three" not in got


def test_def_and_class_visible_and_described(complete):
    src = "def my_func(a, b):\n    return a\n\nclass MyClass:\n    pass\n\nmy" + C
    comps = complete(src)
    f = by_name(comps, "my_func")
    assert f["type"] == "function"
    assert f["description"] == "def my_func(...)"
    assert f["complete"] == "_func"


def test_class_completion_case_insensitive(complete):
    src = "class MyClass:\n    pass\n\nmyc" + C
    comps = complete(src)
    c = by_name(comps, "MyClass")
    assert c["type"] == "class"
    assert c["description"] == "class MyClass"
    assert c["complete"] == "lass"


def test_local_scope_names(complete):
    src = (
        "def outer_fn(param_a):\n"
        "    local_b = 1\n"
        "    lo" + C + "\n"
        "    local_c = 2\n"
    )
    got = names(complete(src))
    assert "local_b" in got
    assert "local_c" not in got


def test_parameter_type_is_param(complete):
    src = "def fn(param_a, param_b=2):\n    par" + C
    comps = complete(src)
    assert by_name(comps, "param_a")["type"] == "param"
    assert by_name(comps, "param_b")["type"] == "param"


def test_local_names_not_visible_outside_function(complete):
    src = "def fn():\n    inner_var = 1\n\ninner" + C
    assert "inner_var" not in names(complete(src))


def test_enclosing_scope_names_visible_in_closure(complete):
    src = (
        "glob_var = 0\n"
        "def outer():\n"
        "    enc_var = 1\n"
        "    def inner():\n"
        "        own_var = 2\n"
        "        " + C + "\n"
    )
    got = names(complete(src))
    assert "own_var" in got
    assert "enc_var" in got
    assert "glob_var" in got
    assert "outer" in got
    assert "inner" in got
    assert "print" in got


def test_global_defined_later_visible_from_function_not_before(complete):
    src = "def fn():\n    late" + C + "\n\nlate_global = 1\n"
    assert "late_global" not in names(complete(src))


# ---------------------------------------------------------------- assignment descriptions

def test_assignment_literal_instance(complete):
    src = "num_v = 1\nnum_s = 'x'\nnum_l = [1]\nnum_d = {}\nnum" + C
    comps = complete(src)
    assert by_name(comps, "num_v")["description"] == "instance of int"
    assert by_name(comps, "num_s")["description"] == "instance of str"
    assert by_name(comps, "num_l")["description"] == "instance of list"
    assert by_name(comps, "num_d")["description"] == "instance of dict"
    assert by_name(comps, "num_v")["type"] == "instance"


def test_assignment_constructor_call_instance(complete):
    src = "class Widget:\n    pass\n\nwid_obj = Widget()\nwid_" + C
    c = by_name(complete(src), "wid_obj")
    assert c["type"] == "instance"
    assert c["description"] == "instance of Widget"


def test_assignment_unresolvable_is_statement(complete):
    src = "mystery_val = some_unknown_thing()\nmyst" + C
    c = by_name(complete(src), "mystery_val")
    assert c["description"] == "statement"


# ---------------------------------------------------------------- imports

def test_import_module_name(complete):
    c = by_name(complete("import os\no" + C), "os")
    assert c["type"] == "module"
    assert c["description"] == "module os"
    assert c["complete"] == "s"


def test_from_import_kinds(complete):
    src = ("from os.path import join\nfrom collections import OrderedDict\n"
           "from os import path\n" + C)
    comps = complete(src)
    assert by_name(comps, "join")["type"] == "function"
    assert by_name(comps, "OrderedDict")["type"] == "class"
    assert by_name(comps, "path")["type"] == "module"


def test_star_import_installed_module(complete):
    got = names(complete("from os.path import *\njoi" + C))
    assert "join" in got


def test_star_import_local_module(complete, tmp_path):
    shutil.copy(DATA + "/helpers_mod.py", str(tmp_path / "helpers_mod.py"))
    src = "from helpers_mod import *\n" + C
    got = names(complete(src))
    assert "helper_func" in got
    assert "HelperClass" in got
    assert "helper_value" in got
    assert "_hidden_helper" not in got


# ---------------------------------------------------------------- attribute completion

def test_module_attributes_public_only(complete):
    comps = complete("import os\nos." + C)
    got = names(comps)
    assert "path" in got
    assert "getcwd" in got
    assert all(not n.startswith("_") for n in got)
    assert all(c["type"] != "keyword" for c in comps)


def test_module_attribute_prefix(complete):
    comps = complete("import os\nos.getc" + C)
    got = names(comps)
    assert "getcwd" in got
    assert "path" not in got
    assert by_name(comps, "getcwd")["complete"] == "wd"


def test_class_attributes_with_inheritance(complete):
    src = (
        "class Base:\n"
        "    base_attr = 1\n"
        "    def base_method(self):\n"
        "        pass\n"
        "\n"
        "class Child(Base):\n"
        "    child_attr = 2\n"
        "    def child_method(self):\n"
        "        pass\n"
        "\n"
        "Child." + C
    )
    comps = complete(src)
    got = names(comps)
    for n in ("base_attr", "base_method", "child_attr", "child_method"):
        assert n in got
    assert by_name(comps, "child_method")["type"] == "function"
    assert all(c["type"] != "keyword" for c in comps)


def test_instance_attributes_include_init_assignments(complete):
    src = (
        "class Point:\n"
        "    dims = 2\n"
        "    def __init__(self, x):\n"
        "        self.x_coord = x\n"
        "        self.y_coord = 0\n"
        "    def norm(self):\n"
        "        return 0\n"
        "\n"
        "pt = Point(1)\n"
        "pt." + C
    )
    got = names(complete(src))
    for n in ("dims", "x_coord", "y_coord", "norm"):
        assert n in got


def test_instance_attribute_prefix(complete):
    src = (
        "class Point:\n"
        "    def __init__(self):\n"
        "        self.x_coord = 1\n"
        "        self.y_coord = 0\n"
        "\n"
        "pt = Point()\n"
        "pt.x" + C
    )
    comps = complete(src)
    got = names(comps)
    assert "x_coord" in got
    assert "y_coord" not in got
    assert by_name(comps, "x_coord")["complete"] == "_coord"


def test_class_does_not_expose_init_self_attributes(complete):
    src = (
        "class Point:\n"
        "    def __init__(self):\n"
        "        self.x_coord = 1\n"
        "\n"
        "Point.x_" + C
    )
    assert "x_coord" not in names(complete(src))


def test_string_literal_attributes(complete):
    comps = complete("'abc'.up" + C)
    assert names(comps) == ["upper"]
    assert comps[0]["complete"] == "per"


def test_list_literal_attributes(complete):
    got = names(complete("[1, 2].app" + C))
    assert "append" in got


def test_dict_literal_attributes(complete):
    got = names(complete("{'a': 1}.ke" + C))
    assert "keys" in got


def test_set_literal_attributes(complete):
    got = names(complete("{1, 2}.ad" + C))
    assert "add" in got


def test_variable_bound_to_literal_attributes(complete):
    got = names(complete("s = 'hello'\ns.star" + C))
    assert "startswith" in got


def test_attribute_no_keywords_even_if_prefix_matches(complete):
    comps = complete("'x'.i" + C)
    assert all(c["type"] != "keyword" for c in comps)
    assert "import" not in names(comps)
    assert "isdigit" in names(comps)


# ---------------------------------------------------------------- keywords

def test_keyword_completion(complete):
    comps = complete("whi" + C)
    c = by_name(comps, "while")
    assert c == {"name": "while", "complete": "le", "type": "keyword",
                 "description": "while"}


def test_keywords_included_with_empty_prefix(complete):
    comps = complete(C)
    got = names(comps)
    for kw in ("def", "class", "import", "return", "while"):
        assert kw in got


def test_keywords_after_names(complete):
    src = "import_thing = 1\nimp" + C
    got = names(complete(src))
    assert "import_thing" in got
    assert "import" in got
    assert got.index("import_thing") < got.index("import")


# ---------------------------------------------------------------- prefix & fuzzy

def test_prefix_case_insensitive_complete_by_length(complete):
    comps = complete("PRI" + C)
    c = by_name(comps, "print")
    assert c["complete"] == "nt"


def test_prefix_from_identifier_start_mid_line(complete):
    src = "foo_bar = 1\nx = 1 + foo_b" + C
    comps = complete(src)
    assert by_name(comps, "foo_bar")["complete"] == "ar"


def test_cursor_mid_identifier_uses_chars_before_cursor(complete):
    src = "foo_bar = 1\nfoo_baz = 2\nfoo_b" + C + "zzz\n"
    got = names(complete(src))
    assert "foo_bar" in got
    assert "foo_baz" in got


def test_fuzzy_off_requires_contiguous_prefix(complete):
    got = names(complete("prt" + C))
    assert "print" not in got


def test_fuzzy_matching(complete):
    got = names(complete("prt" + C, "--fuzzy"))
    assert "print" in got
    assert "property" in got
    assert "len" not in got


def test_fuzzy_case_insensitive(complete):
    src = "class MyWidgetClass:\n    pass\n\nmwc" + C
    got = names(complete(src, "--fuzzy"))
    assert "MyWidgetClass" in got


def test_fuzzy_attribute(complete):
    got = names(complete("'abc'.sw" + C, "--fuzzy"))
    assert "startswith" in got
    assert "swapcase" in got
    assert "upper" not in got


def test_all_results_match_prefix(complete):
    comps = complete("is" + C)
    assert comps
    for c in comps:
        assert c["name"].lower().startswith("is")
        assert c["complete"] == c["name"][2:]


def test_complete_equals_name_without_prefix(complete):
    comps = complete("import os\nos." + C)
    assert comps
    for c in comps:
        assert c["complete"] == c["name"]


# ---------------------------------------------------------------- ordering

def test_ordering_groups(complete):
    src = (
        "class K:\n"
        "    _priv_b = 1\n"
        "    __dund__ = 2\n"
        "    Zeta = 3\n"
        "    apple = 4\n"
        "    _Priv_a = 5\n"
        "    Banana = 6\n"
        "\n"
        "K." + C
    )
    got = names(complete(src))
    mine = [n for n in got if n in
            ("_priv_b", "__dund__", "Zeta", "apple", "_Priv_a", "Banana")]
    assert mine == ["apple", "Banana", "Zeta", "_Priv_a", "_priv_b", "__dund__"]


def test_ordering_full_list_sorted(complete):
    comps = complete("import os\nos." + C)
    got = names(comps)
    assert got == sorted(got, key=str.lower)


def test_ordering_name_completion_with_keywords(complete):
    src = "zz_public = 1\n_zz_private = 2\n__zz_dunder__ = 3\n" + C
    comps = complete(src)
    got = names(comps)
    assert got.index("zz_public") < got.index("_zz_private") < got.index("__zz_dunder__")
    kw_idx = [i for i, c in enumerate(comps) if c["type"] == "keyword"]
    name_idx = [i for i, c in enumerate(comps) if c["type"] != "keyword"]
    assert kw_idx and name_idx
    assert max(name_idx) < min(kw_idx)
    kws = [comps[i]["name"] for i in kw_idx]
    assert kws == sorted(kws, key=str.lower)
    assert set(kws) <= set(keyword.kwlist)
    public = [n for n in got if not n.startswith("_") and n not in kws]
    assert public == sorted(public, key=str.lower)


# ---------------------------------------------------------------- syntax errors

def test_syntax_error_tolerant(complete):
    src = (
        "good_name = 1\n"
        "def good_fn():\n"
        "    pass\n"
        "\n"
        "if (x ==\n"
        "goo" + C
    )
    got = names(complete(src))
    assert "good_name" in got
    assert "good_fn" in got


def test_syntax_error_incomplete_attribute(complete):
    src = "import os\nclass Broken(:\n    pass\nos.pa" + C
    assert "path" in names(complete(src))


# ---------------------------------------------------------------- errors

def test_missing_file(tmp_path):
    proc = run_sith("complete", tmp_path / "nope.py", 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()
    assert proc.stdout.strip() == b""


def test_directory_is_error(tmp_path):
    proc = run_sith("complete", tmp_path, 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_invalid_utf8(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe'\n")
    proc = run_sith("complete", p, 1, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_line_out_of_range(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("a = 1\nb = 2", encoding="utf-8")
    proc = run_sith("complete", p, 3, 0)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_line_zero_out_of_range(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("a = 1\nb = 2", encoding="utf-8")
    assert run_sith("complete", p, 0, 0).returncode == 1


def test_column_out_of_range(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("a = 1\nb = 2", encoding="utf-8")
    proc = run_sith("complete", p, 1, 6)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_column_at_end_of_line_ok(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("abc_val = 1\nabc", encoding="utf-8")
    proc = run_sith("complete", p, 2, 3)
    assert proc.returncode == 0
    got = [c["name"] for c in json.loads(proc.stdout)["completions"]]
    assert "abc_val" in got
