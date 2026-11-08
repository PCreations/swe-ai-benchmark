import json
import keyword

from conftest import ok, run_sith


# ---------------------------------------------------------------- output format

def test_output_is_compact_newline_terminated_json(complete):
    r = ok(complete("pri", 1))
    assert r.stdout.endswith("\n")
    body = r.stdout[:-1]
    assert "\n" not in body
    data = json.loads(body)
    assert json.dumps(data, separators=(",", ":"), ensure_ascii=False) == body or \
        json.dumps(data, separators=(",", ":")) == body
    assert set(data.keys()) == {"completions"}
    for c in data["completions"]:
        assert set(c.keys()) == {"name", "complete", "type", "description"}


def test_builtin_function_completion(complete):
    r = ok(complete("pri", 1))
    c = r.get("print")
    assert c == {"name": "print", "complete": "nt", "type": "function",
                 "description": "def print(...)"}


def test_builtin_class_completion(complete):
    r = ok(complete("prop", 1))
    c = r.get("property")
    assert c == {"name": "property", "complete": "erty", "type": "class",
                 "description": "class property"}


def test_prefix_filters_names(complete):
    r = ok(complete("pri", 1))
    for n in r.names:
        assert n.lower().startswith("pri")


def test_prefix_case_insensitive_complete_by_char_count(complete):
    r = ok(complete("PRI", 1))
    c = r.get("print")
    assert c["complete"] == "nt"


def test_zero_completions_exit_zero(complete):
    r = ok(complete("zzqqxxnotaname", 1))
    assert r.completions == []
    assert r.stdout == '{"completions":[]}\n'


def test_cursor_mid_line_uses_prefix_before_cursor(complete):
    # cursor after "pr" within "print"
    r = ok(complete("print", 1, 2))
    c = r.get("print")
    assert c["complete"] == "int"
    assert "property" in r.names


# ---------------------------------------------------------------- keywords

def test_keyword_completion(complete):
    r = ok(complete("whi", 1))
    c = r.get("while")
    assert c == {"name": "while", "complete": "le", "type": "keyword",
                 "description": "while"}


def test_keywords_after_names(complete):
    src = "import_thing = 1\nimp"
    r = ok(complete(src, 2))
    names = r.names
    assert "import_thing" in names
    assert "import" in names
    assert names.index("import_thing") < names.index("import")
    assert r.get("import")["type"] == "keyword"


def test_empty_prefix_returns_names_and_keywords(complete):
    src = "alpha = 1\n\n"
    r = ok(complete(src, 2, 0))
    names = r.names
    assert "alpha" in names
    assert "print" in names
    for kw in ("if", "def", "class", "return", "import"):
        assert kw in names
        assert r.get(kw)["type"] == "keyword"


def _group(c):
    if c["type"] == "keyword":
        return 3
    n = c["name"]
    if n.startswith("__") and n.endswith("__"):
        return 2
    if n.startswith("_"):
        return 1
    return 0


def test_full_ordering_rules(complete):
    src = "zeta = 1\nAlpha = 2\n_hidden = 3\n__magic__ = 4\nbeta = 5\n\n"
    r = ok(complete(src, 6, 0))
    comps = [c for c in r.completions if c["name"] not in ("True", "False", "None")]
    keys = [(_group(c), c["name"].lower()) for c in comps]
    assert keys == sorted(keys)
    names = r.names
    assert names.index("Alpha") < names.index("beta") < names.index("zeta")
    assert names.index("zeta") < names.index("_hidden") < names.index("__magic__")
    assert names.index("__magic__") < names.index("while")


# ---------------------------------------------------------------- global names

def test_global_function_and_class(complete):
    src = "def my_func(a, b):\n    return a\n\nclass MyClass:\n    pass\n\nmy"
    r = ok(complete(src, 7))
    assert r.get("my_func") == {"name": "my_func", "complete": "_func",
                                "type": "function", "description": "def my_func(...)"}
    assert r.get("MyClass") == {"name": "MyClass", "complete": "Class",
                                "type": "class", "description": "class MyClass"}


def test_names_defined_after_cursor_not_visible(complete):
    src = "early_name = 1\nea\nearly_late = 2\ndef early_func():\n    pass\n"
    r = ok(complete(src, 2))
    assert "early_name" in r.names
    assert "early_late" not in r.names
    assert "early_func" not in r.names


