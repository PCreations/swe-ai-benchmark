import keyword

from conftest import by_name, names


def test_spec_example_exact_output(sith):
    r = sith.complete_raw("pr<|>")
    assert r.returncode == 0, r.stderr
    # Case-insensitive matching also picks up ProcessLookupError, which sorts
    # between print and property (case-insensitive alphabetical order).
    assert r.stdout == (
        b'{"completions":[{"name":"print","complete":"rint","type":"function",'
        b'"description":"def print(...)"},'
        b'{"name":"ProcessLookupError","complete":"ocessLookupError","type":"class",'
        b'"description":"class ProcessLookupError"},'
        b'{"name":"property","complete":"roperty",'
        b'"type":"class","description":"class property"}]}\n'
    )


def test_global_def_class_and_import(sith):
    src = (
        "import os\n"
        "def my_func(a):\n"
        "    pass\n"
        "class MyClass:\n"
        "    pass\n"
        "my<|>\n"
    )
    comps = sith.complete(src)
    # alphabetical case-insensitive: "my_func" vs "myclass" -> '_' (0x5f) < 'c' (0x63)
    assert names(comps) == ["my_func", "MyClass"]
    f = by_name(comps, "my_func")
    assert f == {"name": "my_func", "complete": "_func", "type": "function",
                 "description": "def my_func(...)"}
    c = by_name(comps, "MyClass")
    assert c == {"name": "MyClass", "complete": "Class", "type": "class",
                 "description": "class MyClass"}


def test_import_module_entry(sith):
    comps = sith.complete("import os\nos<|>\n")
    o = by_name(comps, "os")
    assert o["type"] == "module"
    assert o["description"] == "module os"
    assert o["complete"] == ""


def test_assignment_literal_description(sith):
    src = "alpha_int = 1\nalpha_str = 'x'\nalpha_list = [1]\nalpha_dict = {}\nalpha<|>\n"
    comps = sith.complete(src)
    assert by_name(comps, "alpha_int")["description"] == "instance of int"
    assert by_name(comps, "alpha_str")["description"] == "instance of str"
    assert by_name(comps, "alpha_list")["description"] == "instance of list"
    assert by_name(comps, "alpha_dict")["description"] == "instance of dict"


def test_assignment_constructor_description(sith):
    src = "class Foo:\n    pass\nfoo_obj = Foo()\nfoo_o<|>\n"
    comps = sith.complete(src)
    assert by_name(comps, "foo_obj")["description"] == "instance of Foo"


def test_names_defined_after_cursor_not_visible(sith):
    src = "early_var = 1\nearly<|>\nearly_late = 2\ndef early_fn():\n    pass\n"
    comps = sith.complete(src)
    assert "early_var" in names(comps)
    assert "early_late" not in names(comps)
    assert "early_fn" not in names(comps)


def test_local_scope_and_params(sith):
    src = (
        "def outer_fn(param_one):\n"
        "    param_local = 1\n"
        "    param<|>\n"
    )
    comps = sith.complete(src)
    assert "param_one" in names(comps)
    assert "param_local" in names(comps)
    assert by_name(comps, "param_one")["type"] == "param"


def test_local_defined_after_cursor_not_visible(sith):
    src = (
        "def f():\n"
        "    zz_before = 1\n"
        "    zz<|>\n"
        "    zz_after = 2\n"
    )
    assert names(sith.complete(src)) == ["zz_before"]


def test_enclosing_scope_visible_in_nested_function(sith):
    src = (
        "zz_global = 0\n"
        "def outer():\n"
        "    zz_outer = 1\n"
        "    def inner(zz_arg):\n"
        "        zz_inner = 2\n"
        "        zz<|>\n"
    )
    got = set(names(sith.complete(src)))
    assert {"zz_global", "zz_outer", "zz_arg", "zz_inner"} <= got


def test_function_locals_not_visible_at_module_level(sith):
    src = "def f():\n    zz_hidden = 1\nzz_shown = 2\nzz<|>\n"
    assert names(sith.complete(src)) == ["zz_shown"]


def test_builtins_visible(sith):
    comps = sith.complete("len<|>")
    assert by_name(comps, "len")["complete"] == ""
    assert by_name(comps, "len")["type"] == "function"
    comps = sith.complete("ValueE<|>")
    assert by_name(comps, "ValueError")["type"] == "class"


def test_prefix_case_insensitive_complete_by_char_count(sith):
    comps = sith.complete("PRI<|>")
    p = by_name(comps, "print")
    assert p["complete"] == "nt"


