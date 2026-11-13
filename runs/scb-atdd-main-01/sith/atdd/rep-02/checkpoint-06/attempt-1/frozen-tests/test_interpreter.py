"""Acceptance tests for checkpoint 6: interpreter mode with runtime namespaces."""
import json

from conftest import run_sith


def locate(source, needle, occurrence=1, offset=0):
    idx = -1
    for _ in range(occurrence):
        idx = source.index(needle, idx + 1)
    idx += offset
    line = source.count("\n", 0, idx) + 1
    col = idx - (source.rfind("\n", 0, idx) + 1)
    return line, col


def setup(tmp_path, source, namespaces, name="main.py"):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    ns = tmp_path / "ns.json"
    ns.write_text(json.dumps(namespaces), encoding="utf-8")
    return path, ns


def end_of(source):
    lines = source.split("\n")
    return len(lines), len(lines[-1])


def run_interp(cmd, tmp_path, source, namespaces, line, col, extra_args=()):
    path, ns = setup(tmp_path, source, namespaces)
    args = [cmd, path, line, col, "--interpreter", "--namespaces", ns, *extra_args]
    return run_sith(args, tmp_path)


def ok_json(res):
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


STATIC_SRC = "xylophone = 1\ndef xyfunc(): pass\nxy"


# ---------------------------------------------------------------- complete


def test_complete_merges_runtime_names(tmp_path):
    ns = [{"xyruntime": {"type": "int", "value": "5"}}]
    line, col = end_of(STATIC_SRC)
    data = ok_json(run_interp("complete", tmp_path, STATIC_SRC, ns, line, col))
    by_name = {c["name"]: c for c in data["completions"]}
    assert "xylophone" in by_name
    assert "xyfunc" in by_name
    assert "xyruntime" in by_name
    rt = by_name["xyruntime"]
    assert rt["type"] == "int"
    assert rt["description"] == "int (runtime)"
    assert rt["complete"] == "runtime"


def test_complete_runtime_function_type(tmp_path):
    ns = [{"xyhelper": {"type": "function", "value": "<function xyhelper>"}}]
    line, col = end_of(STATIC_SRC)
    data = ok_json(run_interp("complete", tmp_path, STATIC_SRC, ns, line, col))
    rt = [c for c in data["completions"] if c["name"] == "xyhelper"]
    assert len(rt) == 1
    assert rt[0]["type"] == "function"
    assert rt[0]["description"] == "function (runtime)"


def test_complete_static_has_priority_over_namespace(tmp_path):
    ns = [{"xylophone": {"type": "str", "value": "'hello'"}}]
    line, col = end_of(STATIC_SRC)
    data = ok_json(run_interp("complete", tmp_path, STATIC_SRC, ns, line, col))
    entries = [c for c in data["completions"] if c["name"] == "xylophone"]
    assert len(entries) == 1, entries
    assert entries[0]["description"] != "str (runtime)"
    assert entries[0]["type"] != "str"


def test_complete_first_namespace_wins(tmp_path):
    ns = [
        {"xyshared": {"type": "int", "value": "1"}},
        {"xyshared": {"type": "str", "value": "'a'"}},
    ]
    line, col = end_of(STATIC_SRC)
    data = ok_json(run_interp("complete", tmp_path, STATIC_SRC, ns, line, col))
    entries = [c for c in data["completions"] if c["name"] == "xyshared"]
    assert len(entries) == 1, entries
    assert entries[0]["type"] == "int"
    assert entries[0]["description"] == "int (runtime)"


def test_complete_names_from_multiple_namespaces(tmp_path):
    ns = [
        {"xyone": {"type": "int"}},
        {"xytwo": {"type": "list"}},
    ]
    line, col = end_of(STATIC_SRC)
    data = ok_json(run_interp("complete", tmp_path, STATIC_SRC, ns, line, col))
    by_name = {c["name"]: c for c in data["completions"]}
    assert by_name["xyone"]["description"] == "int (runtime)"
    assert by_name["xytwo"]["description"] == "list (runtime)"
    assert by_name["xytwo"]["type"] == "list"


def test_complete_runtime_name_respects_prefix(tmp_path):
    ns = [{"abcdef": {"type": "int"}, "xyzzy": {"type": "dict"}}]
    line, col = end_of(STATIC_SRC)
    data = ok_json(run_interp("complete", tmp_path, STATIC_SRC, ns, line, col))
    names = [c["name"] for c in data["completions"]]
    assert "abcdef" not in names
    assert "xyzzy" in names


def test_complete_runtime_module_attributes(tmp_path):
    src = "rtmod.ar"
    ns = [{"rtmod": {"type": "module", "module": "rtmod", "attributes": ["array", "arange", "zeros"]}}]
    line, col = end_of(src)
    data = ok_json(run_interp("complete", tmp_path, src, ns, line, col))
    names = [c["name"] for c in data["completions"]]
    assert "array" in names
    assert "arange" in names
    assert "zeros" not in names


