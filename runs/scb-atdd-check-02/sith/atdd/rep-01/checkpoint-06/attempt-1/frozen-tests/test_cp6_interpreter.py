"""Acceptance tests for interpreter mode (checkpoint 6)."""
from cp6_helpers import (at, at_end, by_name, ok_json, run_sith,
                         write_namespaces)


def ns_file(tmp_path, namespaces):
    return write_namespaces(tmp_path / "ns.json", namespaces)


def interp(*args, ns):
    return ok_json(run_sith(*args, "--interpreter", "--namespaces", ns))


# --------------------------------------------------------------- completion

def test_complete_includes_runtime_names(tmp_path):
    ns = ns_file(tmp_path, [{"runtime_count": {"type": "int", "value": "3"}}])
    p, line, col = at_end(tmp_path, "import os\nrunt")
    comps = interp("complete", p, line, col, ns=ns)["completions"]
    c = by_name(comps)
    assert "runtime_count" in c
    assert c["runtime_count"]["type"] == "int"
    assert c["runtime_count"]["description"] == "int (runtime)"
    assert c["runtime_count"]["complete"] == "ime_count"


def test_complete_merges_static_and_runtime(tmp_path):
    ns = ns_file(tmp_path, [{"zz_runtime": {"type": "str", "value": "'a'"}}])
    p, line, col = at_end(tmp_path, "zz_static = 1\nzz_")
    comps = interp("complete", p, line, col, ns=ns)["completions"]
    names = [c["name"] for c in comps]
    assert "zz_static" in names
    assert "zz_runtime" in names


def test_complete_runtime_names_filtered_by_prefix(tmp_path):
    ns = ns_file(tmp_path, [{"qq_alpha": {"type": "int"},
                             "other_beta": {"type": "int"}}])
    p, line, col = at_end(tmp_path, "qq_")
    comps = interp("complete", p, line, col, ns=ns)["completions"]
    names = [c["name"] for c in comps]
    assert "qq_alpha" in names
    assert "other_beta" not in names


def test_complete_static_has_priority(tmp_path):
    ns = ns_file(tmp_path, [{"zz_shared": {"type": "str", "value": "'x'"}}])
    p, line, col = at_end(tmp_path, "def zz_shared():\n    pass\nzz_sh")
    comps = interp("complete", p, line, col, ns=ns)["completions"]
    matches = [c for c in comps if c["name"] == "zz_shared"]
    assert len(matches) == 1
    assert matches[0]["type"] == "function"
    assert matches[0]["description"] != "str (runtime)"


def test_complete_first_namespace_wins(tmp_path):
    ns = ns_file(tmp_path, [
        {"zz_dup": {"type": "int", "value": "1"}},
        {"zz_dup": {"type": "list", "value": "[]"}},
    ])
    p, line, col = at_end(tmp_path, "zz_d")
    comps = interp("complete", p, line, col, ns=ns)["completions"]
    matches = [c for c in comps if c["name"] == "zz_dup"]
    assert len(matches) == 1
    assert matches[0]["type"] == "int"
    assert matches[0]["description"] == "int (runtime)"


def test_complete_names_from_later_namespace(tmp_path):
    ns = ns_file(tmp_path, [
        {"zz_one": {"type": "int"}},
        {"zz_two": {"type": "dict"}},
    ])
    p, line, col = at_end(tmp_path, "zz_")
    c = by_name(interp("complete", p, line, col, ns=ns)["completions"])
    assert c["zz_one"]["description"] == "int (runtime)"
    assert c["zz_two"]["type"] == "dict"
    assert c["zz_two"]["description"] == "dict (runtime)"


def test_complete_runtime_module_attributes(tmp_path):
    ns = ns_file(tmp_path, [{"rtmod": {"type": "module", "module": "rtmod",
                                       "attributes": ["alpha_fn", "beta"]}}])
    p, line, col = at_end(tmp_path, "rtmod.")
    comps = interp("complete", p, line, col, ns=ns)["completions"]
    names = [c["name"] for c in comps]
    assert "alpha_fn" in names
    assert "beta" in names


# ------------------------------------------------------------ infer / goto

def _check_runtime_def(defs, name, typ):
    assert len(defs) == 1, defs
    d = defs[0]
    assert d["name"] == name
    assert d["type"] == typ
    assert d["description"] == "%s (runtime)" % typ