def test_assignment_literal_descriptions(complete):
    src = (
        "v_int = 42\n"
        "v_str = 'hi'\n"
        "v_list = [1, 2]\n"
        "v_dict = {'a': 1}\n"
        "v_set = {1, 2}\n"
        "v_"
    )
    r = ok(complete(src, 6))
    expected = {"v_int": "int", "v_str": "str", "v_list": "list",
                "v_dict": "dict", "v_set": "set"}
    for name, t in expected.items():
        c = r.get(name)
        assert c["type"] == "instance"
        assert c["description"] == f"instance of {t}"


def test_assignment_constructor_call(complete):
    src = "class Widget:\n    pass\n\nwidget_obj = Widget()\nwidget_"
    r = ok(complete(src, 5))
    c = r.get("widget_obj")
    assert c["type"] == "instance"
    assert c["description"] == "instance of Widget"


def test_assignment_unresolvable_is_statement(complete):
    src = "mystery_val = some_unknown_thing()\nmyst"
    r = ok(complete(src, 2))
    assert r.get("mystery_val")["description"] == "statement"


def test_import_module(complete):
    src = "import os\nimport json\no"
    r = ok(complete(src, 3))
    assert r.get("os") == {"name": "os", "complete": "s", "type": "module",
                           "description": "module os"}


def test_from_import_kinds(complete):
    src = "from collections import OrderedDict\nfrom os.path import join\nfrom os import path\n"
    r1 = ok(complete(src + "Ordered", 4))
    assert r1.get("OrderedDict")["type"] == "class"
    r2 = ok(complete(src + "joi", 4))
    assert r2.get("join")["type"] == "function"
    r3 = ok(complete(src + "pat", 4))
    assert r3.get("path")["type"] == "module"


def test_star_import_installed_module(complete):
    src = "from os import *\ngetc"
    r = ok(complete(src, 2))
    assert "getcwd" in r.names


def test_star_import_local_module(tmp_path, complete):
    (tmp_path / "helpermod.py").write_text(
        "def helper_public():\n    pass\n\nhelper_const = 1\n_helper_private = 2\n\nclass HelperClass:\n    pass\n",
        encoding="utf-8",
    )
    src = "from helpermod import *\n"
    r = ok(complete(src + "helper", 2))
    assert "helper_public" in r.names
    assert "helper_const" in r.names
    assert "_helper_private" not in r.names
    r2 = ok(complete(src + "Helper", 2))
    assert "HelperClass" in r2.names


# ---------------------------------------------------------------- scopes

def test_local_scope_params_and_locals(complete):
    src = (
        "def func(param_one, param_two):\n"
        "    param_local = 1\n"
        "    param\n"
        "\n"
        "param\n"
    )
    r = ok(complete(src, 3))
    assert "param_one" in r.names
    assert "param_two" in r.names
    assert "param_local" in r.names
    assert r.get("param_one")["type"] == "param"
    r2 = ok(complete(src, 5))
    for n in ("param_one", "param_two", "param_local"):
        assert n not in r2.names


def test_local_defined_after_cursor_not_visible(complete):
    src = (
        "def func():\n"
        "    loc_a = 1\n"
        "    loc\n"
        "    loc_b = 2\n"
    )
    r = ok(complete(src, 3))
    assert "loc_a" in r.names
    assert "loc_b" not in r.names


def test_enclosing_scope_visible(complete):
    src = (
        "glob_var = 0\n"
        "def outer(outer_param):\n"
        "    outer_local = 1\n"
        "    def inner():\n"
        "        inner_local = 2\n"
        "        \n"
    )
    r = ok(complete(src, 6))
    for n in ("glob_var", "outer", "outer_param", "outer_local", "inner", "inner_local", "len"):
        assert n in r.names, n


def test_global_visible_inside_function(complete):
    src = "gvalue = 1\ndef f():\n    gv\n"
    r = ok(complete(src, 3))
    assert "gvalue" in r.names


# ---------------------------------------------------------------- attributes

def test_module_attribute(complete):
    src = "import os\nos.pa"
    r = ok(complete(src, 2))
    c = r.get("path")
    assert c["complete"] == "th"
    assert "pardir" in r.names
    for n in r.names:
        assert n.lower().startswith("pa")


def test_module_attribute_empty_prefix_public_only_no_keywords(complete):
    src = "import os\nos."
    r = ok(complete(src, 2))
    names = r.names
    assert "path" in names
    assert "getcwd" in names
    assert all(not n.startswith("_") for n in names)
    assert all(c["type"] != "keyword" for c in r.completions)
    assert "if" not in names
    for c in r.completions:
        assert c["complete"] == c["name"]