# ---------------------------------------------------------------- infer / goto


def test_infer_runtime_fallback(tmp_path):
    src = "print(rt_value)\n"
    ns = [{"rt_value": {"type": "int", "value": "42"}}]
    line, col = locate(src, "rt_value", offset=2)
    data = ok_json(run_interp("infer", tmp_path, src, ns, line, col))
    defs = data["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["type"] == "int"
    assert defs[0]["description"] == "int (runtime)"


def test_infer_static_has_priority(tmp_path):
    src = "rt_value = 1\nprint(rt_value)\n"
    ns = [{"rt_value": {"type": "str", "value": "'x'"}}]
    line, col = locate(src, "rt_value", occurrence=2, offset=2)
    data = ok_json(run_interp("infer", tmp_path, src, ns, line, col))
    defs = data["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["full_name"] == "builtins.int"
    assert defs[0]["description"] != "str (runtime)"


def test_infer_first_namespace_wins(tmp_path):
    src = "print(rt_value)\n"
    ns = [
        {"rt_value": {"type": "list", "value": "[1]"}},
        {"rt_value": {"type": "dict", "value": "{}"}},
    ]
    line, col = locate(src, "rt_value", offset=2)
    data = ok_json(run_interp("infer", tmp_path, src, ns, line, col))
    defs = data["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["type"] == "list"
    assert defs[0]["description"] == "list (runtime)"


def test_goto_runtime_fallback(tmp_path):
    src = "rt_func(1)\n"
    ns = [{"rt_func": {"type": "function", "value": "<function rt_func>"}}]
    line, col = locate(src, "rt_func", offset=2)
    data = ok_json(run_interp("goto", tmp_path, src, ns, line, col))
    defs = data["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["type"] == "function"
    assert defs[0]["description"] == "function (runtime)"


def test_goto_first_namespace_wins(tmp_path):
    src = "rt_func(1)\n"
    ns = [
        {"rt_func": {"type": "function"}},
        {"rt_func": {"type": "class"}},
    ]
    line, col = locate(src, "rt_func", offset=2)
    data = ok_json(run_interp("goto", tmp_path, src, ns, line, col))
    defs = data["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["type"] == "function"
    assert defs[0]["description"] == "function (runtime)"


def test_goto_static_has_priority(tmp_path):
    src = "def rt_func(a):\n    pass\nrt_func(1)\n"
    ns = [{"rt_func": {"type": "int"}}]
    line, col = locate(src, "rt_func", occurrence=2, offset=2)
    data = ok_json(run_interp("goto", tmp_path, src, ns, line, col))
    defs = data["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["line"] == 1
    assert defs[0]["column"] == 4
    assert defs[0]["description"] != "int (runtime)"


def test_infer_unknown_name_not_in_namespace_is_empty(tmp_path):
    src = "print(missing_name)\n"
    ns = [{"other": {"type": "int"}}]
    line, col = locate(src, "missing_name", offset=2)
    data = ok_json(run_interp("infer", tmp_path, src, ns, line, col))
    assert data["definitions"] == []


def test_signatures_accepts_interpreter_flags(tmp_path):
    src = "def foo(a, b):\n    pass\nfoo(1, \n"
    ns = [{"zz": {"type": "int"}}]
    line, col = locate(src, "foo(1, ", offset=7)
    res = run_interp("signatures", tmp_path, src, ns, line, col)
    data = ok_json(res)
    sigs = data["signatures"]
    assert len(sigs) == 1
    assert sigs[0]["name"] == "foo"
    assert sigs[0]["index"] == 1


# ---------------------------------------------------------------- flag handling


def test_interpreter_without_namespaces_matches_normal_mode(tmp_path):
    src = "xylophone = 1\ndef xyfunc(): pass\nprint(xylophone)\nxy"
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    line, col = end_of(src)
    for cmd, l, c in [("complete", line, col), ("infer", 3, 8), ("goto", 3, 8),
                      ("signatures", 3, 6)]:
        normal = run_sith([cmd, path, l, c], tmp_path)
        interp = run_sith([cmd, path, l, c, "--interpreter"], tmp_path)
        assert normal.returncode == 0, normal.stderr
        assert interp.returncode == 0, interp.stderr
        assert interp.stdout == normal.stdout, cmd


def test_namespaces_without_interpreter_is_error(tmp_path):
    path, ns = setup(tmp_path, STATIC_SRC, [{"xyrt": {"type": "int"}}])
    line, col = end_of(STATIC_SRC)
    for cmd in ("complete", "infer", "goto", "signatures"):
        res = run_sith([cmd, path, line, col, "--namespaces", ns], tmp_path)
        assert res.returncode == 1, cmd
        assert res.stderr.strip() != ""
