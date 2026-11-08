"""Acceptance tests for checkpoint 6: interpreter mode (--interpreter /
--namespaces), the ``context`` subcommand and global ``--setting`` flags."""

import json

import pytest

from conftest import locate, names, run_sith


def make_project(root, files):
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return root


def run_json(*args, **kw):
    proc = run_sith(*args, **kw)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def write_ns(root, namespaces, name="ns.json"):
    p = root / name
    p.write_text(json.dumps(namespaces), encoding="utf-8")
    return p


def end_pos(src):
    lines = src.split("\n")
    return len(lines), len(lines[-1])


def interp_complete(root, src, namespaces, extra=()):
    path = root / "main.py"
    path.write_text(src, encoding="utf-8")
    ns = write_ns(root, namespaces)
    line, col = end_pos(src)
    data = run_json("complete", path, line, col, "--interpreter", "--namespaces", ns,
                    *extra)
    return data["completions"]


def interp_nav(command, root, src, needle, namespaces, occurrence=-1, offset=0):
    path = root / "main.py"
    path.write_text(src, encoding="utf-8")
    ns = write_ns(root, namespaces)
    line, col = locate(src, needle, occurrence, offset)
    data = run_json(command, path, line, col, "--interpreter", "--namespaces", ns)
    return data["definitions"]


def entries(comps, name):
    return [c for c in comps if c["name"] == name]


# ---------------------------------------------------------------- flag validation


