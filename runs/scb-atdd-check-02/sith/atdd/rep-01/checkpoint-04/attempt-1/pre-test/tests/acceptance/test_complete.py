import json

from conftest import by_name, names, run_sith


# ---------- output format ----------

def test_output_is_compact_json_newline_terminated(comp):
    p = comp.write("pri", "a.py")
    r = run_sith("complete", p, 1, 3)
    assert r.returncode == 0
    assert r.stdout.endswith("\n")
    body = r.stdout[:-1]
    assert "\n" not in body
    data = json.loads(body)
    assert list(data.keys()) == ["completions"]
    assert body == json.dumps(data, separators=(",", ":"))


def test_completion_object_fields(comp):
    c = comp.complete_at_end("pri")
    for item in c:
        assert set(item.keys()) == {"name", "complete", "type", "description"}
        assert item["type"] in {
            "module", "class", "function", "instance", "statement", "param", "keyword"
        }


def test_zero_completions_exit_zero(comp):
    c = comp.complete_at_end("zzqqxxnotaname")
    assert c == []


# ---------- builtins / name completion ----------

def test_builtin_function_and_class(comp):
    c = by_name(comp.complete_at_end("pr"))
    assert c["print"] == {
        "name": "print", "complete": "int", "type": "function",
        "description": "def print(...)",
    }
    assert c["property"] == {
        "name": "property", "complete": "operty", "type": "class",
        "description": "class property",
    }


def test_prefix_filters_names(comp):
    c = comp.complete_at_end("pri")
    for n in names(c):
        assert n.lower().startswith("pri")
    assert "print" in names(c)
    assert "len" not in names(c)


def test_case_insensitive_prefix_complete_by_char_count(comp):
    c = by_name(comp.complete_at_end("PRI"))
    assert "print" in c
    assert c["print"]["complete"] == "nt"


def test_prefix_scans_back_to_identifier_start(comp):
    c = by_name(comp.complete_at_end("x = (pri"))
    assert c["print"]["complete"] == "nt"


def test_cursor_mid_line(comp):
    p = comp.write("pri  # comment\n", "m.py")
    c = by_name(comp.complete(p, 1, 3))
    assert c["print"]["complete"] == "nt"


def test_global_definitions(comp):
    src = (
        "import os\n"
        "my_value = 1\n"
        "def my_func(a, b):\n"
        "    return a\n"
        "class MyClass:\n"
        "    pass\n"
        "my_obj = MyClass()\n"
        "my_unknown = my_func(1, 2) + undefined_thing\n"
        "my"
    )
    c = by_name(comp.complete_at_end(src))
    assert c["my_func"] == {"name": "my_func", "complete": "_func",
                            "type": "function", "description": "def my_func(...)"}
    assert c["MyClass"] == {"name": "MyClass", "complete": "Class",
                            "type": "class", "description": "class MyClass"}
    assert c["my_value"]["type"] == "instance"
    assert c["my_value"]["description"] == "instance of int"
    assert c["my_obj"]["type"] == "instance"
    assert c["my_obj"]["description"] == "instance of MyClass"
    assert c["my_unknown"]["type"] == "statement"
    assert c["my_unknown"]["description"] == "statement"


def test_import_module_name(comp):
    c = by_name(comp.complete_at_end("import os\no"))
    assert c["os"] == {"name": "os", "complete": "s", "type": "module",
                       "description": "module os"}


def test_literal_assignment_descriptions(comp):
    src = "v_s = 'a'\nv_l = [1]\nv_d = {1: 2}\nv_st = {1}\nv_"
    c = by_name(comp.complete_at_end(src))
    assert c["v_s"]["description"] == "instance of str"
    assert c["v_l"]["description"] == "instance of list"
    assert c["v_d"]["description"] == "instance of dict"
    assert c["v_st"]["description"] == "instance of set"


def test_names_defined_after_cursor_not_visible(comp):
    src = "early_name = 1\nea\nearly_late = 2\ndef early_func(): pass\n"
    p = comp.write(src, "m.py")
    c = names(comp.complete(p, 2, 2))
    assert "early_name" in c
    assert "early_late" not in c
    assert "early_func" not in c


def test_local_scope_and_params(comp):
    src = (
        "def outer_fn(param_one):\n"
        "    loc_var = 1\n"
        "    lo"
    )
    c = by_name(comp.complete_at_end(src))
    assert "loc_var" in c
    src2 = (
        "def outer_fn(param_one):\n"
        "    loc_var = 1\n"
        "    para"
    )
    c2 = by_name(comp.complete_at_end(src2))
    assert c2["param_one"]["type"] == "param"
    assert c2["param_one"]["complete"] == "m_one"