def test_prefix_mid_line(sith):
    src = "zz_value = 1\nresult = zz_v<|>\n"
    comps = sith.complete(src)
    assert names(comps) == ["zz_value"]
    assert comps[0]["complete"] == "alue"


def test_fuzzy_matching(sith):
    src = "zz_alpha_beta = 1\nzz_gamma = 2\nzab<|>\n"
    assert "zz_alpha_beta" not in names(sith.complete(src))
    fuzzy = names(sith.complete(src, "--fuzzy"))
    assert "zz_alpha_beta" in fuzzy
    assert "zz_gamma" not in fuzzy


def test_fuzzy_is_case_insensitive(sith):
    src = "ZzAlphaBeta = 1\nzab<|>\n"
    assert "ZzAlphaBeta" in names(sith.complete(src, "--fuzzy"))


def test_keywords_included_with_prefix(sith):
    comps = sith.complete("whi<|>")
    w = by_name(comps, "while")
    assert w == {"name": "while", "complete": "le", "type": "keyword", "description": "while"}


def test_empty_prefix_includes_names_and_keywords(sith):
    comps = sith.complete("zz_top = 1\n<|>\n")
    got = names(comps)
    assert "zz_top" in got
    assert "print" in got
    for kw in ("def", "class", "return", "import", "while"):
        assert kw in got
    for c in comps:
        assert c["complete"] == c["name"]


def test_ordering_groups(sith):
    src = "banana = 1\nApple = 2\n_zeta = 3\n_Alpha = 4\n__dunder__ = 5\n<|>\n"
    comps = sith.complete(src)
    kws = set(keyword.kwlist) | set(keyword.softkwlist)
    nonkw = [c["name"] for c in comps if c["type"] != "keyword"]
    kw = [c["name"] for c in comps if c["type"] == "keyword"]
    # keywords come after all names
    types = [c["type"] for c in comps]
    first_kw = types.index("keyword")
    assert all(t == "keyword" for t in types[first_kw:])
    assert kw == sorted(kw, key=str.lower)
    assert set(kw) <= kws

    def group(n):
        if n.startswith("__") and n.endswith("__"):
            return 2
        if n.startswith("_"):
            return 1
        return 0

    groups = [group(n) for n in nonkw]
    assert groups == sorted(groups)
    for g in (0, 1, 2):
        members = [n for n in nonkw if group(n) == g]
        assert members == sorted(members, key=str.lower)
    i = nonkw.index
    assert i("Apple") < i("banana") < i("_Alpha") < i("_zeta") < i("__dunder__")


def test_from_import_types(sith):
    src = (
        "from os.path import join as zz_join\n"
        "from collections import OrderedDict as zz_od\n"
        "import json as zz_json\n"
        "zz<|>\n"
    )
    comps = sith.complete(src)
    assert by_name(comps, "zz_join")["type"] == "function"
    assert by_name(comps, "zz_od")["type"] == "class"
    assert by_name(comps, "zz_json")["type"] == "module"


def test_star_import_installed_module(sith):
    comps = sith.complete("from os import *\ngetcw<|>\n")
    assert "getcwd" in names(comps)


def test_star_import_local_module(sith):
    sith.write("helper_mod.py", "def zz_helper():\n    pass\nclass ZzKlass:\n    pass\n_zz_private = 1\n")
    comps = sith.complete("from helper_mod import *\nzz<|>\n")
    got = names(comps)
    assert "zz_helper" in got
    assert "ZzKlass" in got
    assert by_name(comps, "zz_helper")["type"] == "function"
    assert by_name(comps, "ZzKlass")["type"] == "class"
    comps = sith.complete("from helper_mod import *\n_zz<|>\n")
    assert "_zz_private" not in names(comps)


def test_syntax_error_tolerated(sith):
    src = (
        "zz_ok = 1\n"
        "def zz_fn(:\n"
        "    pass\n"
        "zz<|>\n"
    )
    r = sith.complete_raw(src)
    assert r.returncode == 0, r.stderr
    import json
    got = [c["name"] for c in json.loads(r.stdout)["completions"]]
    assert "zz_ok" in got


def test_syntax_error_incomplete_line_at_cursor(sith):
    src = "zz_ok = 1\nx = (zz<|>\n"
    r = sith.complete_raw(src)
    assert r.returncode == 0, r.stderr
    import json
    got = [c["name"] for c in json.loads(r.stdout)["completions"]]
    assert "zz_ok" in got
