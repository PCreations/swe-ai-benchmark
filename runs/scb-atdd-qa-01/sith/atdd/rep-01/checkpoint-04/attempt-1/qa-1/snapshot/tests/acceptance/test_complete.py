"""Acceptance tests for `python sith.py complete <file> <line> <col> [--fuzzy]`."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
TIMEOUT = 50

KEYWORDS_SAMPLE = {"def", "class", "import", "return", "while", "for", "if", "lambda"}


def run(args, cwd=None):
    return subprocess.run(
        [sys.executable, SITH] + [str(a) for a in args],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=cwd or ROOT,
    )


def write(tmp_path, source, name="sample.py"):
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def cursor_at_end(source, marker_line=None):
    """Return (line, col) at the end of the last non-empty line (1-based line)."""
    lines = textwrap.dedent(source).split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return len(lines), len(lines[-1])


def complete(tmp_path, source, line=None, col=None, fuzzy=False, name="sample.py"):
    path = write(tmp_path, source, name)
    if line is None:
        line, col = cursor_at_end(source)
    args = ["complete", path, line, col]
    if fuzzy:
        args.append("--fuzzy")
    proc = run(args, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    return data["completions"]


def by_name(comps):
    return {c["name"]: c for c in comps}


def names(comps):
    return [c["name"] for c in comps]


# ---------------------------------------------------------------------------
# Output format
# ---------------------------------------------------------------------------


def test_output_is_compact_single_line_json(tmp_path):
    path = write(tmp_path, "value = 1\nva\n")
    proc = run(["complete", path, 2, 2], cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert out.endswith("\n")
    assert out.count("\n") == 1
    data = json.loads(out)
    assert list(data.keys()) == ["completions"]
    assert json.dumps(data, separators=(",", ":")) == out[:-1]


def test_completion_object_fields(tmp_path):
    comps = complete(tmp_path, "value = 1\nva\n", 2, 2)
    c = by_name(comps)["value"]
    assert set(c.keys()) == {"name", "complete", "type", "description"}
    assert c["complete"] == "lue"


def test_zero_completions_exit_zero(tmp_path):
    comps = complete(tmp_path, "zqxjzqxj\n", 1, 8)
    assert comps == []


# ---------------------------------------------------------------------------
# Name completion
# ---------------------------------------------------------------------------


def test_builtin_print_and_property(tmp_path):
    comps = complete(tmp_path, "pr\n", 1, 2)
    d = by_name(comps)
    assert d["print"] == {
        "name": "print",
        "complete": "int",
        "type": "function",
        "description": "def print(...)",
    }
    assert d["property"] == {
        "name": "property",
        "complete": "operty",
        "type": "class",
        "description": "class property",
    }
    for n in names(comps):
        assert n.lower().startswith("pr")


def test_prefix_filters_and_excludes_non_matching(tmp_path):
    src = """\
    apple = 1
    apricot = 2
    banana = 3
    ap
    """
    comps = complete(tmp_path, src, 4, 2)
    ns = names(comps)
    assert "apple" in ns and "apricot" in ns
    assert "banana" not in ns
    assert all(n.lower().startswith("ap") for n in ns)


def test_prefix_case_insensitive_and_complete_by_char_count(tmp_path):
    src = """\
    my_value = 1
    MY_OTHER = 2
    My
    """
    comps = complete(tmp_path, src, 3, 2)
    d = by_name(comps)
    assert d["my_value"]["complete"] == "_value"
    assert d["MY_OTHER"]["complete"] == "_OTHER"


def test_builtin_case_insensitive_prefix(tmp_path):
    comps = complete(tmp_path, "PRIN\n", 1, 4)
    d = by_name(comps)
    assert d["print"]["complete"] == "t"


def test_prefix_in_middle_of_line(tmp_path):
    src = """\
    counter = 0
    result = foo(cou
    """
    comps = complete(tmp_path, src, 2, len("result = foo(cou"))
    d = by_name(comps)
    assert "counter" in d
    assert d["counter"]["complete"] == "nter"


def test_cursor_mid_identifier_uses_text_before_cursor(tmp_path):
    src = """\
    alpha_one = 1
    alpha_two = 2
    alphabet
    """
    # cursor after "alp" on line 3
    comps = complete(tmp_path, src, 3, 3)
    d = by_name(comps)
    assert "alpha_one" in d and "alpha_two" in d
    assert d["alpha_one"]["complete"] == "ha_one"


def test_name_defined_after_cursor_not_visible(tmp_path):
    src = """\
    early_name = 1

    late_name = 2
    """
    # blank line 2, col 0
    comps = complete(tmp_path, src, 2, 0)
    ns = names(comps)
    assert "early_name" in ns
    assert "late_name" not in ns


def test_def_and_class_visible_and_types(tmp_path):
    src = """\
    def my_func(a, b):
        return a

    class MyClass:
        pass

    my
    """
    comps = complete(tmp_path, src, 7, 2)
    d = by_name(comps)
    assert d["my_func"]["type"] == "function"
    assert d["my_func"]["description"].startswith("def my_func")
    assert d["MyClass"]["type"] == "class"
    assert d["MyClass"]["description"] == "class MyClass"


def test_later_def_not_visible(tmp_path):
    src = """\
    xx_first = 1
    xx
    def xx_later():
        pass
    """
    comps = complete(tmp_path, src, 2, 2)
    ns = names(comps)
    assert "xx_first" in ns
    assert "xx_later" not in ns


def test_assignment_literal_description(tmp_path):
    src = """\
    v_int = 1
    v_str = "s"
    v_list = [1, 2]
    v_dict = {"a": 1}
    v_
    """
    comps = complete(tmp_path, src, 5, 2)
    d = by_name(comps)
    assert d["v_int"]["description"] == "instance of int"
    assert d["v_str"]["description"] == "instance of str"
    assert d["v_list"]["description"] == "instance of list"
    assert d["v_dict"]["description"] == "instance of dict"
    assert d["v_int"]["type"] == "instance"


def test_assignment_constructor_call_description(tmp_path):
    src = """\
    class Widget:
        pass

    w_obj = Widget()
    w_
    """
    comps = complete(tmp_path, src, 5, 2)
    d = by_name(comps)
    assert d["w_obj"]["description"] == "instance of Widget"
    assert d["w_obj"]["type"] == "instance"


def test_unresolvable_assignment_is_statement(tmp_path):
    src = """\
    u_val = some_unknown_thing()
    u_
    """
    comps = complete(tmp_path, src, 2, 2)
    d = by_name(comps)
    assert d["u_val"]["description"] == "statement"


def test_local_scope_and_params_in_function(tmp_path):
    src = """\
    g_global = 1

    def other():
        g_other_local = 5

    def func(g_param):
        g_local = 2
        g_
    """
    comps = complete(tmp_path, src, 8, 6)
    d = by_name(comps)
    assert "g_global" in d
    assert "g_local" in d
    assert "g_param" in d
    assert d["g_param"]["type"] == "param"
    assert "g_other_local" not in d


def test_local_names_not_visible_outside_function(tmp_path):
    src = """\
    def func():
        hidden_local = 2

    hid
    """
    comps = complete(tmp_path, src, 4, 3)
    assert "hidden_local" not in names(comps)


def test_enclosing_scope_closure(tmp_path):
    src = """\
    def outer(o_param):
        o_outer_var = 1
        def inner():
            o_inner_var = 2
            o_
    """
    comps = complete(tmp_path, src, 5, 10)
    ns = names(comps)
    assert "o_outer_var" in ns
    assert "o_inner_var" in ns
    assert "o_param" in ns
    assert "outer" not in ns  # filtered by prefix "o_"


def test_method_scope_sees_self(tmp_path):
    src = """\
    class K:
        def meth(self, s_arg):
            s_loc = 1
            s
    """
    comps = complete(tmp_path, src, 4, 9)
    ns = names(comps)
    assert "self" in ns
    assert "s_arg" in ns
    assert "s_loc" in ns


# ---------------------------------------------------------------------------
# Keywords
# ---------------------------------------------------------------------------


def test_keywords_in_name_completion(tmp_path):
    comps = complete(tmp_path, "whi\n", 1, 3)
    d = by_name(comps)
    assert d["while"] == {
        "name": "while",
        "complete": "le",
        "type": "keyword",
        "description": "while",
    }


def test_empty_prefix_includes_names_builtins_and_keywords(tmp_path):
    src = """\
    my_var = 1

    """
    comps = complete(tmp_path, src, 2, 0)
    ns = set(names(comps))
    assert "my_var" in ns
    assert {"print", "len", "int", "isinstance"} <= ns
    kw = {c["name"] for c in comps if c["type"] == "keyword"}
    assert KEYWORDS_SAMPLE <= kw
    for c in comps:
        assert c["complete"] == c["name"]


def test_keywords_after_names(tmp_path):
    src = "de\n"
    comps = complete(tmp_path, src, 1, 2)
    types = [c["type"] for c in comps]
    assert "keyword" in types
    first_kw = types.index("keyword")
    assert all(t == "keyword" for t in types[first_kw:])
    ns = names(comps)
    assert "def" in ns and "del" in ns
    assert "delattr" in ns
    assert ns.index("delattr") < ns.index("def")


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


def _group(name):
    if name.startswith("__") and name.endswith("__"):
        return 2
    if name.startswith("_"):
        return 1
    return 0


def _check_order(comps):
    non_kw = [c["name"] for c in comps if c["type"] != "keyword"]
    kw = [c["name"] for c in comps if c["type"] == "keyword"]
    types = [c["type"] for c in comps]
    if kw:
        first = types.index("keyword")
        assert all(t == "keyword" for t in types[first:])
    keys = [(_group(n), n.lower()) for n in non_kw]
    assert keys == sorted(keys), non_kw
    assert [k.lower() for k in kw] == sorted(k.lower() for k in kw)


def test_ordering_groups(tmp_path):
    src = """\
    zeta = 1
    Alpha = 2
    beta = 3
    _private_b = 4
    _Private_a = 5
    __dunder__ = 6

    """
    comps = complete(tmp_path, src, 7, 0)
    _check_order(comps)
    ns = names(comps)
    assert ns.index("Alpha") < ns.index("beta") < ns.index("zeta")
    assert ns.index("zeta") < ns.index("_Private_a") < ns.index("_private_b")
    assert ns.index("_private_b") < ns.index("__dunder__")
    assert ns.index("__dunder__") < ns.index("while")


def test_ordering_with_underscore_prefix(tmp_path):
    src = """\
    _b_priv = 1
    _a_priv = 2
    __x__ = 3
    _
    """
    comps = complete(tmp_path, src, 4, 1)
    _check_order(comps)
    ns = names(comps)
    assert ns.index("_a_priv") < ns.index("_b_priv") < ns.index("__x__")


def test_attribute_ordering(tmp_path):
    src = """\
    class C:
        zed = 1
        Abc = 2
        _hid = 3
        def __init__(self):
            pass
    C.
    """
    comps = complete(tmp_path, src, 7, 2)
    _check_order(comps)
    ns = names(comps)
    assert ns.index("Abc") < ns.index("zed") < ns.index("_hid") < ns.index("__init__")


# ---------------------------------------------------------------------------
# Fuzzy matching
# ---------------------------------------------------------------------------


def test_fuzzy_matching(tmp_path):
    src = """\
    my_long_name = 1
    mln
    """
    strict = complete(tmp_path, src, 2, 3)
    assert "my_long_name" not in names(strict)
    fuzzy = complete(tmp_path, src, 2, 3, fuzzy=True)
    assert "my_long_name" in names(fuzzy)


def test_fuzzy_case_insensitive_builtin(tmp_path):
    comps = complete(tmp_path, "PRT\n", 1, 3, fuzzy=True)
    ns = names(comps)
    assert "print" in ns
    for n in ns:
        it = iter(n.lower())
        assert all(ch in it for ch in "prt"), n


def test_fuzzy_requires_order(tmp_path):
    src = """\
    abc_value = 1
    cba
    """
    comps = complete(tmp_path, src, 2, 3, fuzzy=True)
    assert "abc_value" not in names(comps)


def test_fuzzy_attribute(tmp_path):
    src = """\
    class C:
        def do_something(self):
            pass
    C.dsg
    """
    comps = complete(tmp_path, src, 4, 5, fuzzy=True)
    assert "do_something" in names(comps)


# ---------------------------------------------------------------------------
# Attribute completion
# ---------------------------------------------------------------------------


def test_module_attributes(tmp_path):
    src = """\
    import os
    os.
    """
    comps = complete(tmp_path, src, 2, 3)
    ns = names(comps)
    assert "path" in ns
    assert "getcwd" in ns
    assert all(not n.startswith("_") for n in ns)
    assert all(c["type"] != "keyword" for c in comps)


def test_module_attribute_prefix(tmp_path):
    src = """\
    import json
    json.du
    """
    comps = complete(tmp_path, src, 2, 7)
    d = by_name(comps)
    assert "dumps" in d and "dump" in d
    assert d["dumps"]["complete"] == "mps"
    assert "loads" not in d


def test_import_name_is_module(tmp_path):
    src = """\
    import os
    o
    """
    comps = complete(tmp_path, src, 2, 1)
    d = by_name(comps)
    assert d["os"]["type"] == "module"
    assert d["os"]["description"] == "module os"


def test_from_import_types(tmp_path):
    src = """\
    from os import path
    from os.path import join
    from collections import OrderedDict

    """
    comps = complete(tmp_path, src, 4, 0)
    d = by_name(comps)
    assert d["path"]["type"] == "module"
    assert d["join"]["type"] == "function"
    assert d["OrderedDict"]["type"] == "class"


def test_class_attributes_with_inheritance(tmp_path):
    src = """\
    class Base:
        base_attr = 1
        def base_method(self):
            pass

    class Child(Base):
        child_attr = 2
        def child_method(self):
            pass

    Child.
    """
    comps = complete(tmp_path, src, 11, 6)
    ns = names(comps)
    for n in ("base_attr", "base_method", "child_attr", "child_method"):
        assert n in ns
    assert all(c["type"] != "keyword" for c in comps)


def test_instance_attributes_include_init_assignments(tmp_path):
    src = """\
    class Point:
        dims = 2
        def __init__(self, x):
            self.x_coord = x
            self.y_coord = 0
        def norm(self):
            return 0

    p = Point(1)
    p.
    """
    comps = complete(tmp_path, src, 10, 2)
    ns = names(comps)
    for n in ("dims", "x_coord", "y_coord", "norm"):
        assert n in ns


def test_class_does_not_include_instance_init_attrs_filtered(tmp_path):
    src = """\
    class Point:
        def __init__(self):
            self.x_coord = 1
        def x_method(self):
            pass

    p = Point()
    p.x_
    """
    comps = complete(tmp_path, src, 8, 4)
    d = by_name(comps)
    assert "x_coord" in d and "x_method" in d
    assert d["x_coord"]["complete"] == "coord"
    assert d["x_method"]["type"] == "function"


def test_attribute_prefix_no_keywords(tmp_path):
    src = """\
    class C:
        def while_loop(self):
            pass
    C.whi
    """
    comps = complete(tmp_path, src, 4, 5)
    ns = names(comps)
    assert ns == ["while_loop"]


def test_string_literal_attributes(tmp_path):
    comps = complete(tmp_path, '"abc".\n', 1, 6)
    ns = names(comps)
    assert {"upper", "join", "split", "startswith"} <= set(ns)
    assert "append" not in ns


def test_list_literal_attributes(tmp_path):
    comps = complete(tmp_path, "[1, 2].ap\n", 1, 9)
    d = by_name(comps)
    assert "append" in d
    assert d["append"]["complete"] == "pend"


def test_dict_literal_attributes(tmp_path):
    comps = complete(tmp_path, '{"a": 1}.\n', 1, 9)
    ns = names(comps)
    assert {"keys", "values", "items", "get"} <= set(ns)


def test_set_literal_attributes(tmp_path):
    comps = complete(tmp_path, "{1, 2}.\n", 1, 7)
    ns = names(comps)
    assert {"add", "union", "discard"} <= set(ns)
    assert "keys" not in ns


def test_variable_bound_to_literal_attributes(tmp_path):
    src = """\
    text = "hello"
    text.up
    """
    comps = complete(tmp_path, src, 2, 7)
    d = by_name(comps)
    assert "upper" in d
    assert d["upper"]["complete"] == "per"


def test_case_insensitive_attribute_prefix(tmp_path):
    src = """\
    s = "x"
    s.UP
    """
    comps = complete(tmp_path, src, 2, 4)
    d = by_name(comps)
    assert d["upper"]["complete"] == "per"


# ---------------------------------------------------------------------------
# Star imports
# ---------------------------------------------------------------------------


def test_star_import_installed_module(tmp_path):
    src = """\
    from os import *
    getc
    """
    comps = complete(tmp_path, src, 2, 4)
    assert "getcwd" in names(comps)


def test_star_import_local_module(tmp_path):
    (tmp_path / "helpermod.py").write_text(
        "def helper_func():\n    pass\n\nclass HelperClass:\n    pass\n\n_hidden_thing = 1\n",
        encoding="utf-8",
    )
    src = """\
    from helpermod import *

    """
    comps = complete(tmp_path, src, 2, 0)
    d = by_name(comps)
    assert "helper_func" in d
    assert d["helper_func"]["type"] == "function"
    assert "HelperClass" in d
    assert d["HelperClass"]["type"] == "class"
    assert "_hidden_thing" not in d


def test_local_module_attribute(tmp_path):
    (tmp_path / "localmod.py").write_text(
        "def lm_func():\n    pass\n\nLM_CONST = 3\n_lm_private = 1\n",
        encoding="utf-8",
    )
    src = """\
    import localmod
    localmod.
    """
    comps = complete(tmp_path, src, 2, 9)
    ns = names(comps)
    assert "lm_func" in ns
    assert "LM_CONST" in ns
    assert "_lm_private" not in ns


# ---------------------------------------------------------------------------
# Syntax-error tolerance
# ---------------------------------------------------------------------------


def test_syntax_error_tolerated(tmp_path):
    src = """\
    good_name = 1
    def broken(:
        pass
    go
    """
    comps = complete(tmp_path, src, 4, 2)
    assert "good_name" in names(comps)


def test_incomplete_line_at_cursor(tmp_path):
    src = """\
    class Foo:
        bar_attr = 1

    x = (Foo.
    """
    comps = complete(tmp_path, src, 4, 9)
    assert "bar_attr" in names(comps)


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_missing_file(tmp_path):
    proc = run(["complete", tmp_path / "nope.py", 1, 0])
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


def test_directory_is_not_regular_file(tmp_path):
    proc = run(["complete", tmp_path, 1, 0])
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


def test_invalid_utf8(tmp_path):
    path = tmp_path / "bad.py"
    path.write_bytes(b"x = '\xff\xfe'\n")
    proc = run(["complete", path, 1, 0])
    assert proc.returncode == 1


def test_line_out_of_range(tmp_path):
    path = write(tmp_path, "a = 1\nb = 2\n")
    proc = run(["complete", path, 10, 0])
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


def test_column_out_of_range(tmp_path):
    path = write(tmp_path, "a = 1\nb = 2\n")
    proc = run(["complete", path, 1, 6])
    assert proc.returncode == 1


def test_column_at_end_of_line_ok(tmp_path):
    path = write(tmp_path, "abc = 1\nab\n")
    proc = run(["complete", path, 2, 2])
    assert proc.returncode == 0
    assert "abc" in names(json.loads(proc.stdout)["completions"])


def test_syntax_error_recovery_keeps_earlier_definitions(tmp_path):
    src = """\
    class A:
        def m(self):
            self.
    inst = A()
    def broken(
        q = [
    inst.
    """
    comps = complete(tmp_path, src, 7, 5)
    assert "m" in names(comps)
    comps = complete(tmp_path, src, 3, 13)
    assert "m" in names(comps)