def test_attribute_no_keywords_with_prefix(complete):
    src = "import os\nos.i"
    r = ok(complete(src, 2))
    assert "if" not in r.names
    assert "import" not in r.names


def test_class_attributes_and_inheritance(complete):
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
        "Child."
    )
    r = ok(complete(src, 11))
    for n in ("base_attr", "base_method", "child_attr", "child_method"):
        assert n in r.names, n
    assert r.get("child_method")["type"] == "function"
    assert "if" not in r.names


def test_instance_attributes_include_init_self_assignments(complete):
    src = (
        "class Point:\n"
        "    origin = 0\n"
        "    def __init__(self, x):\n"
        "        self.xcoord = x\n"
        "        self.ycoord = 0\n"
        "    def norm(self):\n"
        "        return 1\n"
        "\n"
        "p = Point(1)\n"
        "p."
    )
    r = ok(complete(src, 10))
    for n in ("origin", "xcoord", "ycoord", "norm"):
        assert n in r.names, n
    r2 = ok(complete(src.replace("p.", "p.yc"), 10))
    assert r2.get("ycoord")["complete"] == "oord"
    assert "xcoord" not in r2.names


def test_attribute_ordering(complete):
    src = (
        "class K:\n"
        "    zed = 1\n"
        "    Apple = 2\n"
        "    _priv = 3\n"
        "    def __custom__(self):\n"
        "        pass\n"
        "\n"
        "K."
    )
    r = ok(complete(src, 8))
    names = r.names
    assert names.index("Apple") < names.index("zed") < names.index("_priv") < names.index("__custom__")
    keys = [(_group(c), c["name"].lower()) for c in r.completions]
    assert keys == sorted(keys)


def test_string_literal_attributes(complete):
    r = ok(complete("'abc'.up", 1))
    assert r.get("upper")["complete"] == "per"
    assert "if" not in r.names


def test_list_literal_attributes(complete):
    r = ok(complete("[1, 2].app", 1))
    assert "append" in r.names


def test_dict_literal_attributes(complete):
    r = ok(complete("{'a': 1}.ke", 1))
    assert "keys" in r.names


def test_set_literal_attributes(complete):
    r = ok(complete("{1, 2}.", 1))
    assert "add" in r.names
    assert "union" in r.names


def test_variable_bound_to_literal_attributes(complete):
    r = ok(complete("s = 'x'\ns.startsw", 2))
    assert r.names == ["startswith"]


# ---------------------------------------------------------------- fuzzy

def test_fuzzy_matching(complete):
    src = "prt"
    r_plain = ok(complete(src, 1))
    assert "print" not in r_plain.names
    r = ok(complete(src, 1, None, "--fuzzy"))
    assert "print" in r.names
    for n in r.names:
        it = iter(n.lower())
        assert all(ch in it for ch in "prt"), n


def test_fuzzy_case_insensitive_attribute(complete):
    src = "import os\nos.GCWD"
    r = ok(complete(src, 2, None, "--fuzzy"))
    assert "getcwd" in r.names


# ---------------------------------------------------------------- syntax errors

def test_syntax_error_tolerated(complete):
    src = (
        "good_name = 1\n"
        "def broken(:\n"
        "    pass\n"
        "goo"
    )
    r = ok(complete(src, 4))
    assert "good_name" in r.names


def test_incomplete_trailing_code_tolerated(complete):
    src = "import os\nvalue_x = [1, 2\nos."
    r = ok(complete(src, 3))
    assert r.returncode == 0
    assert "path" in r.names


# ---------------------------------------------------------------- errors

def test_missing_file(tmp_path):
    r = run_sith("complete", tmp_path / "nope.py", 1, 0, cwd=tmp_path)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_directory_is_not_regular_file(tmp_path):
    d = tmp_path / "adir.py"
    d.mkdir()
    r = run_sith("complete", d, 1, 0, cwd=tmp_path)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_invalid_utf8(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe'\nx\n")
    r = run_sith("complete", p, 2, 1, cwd=tmp_path)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_line_out_of_range(complete):
    r = complete("abc\ndef\n", 10, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_line_zero_out_of_range(complete):
    r = complete("abc\n", 0, 0)
    assert r.returncode == 1


def test_column_out_of_range(complete):
    r = complete("abc\n", 1, 4)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_column_at_end_of_line_is_valid(complete):
    r = complete("abc\n", 1, 3)
    assert r.returncode == 0, r.stderr
    assert isinstance(r.completions, list)