@pytest.mark.parametrize("command", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_is_error(tmp_path, command):
    src = "x = 1\nx\n"
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    ns = write_ns(tmp_path, [{"y": {"type": "int"}}])
    proc = run_sith(command, path, 2, 1, "--namespaces", ns)
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


@pytest.mark.parametrize("command,line,col", [
    ("complete", 7, 2),
    ("infer", 2, 0),
    ("goto", 7, 1),
    ("signatures", 8, 4),
])
def test_interpreter_without_namespaces_matches_normal_mode(tmp_path, command, line, col):
    src = ("import os\nx = 1\ndef foo(a):\n    pass\nclass Foo:\n    pass\n"
           "fo\nfoo(\n")
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    normal = run_sith(command, path, line, col)
    interp = run_sith(command, path, line, col, "--interpreter")
    assert normal.returncode == 0, normal.stderr
    assert interp.returncode == 0, interp.stderr
    assert json.loads(interp.stdout) == json.loads(normal.stdout)


# ---------------------------------------------------------------- completion


def test_complete_runtime_name(tmp_path):
    comps = interp_complete(tmp_path, "rt_va", [{"rt_value": {"type": "int", "value": "42"}}])
    found = entries(comps, "rt_value")
    assert len(found) == 1
    c = found[0]
    assert c["complete"] == "lue"
    assert c["type"] == "int"
    assert c["description"] == "int (runtime)"


def test_complete_merges_static_and_runtime_names(tmp_path):
    src = "zq_static = 1\nzq_"
    comps = interp_complete(tmp_path, src, [{"zq_dynamic": {"type": "list"}}])
    assert "zq_static" in names(comps)
    assert "zq_dynamic" in names(comps)
    dyn = entries(comps, "zq_dynamic")[0]
    assert dyn["description"] == "list (runtime)"
    assert dyn["type"] == "list"
    stat = entries(comps, "zq_static")[0]
    assert stat["description"] != "list (runtime)"


def test_complete_static_has_priority_over_runtime(tmp_path):
    src = "def zq_shared():\n    pass\n\nzq_sh"
    comps = interp_complete(tmp_path, src, [{"zq_shared": {"type": "str"}}])
    found = entries(comps, "zq_shared")
    assert len(found) == 1
    assert found[0]["type"] == "function"
    assert "(runtime)" not in found[0]["description"]


def test_complete_first_namespace_wins(tmp_path):
    comps = interp_complete(tmp_path, "zq_th", [
        {"zq_thing": {"type": "int"}},
        {"zq_thing": {"type": "str"}},
    ])
    found = entries(comps, "zq_thing")
    assert len(found) == 1
    assert found[0]["type"] == "int"
    assert found[0]["description"] == "int (runtime)"


def test_complete_from_later_namespace(tmp_path):
    comps = interp_complete(tmp_path, "zq_", [
        {"zq_first": {"type": "int"}},
        {"zq_second": {"type": "dict"}},
    ])
    assert entries(comps, "zq_first")[0]["description"] == "int (runtime)"
    sec = entries(comps, "zq_second")
    assert len(sec) == 1
    assert sec[0]["type"] == "dict"
    assert sec[0]["description"] == "dict (runtime)"


def test_complete_runtime_module_attributes(tmp_path):
    comps = interp_complete(tmp_path, "zqmod.ar", [
        {"zqmod": {"type": "module", "attributes": ["array", "arange", "zeros"]}},
    ])
    assert "array" in names(comps)
    assert "arange" in names(comps)
    assert "zeros" not in names(comps)


# ---------------------------------------------------------------- infer / goto


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_nav_runtime_fallback(tmp_path, command):
    src = "zq_obj\n"
    defs = interp_nav(command, tmp_path, src, "zq_obj",
                      [{"zq_obj": {"type": "list", "value": "[1, 2]"}}])
    assert len(defs) == 1
    assert defs[0]["type"] == "list"
    assert defs[0]["description"] == "list (runtime)"


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_nav_runtime_first_namespace_wins(tmp_path, command):
    src = "zq_obj\n"
    defs = interp_nav(command, tmp_path, src, "zq_obj", [
        {"other": {"type": "str"}},
        {"zq_obj": {"type": "function"}},
        {"zq_obj": {"type": "int"}},
    ])
    assert len(defs) == 1
    assert defs[0]["type"] == "function"
    assert defs[0]["description"] == "function (runtime)"


def test_infer_static_has_priority(tmp_path):
    src = "zq = 1\nzq\n"
    defs = interp_nav("infer", tmp_path, src, "zq", [{"zq": {"type": "str"}}])
    assert [d["full_name"] for d in defs] == ["builtins.int"]
    assert all("(runtime)" not in d["description"] for d in defs)


def test_goto_static_has_priority(tmp_path):
    src = "def zq():\n    pass\n\nzq\n"
    defs = interp_nav("goto", tmp_path, src, "zq", [{"zq": {"type": "int"}}])
    assert len(defs) == 1
    assert defs[0]["line"] == 1
    assert defs[0]["column"] == 4
    assert defs[0]["type"] == "function"


def test_signatures_interpreter_static_still_works(tmp_path):
    src = "def add(a, b):\n    return a + b\n\nadd(1, "
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    ns = write_ns(tmp_path, [{"add": {"type": "int"}}])
    line, col = end_pos(src)
    data = run_json("signatures", path, line, col, "--interpreter", "--namespaces", ns)
    sigs = data["signatures"]
    assert len(sigs) == 1
    assert sigs[0]["name"] == "add"
    assert sigs[0]["params"] == ["a", "b"]
    assert sigs[0]["index"] == 1


# ---------------------------------------------------------------- context


CONTEXT_SRC = (
    "class Outer:\n"
    "    class Inner:\n"
    "        def method(self):\n"
    "            x = 1\n"
    "            return x\n"
    "\n"
    "def top():\n"
    "    def nested():\n"
    "        pass\n"
    "    return nested\n"
    "\n"
    "y = 2\n"
)


def context_at(tmp_path, line, col):
    path = tmp_path / "main.py"
    path.write_text(CONTEXT_SRC, encoding="utf-8")
    data = run_json("context", path, line, col, "--project", tmp_path)
    assert isinstance(data["context"], list)
    return data["context"]


def test_context_module_level_is_empty(tmp_path):
    assert context_at(tmp_path, 12, 0) == []


def test_context_nested_class_method(tmp_path):
    ctx = context_at(tmp_path, 4, 12)
    assert [(c["name"], c["type"]) for c in ctx] == [
        ("Outer", "class"), ("Inner", "class"), ("method", "function")]
    assert [c["line"] for c in ctx] == [1, 2, 3]
    assert [c["column"] for c in ctx] == [6, 10, 12]


def test_context_nested_function(tmp_path):
    ctx = context_at(tmp_path, 9, 8)
    assert [(c["name"], c["type"], c["line"], c["column"]) for c in ctx] == [
        ("top", "function", 7, 4), ("nested", "function", 8, 8)]


def test_context_function_body_outside_nested(tmp_path):
    ctx = context_at(tmp_path, 10, 4)
    assert [(c["name"], c["type"]) for c in ctx] == [("top", "function")]


# ---------------------------------------------------------------- settings


SETTINGS_SRC = ("zq_var = 1\ndef zq_func(a):\n    pass\nclass Zq_Cls:\n    pass\nzq_")


def complete_settings(tmp_path, *settings):
    path = tmp_path / "main.py"
    path.write_text(SETTINGS_SRC, encoding="utf-8")
    line, col = end_pos(SETTINGS_SRC)
    args = []
    for s in settings:
        args += ["--setting", s]
    return run_sith("complete", path, line, col, *args)


def test_setting_add_bracket(tmp_path):
    proc = complete_settings(tmp_path, "add_bracket=true")
    assert proc.returncode == 0, proc.stderr
    comps = json.loads(proc.stdout)["completions"]
    assert entries(comps, "zq_func")[0]["complete"] == "func("
    assert entries(comps, "Zq_Cls")[0]["complete"] == "Cls("
    assert entries(comps, "zq_var")[0]["complete"] == "var"


def test_setting_add_bracket_default_off(tmp_path):
    proc = complete_settings(tmp_path)
    assert proc.returncode == 0, proc.stderr
    comps = json.loads(proc.stdout)["completions"]
    assert entries(comps, "zq_func")[0]["complete"] == "func"
    assert entries(comps, "Zq_Cls")[0]["complete"] == "Cls"


def test_setting_case_insensitive_default_true(tmp_path):
    proc = complete_settings(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "Zq_Cls" in names(json.loads(proc.stdout)["completions"])


def test_setting_case_insensitive_false(tmp_path):
    proc = complete_settings(tmp_path, "case_insensitive=false")
    assert proc.returncode == 0, proc.stderr
    got = names(json.loads(proc.stdout)["completions"])
    assert "Zq_Cls" not in got
    assert "zq_func" in got and "zq_var" in got


def test_setting_boolean_case_insensitive_values(tmp_path):
    proc = complete_settings(tmp_path, "add_bracket=TRUE", "case_insensitive=False")
    assert proc.returncode == 0, proc.stderr
    comps = json.loads(proc.stdout)["completions"]
    assert entries(comps, "zq_func")[0]["complete"] == "func("
    assert "Zq_Cls" not in names(comps)


def test_setting_invalid_name_is_error(tmp_path):
    proc = complete_settings(tmp_path, "no_such_setting=true")
    assert proc.returncode == 1


def test_setting_invalid_value_is_error(tmp_path):
    proc = complete_settings(tmp_path, "add_bracket=maybe")
    assert proc.returncode == 1


def test_setting_malformed_is_error(tmp_path):
    proc = complete_settings(tmp_path, "add_bracket")
    assert proc.returncode == 1


def test_setting_dynamic_params_false(tmp_path):
    src = "def double(x):\n    return x\n\ndouble(42)\n"
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    line, col = locate(src, "return x", offset=7)
    on = run_json("infer", path, line, col, "--setting", "dynamic_params=true")
    assert [d["full_name"] for d in on["definitions"]] == ["builtins.int"]
    off = run_json("infer", path, line, col, "--setting", "dynamic_params=false")
    assert off["definitions"] == []


def test_setting_dynamic_params_false_keeps_annotations(tmp_path):
    src = "def f(x: str):\n    return x\n\nf(42)\n"
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    line, col = locate(src, "return x", offset=7)
    data = run_json("infer", path, line, col, "--setting", "dynamic_params=false")
    assert [d["full_name"] for d in data["definitions"]] == ["builtins.str"]


@pytest.mark.parametrize("args", [
    ("names", "{file}"),
    ("search", "zq_func", "--project", "{root}"),
    ("goto", "{file}", 2, 4),
    ("signatures", "{file}", 6, 0),
    ("context", "{file}", 3, 4),
])
def test_setting_accepted_by_other_commands(tmp_path, args):
    path = tmp_path / "main.py"
    path.write_text(SETTINGS_SRC, encoding="utf-8")
    real = [str(a).format(file=path, root=tmp_path) for a in args]
    proc = run_sith(*real, "--setting", "add_bracket=true")
    assert proc.returncode == 0, proc.stderr
    json.loads(proc.stdout)