def test_locals_not_visible_outside_function(comp):
    src = (
        "def f():\n"
        "    inner_local = 1\n"
        "\n"
        "inner"
    )
    assert "inner_local" not in names(comp.complete_at_end(src))


def test_enclosing_scope(comp):
    src = (
        "glob_name = 0\n"
        "def outer():\n"
        "    encl_var = 1\n"
        "    def inner():\n"
        "        own_var = 2\n"
        "        "
    )
    c = names(comp.complete_at_end(src))
    assert "encl_var" in c
    assert "own_var" in c
    assert "glob_name" in c
    assert "inner" in c
    assert "outer" in c
    assert "print" in c


def test_def_visible_from_its_own_line(comp):
    src = "def recur_fn():\n    rec"
    assert "recur_fn" in names(comp.complete_at_end(src))


# ---------- keywords ----------

def test_keywords_included(comp):
    c = by_name(comp.complete_at_end("whi"))
    assert c["while"] == {"name": "while", "complete": "le", "type": "keyword",
                          "description": "while"}


def test_keywords_after_names_and_sorted(comp):
    c = comp.complete_at_end("im")
    ns = names(c)
    assert "import" in ns
    kinds = [x["type"] for x in c]
    first_kw = kinds.index("keyword")
    assert all(k == "keyword" for k in kinds[first_kw:])
    kws = ns[first_kw:]
    assert kws == sorted(kws, key=str.lower)


def test_empty_prefix_returns_names_and_keywords(comp):
    c = comp.complete_at_end("my_var = 1\n")
    ns = names(c)
    for expected in ("my_var", "print", "len", "def", "class", "return"):
        assert expected in ns


# ---------- ordering ----------

def test_ordering_groups(comp):
    src = (
        "zeta = 1\n"
        "Alpha = 2\n"
        "beta = 3\n"
        "_priv_b = 4\n"
        "_Priv_a = 5\n"
        "__dund__ = 6\n"
        "\n"
    )
    c = comp.complete_at_end(src)
    ns = names(c)
    kinds = [x["type"] for x in c]
    first_kw = kinds.index("keyword")
    non_kw = ns[:first_kw]

    def group(n):
        if n.startswith("__") and n.endswith("__"):
            return 2
        if n.startswith("_"):
            return 1
        return 0

    groups = [group(n) for n in non_kw]
    assert groups == sorted(groups)
    for g in (0, 1, 2):
        members = [n for n in non_kw if group(n) == g]
        assert members == sorted(members, key=str.lower)
    assert ns.index("Alpha") < ns.index("beta") < ns.index("zeta")
    assert ns.index("zeta") < ns.index("_Priv_a") < ns.index("_priv_b")
    assert ns.index("_priv_b") < ns.index("__dund__")


# ---------- fuzzy ----------

def test_fuzzy_matching(comp):
    src = "prt"
    assert "print" not in names(comp.complete_at_end(src))
    c = by_name(comp.complete_at_end(src, fuzzy=True))
    assert "print" in c
    assert "property" in c


def test_fuzzy_case_insensitive_and_ordered(comp):
    src = "some_long_name = 1\nSLN"
    c = names(comp.complete_at_end(src, fuzzy=True))
    assert "some_long_name" in c
    src2 = "some_long_name = 1\nnls"
    assert "some_long_name" not in names(comp.complete_at_end(src2, fuzzy=True))


# ---------- attribute completion ----------

def test_module_attributes(comp):
    c = comp.complete_at_end("import os\nos.")
    ns = names(c)
    assert "path" in ns
    assert "getcwd" in ns
    assert all(not n.startswith("_") for n in ns)
    assert all(x["type"] != "keyword" for x in c)


def test_module_attribute_prefix(comp):
    c = by_name(comp.complete_at_end("import os\nos.getc"))
    assert "getcwd" in c
    assert c["getcwd"]["complete"] == "wd"
    assert c["getcwd"]["type"] == "function"
    assert all(n.lower().startswith("getc") for n in c)


def test_attribute_no_keywords(comp):
    c = names(comp.complete_at_end("import os\nos.i"))
    assert "import" not in c
    assert "if" not in c
    assert "in" not in c


CLASS_SRC = (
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
    "\n"
)