def test_infer_runtime_fallback(tmp_path):
    ns = ns_file(tmp_path, [{"rt_value": {"type": "int", "value": "42"}}])
    p, line, col = at(tmp_path, "print(rt_value)\n", "rt_value", offset=2)
    defs = interp("infer", p, line, col, ns=ns)["definitions"]
    _check_runtime_def(defs, "rt_value", "int")


def test_goto_runtime_fallback(tmp_path):
    ns = ns_file(tmp_path, [{"rt_func": {"type": "function",
                                         "value": "<function rt_func>"}}])
    p, line, col = at(tmp_path, "rt_func()\n", "rt_func", offset=1)
    defs = interp("goto", p, line, col, ns=ns)["definitions"]
    _check_runtime_def(defs, "rt_func", "function")


def test_infer_first_namespace_wins(tmp_path):
    ns = ns_file(tmp_path, [
        {"rt_dup": {"type": "str", "value": "'a'"}},
        {"rt_dup": {"type": "int", "value": "1"}},
    ])
    p, line, col = at(tmp_path, "rt_dup\n", "rt_dup", offset=1)
    defs = interp("infer", p, line, col, ns=ns)["definitions"]
    _check_runtime_def(defs, "rt_dup", "str")


def test_goto_first_namespace_wins(tmp_path):
    ns = ns_file(tmp_path, [
        {"rt_dup": {"type": "class"}},
        {"rt_dup": {"type": "int"}},
    ])
    p, line, col = at(tmp_path, "rt_dup\n", "rt_dup", offset=1)
    defs = interp("goto", p, line, col, ns=ns)["definitions"]
    _check_runtime_def(defs, "rt_dup", "class")


def test_infer_static_has_priority(tmp_path):
    ns = ns_file(tmp_path, [{"x": {"type": "str", "value": "'s'"}}])
    src = "x = 1\nx\n"
    p, line, col = at(tmp_path, src, "x", occurrence=-1)
    defs = interp("infer", p, line, col, ns=ns)["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "int"
    assert defs[0]["description"] != "str (runtime)"


def test_goto_static_has_priority(tmp_path):
    ns = ns_file(tmp_path, [{"helper": {"type": "int"}}])
    src = "def helper():\n    pass\nhelper()\n"
    p, line, col = at(tmp_path, src, "helper()", offset=1)
    defs = interp("goto", p, line, col, ns=ns)["definitions"]
    assert len(defs) == 1
    assert defs[0]["type"] == "function"
    assert defs[0]["line"] == 1
    assert defs[0]["column"] == 4


def test_infer_unknown_without_namespace_entry_is_empty(tmp_path):
    ns = ns_file(tmp_path, [{"something_else": {"type": "int"}}])
    p, line, col = at(tmp_path, "nothing_here\n", "nothing_here", offset=1)
    assert interp("infer", p, line, col, ns=ns)["definitions"] == []


# ------------------------------------------------------------ signatures

def test_signatures_accepts_interpreter(tmp_path):
    ns = ns_file(tmp_path, [{"unused": {"type": "int"}}])
    src = "def add(a, b):\n    return a + b\nadd(1, 2)\n"
    p, line, col = at(tmp_path, src, "2)")
    sigs = interp("signatures", p, line, col, ns=ns)["signatures"]
    assert len(sigs) == 1
    assert sigs[0]["name"] == "add"


# ------------------------------------------------------------ flag rules

def test_interpreter_without_namespaces_matches_normal(tmp_path):
    src = "import os\ndef foo_fn(a):\n    return a\nfoo_fn(1)\nfo"
    p, line, col = at_end(tmp_path, src)
    normal = run_sith("complete", p, line, col)
    inter = run_sith("complete", p, line, col, "--interpreter")
    assert normal.returncode == 0 and inter.returncode == 0
    assert inter.stdout == normal.stdout
    for cmd, needle in (("infer", "foo_fn(1)"), ("goto", "foo_fn(1)")):
        line2, col2 = 4, 1
        a = run_sith(cmd, p, line2, col2)
        b = run_sith(cmd, p, line2, col2, "--interpreter")
        assert a.returncode == 0 and b.returncode == 0
        assert a.stdout == b.stdout


def test_namespaces_without_interpreter_fails(tmp_path):
    ns = ns_file(tmp_path, [{"a": {"type": "int"}}])
    p, line, col = at_end(tmp_path, "a")
    for cmd in ("complete", "infer", "goto", "signatures"):
        r = run_sith(cmd, p, line, col, "--namespaces", ns)
        assert r.returncode == 1, (cmd, r.stdout)
        assert r.stderr.strip() != ""