def test_class_attributes_with_inheritance(comp):
    c = by_name(comp.complete_at_end(CLASS_SRC + "Child."))
    for n in ("base_attr", "base_method", "child_attr", "child_method"):
        assert n in c
    assert c["child_method"]["type"] == "function"
    assert "while" not in c


def test_instance_attributes(comp):
    c = by_name(comp.complete_at_end(CLASS_SRC + "obj = Child()\nobj."))
    for n in ("base_attr", "base_method", "child_attr", "child_method", "inst_attr"):
        assert n in c


def test_instance_attribute_prefix(comp):
    c = by_name(comp.complete_at_end(CLASS_SRC + "obj = Child()\nobj.ch"))
    assert set(c) == {"child_attr", "child_method"}
    assert c["child_method"]["complete"] == "ild_method"


def test_str_literal_attributes(comp):
    c = by_name(comp.complete_at_end("'abc'.up"))
    assert "upper" in c
    assert c["upper"]["complete"] == "per"


def test_list_literal_attributes(comp):
    c = names(comp.complete_at_end("[1, 2].app"))
    assert "append" in c


def test_dict_literal_attributes(comp):
    c = names(comp.complete_at_end("{'a': 1}.ke"))
    assert "keys" in c


def test_set_literal_attributes(comp):
    c = names(comp.complete_at_end("{1, 2}.ad"))
    assert "add" in c


def test_variable_bound_to_literal_attributes(comp):
    c = names(comp.complete_at_end("s = 'x'\ns.startsw"))
    assert c == ["startswith"]


# ---------- imports ----------

def test_from_import_kinds(comp):
    src = "from os import path, getcwd\nfrom collections import OrderedDict\n"
    c = by_name(comp.complete_at_end(src + "path"))
    assert c["path"]["type"] == "module"
    c = by_name(comp.complete_at_end(src + "getcw"))
    assert c["getcwd"]["type"] == "function"
    c = by_name(comp.complete_at_end(src + "OrderedD"))
    assert c["OrderedDict"]["type"] == "class"


def test_star_import_installed(comp):
    c = names(comp.complete_at_end("from os import *\ngetcw"))
    assert "getcwd" in c


def test_star_import_local_module(comp):
    comp.write("def helper_func():\n    pass\nHELPER_CONST = 1\n_hidden_helper = 2\n",
               "helpers.py")
    c = by_name(comp.complete_at_end("from helpers import *\nhel"))
    assert "helper_func" in c
    assert c["helper_func"]["type"] == "function"
    assert "HELPER_CONST" in c
    assert "_hidden_helper" not in names(comp.complete_at_end("from helpers import *\n_hid"))


def test_local_module_attributes(comp):
    comp.write("def util_one():\n    pass\nclass UtilClass:\n    pass\n", "utilmod.py")
    c = by_name(comp.complete_at_end("import utilmod\nutilmod."))
    assert c["util_one"]["type"] == "function"
    assert c["UtilClass"]["type"] == "class"


# ---------- syntax tolerance ----------

def test_syntax_error_tolerated(comp):
    src = (
        "good_name = 1\n"
        "def broken(:\n"
        "    pass\n"
        "goo"
    )
    c = names(comp.complete_at_end(src))
    assert "good_name" in c


def test_incomplete_line_tolerated(comp):
    src = "alpha_one = 1\nx = (alpha_"
    c = names(comp.complete_at_end(src))
    assert "alpha_one" in c


# ---------- errors ----------

def test_missing_file(tmp_path):
    r = run_sith("complete", tmp_path / "nope.py", 1, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_directory_not_regular_file(tmp_path):
    r = run_sith("complete", tmp_path, 1, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_invalid_utf8(tmp_path):
    p = tmp_path / "bad.py"
    p.write_bytes(b"x = '\xff\xfe'\n")
    r = run_sith("complete", p, 1, 0)
    assert r.returncode == 1


def test_line_out_of_range(comp):
    p = comp.write("a = 1\nb = 2\n", "m.py")
    r = run_sith("complete", p, 10, 0)
    assert r.returncode == 1
    assert r.stderr.strip()


def test_col_out_of_range(comp):
    p = comp.write("abc\n", "m.py")
    r = run_sith("complete", p, 1, 4)
    assert r.returncode == 1
    r = run_sith("complete", p, 1, 3)
    assert r.returncode == 0


def test_line_zero_out_of_range(comp):
    p = comp.write("abc\n", "m.py")
    r = run_sith("complete", p, 0, 0)
    assert r.returncode == 1
