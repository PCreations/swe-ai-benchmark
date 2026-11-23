"""Checkpoint 6 acceptance tests: interpreter mode (--interpreter /
--namespaces), env commands, project configuration, `context`, and
global --setting flags."""
import json
import os
import platform
import subprocess
import sys
import textwrap
import venv

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
TIMEOUT = 50

DEF_FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
              "description", "docstring"}
ENV_FIELDS = {"executable", "version", "is_virtualenv"}
CTX_FIELDS = {"name", "type", "line", "column"}


def run(args, cwd):
    return subprocess.run(
        [sys.executable, SITH] + [str(a) for a in args],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(cwd),
        stdin=subprocess.DEVNULL,
    )


def run_json(args, cwd):
    proc = run(args, cwd)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def write(directory, source, name="sample.py"):
    path = directory.joinpath(*name.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def end_pos(path):
    lines = path.read_text(encoding="utf-8").split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return len(lines), len(lines[-1])


def locate(path, line, token, occurrence=0, offset=0):
    text = path.read_text(encoding="utf-8").split("\n")[line - 1]
    col = -1
    for _ in range(occurrence + 1):
        col = text.index(token, col + 1)
    return col + offset


def write_ns(directory, namespaces, name="ns.json"):
    p = directory / name
    p.write_text(json.dumps(namespaces), encoding="utf-8")
    return p


def by_name(comps):
    return {c["name"]: c for c in comps}


def extract_list(data, key):
    if isinstance(data, list):
        return data
    assert isinstance(data, dict), data
    if key in data:
        return data[key]
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def extract_obj(data, required):
    """`env info` result: either the object itself, or a single wrapped one."""
    if isinstance(data, dict) and required <= set(data):
        return data
    if isinstance(data, dict) and len(data) == 1:
        inner = next(iter(data.values()))
        if isinstance(inner, dict):
            return inner
    raise AssertionError(data)


def vtuple(v):
    out = []
    for part in v.split("."):
        digits = ""
        for ch in part:
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
    return tuple(out)


# ---------------------------------------------------------------------------
# Interpreter mode
# ---------------------------------------------------------------------------

def test_interpreter_complete_runtime_name(tmp_path):
    path = write(tmp_path, "my_static = 1\nx = my_\n")
    ns = write_ns(tmp_path, [{"my_runtime": {"type": "int", "value": "42"}}])
    line, col = end_pos(path)
    data = run_json(["complete", path, line, col, "--interpreter",
                     "--namespaces", ns], tmp_path)
    d = by_name(data["completions"])
    assert "my_runtime" in d
    assert "my_static" in d
    assert d["my_runtime"]["type"] == "int"
    assert d["my_runtime"]["description"] == "int (runtime)"
    assert d["my_runtime"]["complete"] == "runtime"


def test_runtime_names_absent_without_interpreter_flag(tmp_path):
    path = write(tmp_path, "x = my_\n")
    line, col = end_pos(path)
    data = run_json(["complete", path, line, col], tmp_path)
    assert "my_runtime" not in by_name(data["completions"])


def test_interpreter_complete_static_has_priority(tmp_path):
    path = write(tmp_path, "def shadow_fn():\n    pass\nshadow_\n")
    ns = write_ns(tmp_path, [{"shadow_fn": {"type": "str"}}])
    line, col = end_pos(path)
    data = run_json(["complete", path, line, col, "--interpreter",
                     "--namespaces", ns], tmp_path)
    comps = [c for c in data["completions"] if c["name"] == "shadow_fn"]
    assert len(comps) == 1
    assert comps[0]["type"] == "function"
    assert comps[0]["description"] != "str (runtime)"


def test_interpreter_complete_first_namespace_wins(tmp_path):
    path = write(tmp_path, "shared_\n")
    ns = write_ns(tmp_path, [{"shared_obj": {"type": "list"}},
                             {"shared_obj": {"type": "str"},
                              "shared_two": {"type": "dict"}}])
    line, col = end_pos(path)
    data = run_json(["complete", path, line, col, "--interpreter",
                     "--namespaces", ns], tmp_path)
    comps = [c for c in data["completions"] if c["name"] == "shared_obj"]
    assert len(comps) == 1
    assert comps[0]["type"] == "list"
    assert comps[0]["description"] == "list (runtime)"
    d = by_name(data["completions"])
    assert d["shared_two"]["type"] == "dict"
    assert d["shared_two"]["description"] == "dict (runtime)"


def test_interpreter_infer_runtime_only_symbol(tmp_path):
    path = write(tmp_path, "rt_obj\n")
    ns = write_ns(tmp_path, [{"rt_obj": {"type": "dict", "value": "{}"}}])
    data = run_json(["infer", path, 1, 2, "--interpreter",
                     "--namespaces", ns], tmp_path)
    defs = data["definitions"]
    assert len(defs) == 1
    assert set(defs[0]) == DEF_FIELDS
    assert defs[0]["type"] == "dict"
    assert defs[0]["description"] == "dict (runtime)"


def test_interpreter_goto_runtime_only_symbol(tmp_path):
    path = write(tmp_path, "rt_func\n")
    ns = write_ns(tmp_path, [{"rt_func": {"type": "function",
                                          "module": "mymod"}}])
    data = run_json(["goto", path, 1, 2, "--interpreter",
                     "--namespaces", ns], tmp_path)
    defs = data["definitions"]
    assert len(defs) == 1
    assert set(defs[0]) == DEF_FIELDS
    assert defs[0]["type"] == "function"
    assert defs[0]["description"] == "function (runtime)"


def test_interpreter_infer_first_namespace_wins(tmp_path):
    path = write(tmp_path, "dup_name\n")
    ns = write_ns(tmp_path, [{"dup_name": {"type": "list"}},
                             {"dup_name": {"type": "str"}}])
    for cmd in ("infer", "goto"):
        data = run_json([cmd, path, 1, 3, "--interpreter",
                         "--namespaces", ns], tmp_path)
        defs = data["definitions"]
        assert len(defs) == 1, (cmd, defs)
        assert defs[0]["type"] == "list"
        assert defs[0]["description"] == "list (runtime)"


def test_interpreter_infer_static_has_priority(tmp_path):
    path = write(tmp_path, "class Foo:\n    pass\nfoo = Foo()\nfoo\n")
    ns = write_ns(tmp_path, [{"foo": {"type": "str"}}])
    normal = run_json(["infer", path, 4, 1], tmp_path)
    interp = run_json(["infer", path, 4, 1, "--interpreter",
                       "--namespaces", ns], tmp_path)
    assert interp == normal
    assert interp["definitions"][0]["name"] == "Foo"


def test_infer_runtime_symbol_without_interpreter_is_empty(tmp_path):
    path = write(tmp_path, "rt_obj\n")
    data = run_json(["infer", path, 1, 2], tmp_path)
    assert data["definitions"] == []


@pytest.mark.parametrize("cmd,src,line,col", [
    ("complete", "import os\nvalue = 1\nva", 3, 2),
    ("infer", "class A:\n    pass\na = A()\na\n", 4, 0),
    ("goto", "def f():\n    pass\nf()\n", 3, 0),
    ("signatures", "def f(a, b):\n    pass\nf(1, \n", 3, 5),
])
def test_interpreter_without_namespaces_matches_normal(tmp_path, cmd, src,
                                                       line, col):
    path = write(tmp_path, src)
    normal = run([cmd, path, line, col], tmp_path)
    interp = run([cmd, path, line, col, "--interpreter"], tmp_path)
    assert normal.returncode == 0, normal.stderr
    assert interp.returncode == 0, interp.stderr
    assert interp.stdout == normal.stdout


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_is_error(tmp_path, cmd):
    path = write(tmp_path, "x = 1\nx\n")
    ns = write_ns(tmp_path, [{"y": {"type": "int"}}])
    proc = run([cmd, path, 2, 1, "--namespaces", ns], tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


def test_interpreter_signatures_accepts_namespaces(tmp_path):
    path = write(tmp_path, "def f(a, b):\n    pass\nf(1, \n")
    ns = write_ns(tmp_path, [{"z": {"type": "int"}}])
    data = run_json(["signatures", path, 3, 5, "--interpreter",
                     "--namespaces", ns], tmp_path)
    sigs = data["signatures"]
    assert len(sigs) == 1
    assert sigs[0]["name"] == "f"
    assert sigs[0]["index"] == 1


# ---------------------------------------------------------------------------
# env commands
# ---------------------------------------------------------------------------

def test_env_info_current_python(tmp_path):
    data = run_json(["env", "info", sys.executable], tmp_path)
    info = extract_obj(data, {"executable", "version"})
    assert ENV_FIELDS | {"prefix", "sys_path"} <= set(info)
    assert os.path.isabs(info["executable"])
    assert info["version"] == platform.python_version()
    assert os.path.realpath(info["prefix"]) == os.path.realpath(sys.prefix)
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert info["is_virtualenv"] is (sys.prefix != sys.base_prefix)


def test_env_info_virtualenv(tmp_path):
    envdir = tmp_path / "myvenv"
    venv.create(str(envdir), with_pip=False, symlinks=(os.name != "nt"))
    exe = envdir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    data = run_json(["env", "info", exe], tmp_path)
    info = extract_obj(data, {"executable", "version"})
    assert info["is_virtualenv"] is True
    assert os.path.realpath(info["prefix"]) == os.path.realpath(str(envdir))
    assert info["version"] == platform.python_version()


def test_env_info_missing_executable(tmp_path):
    proc = run(["env", "info", tmp_path / "no" / "such" / "python"], tmp_path)
    assert proc.returncode == 1


def test_env_info_not_a_python(tmp_path):
    fake = tmp_path / "notpython.txt"
    fake.write_text("hello\n", encoding="utf-8")
    proc = run(["env", "info", fake], tmp_path)
    assert proc.returncode == 1


def test_env_info_default_executable(tmp_path):
    data = run_json(["env", "info"], tmp_path)
    info = extract_obj(data, {"executable", "version"})
    assert ENV_FIELDS | {"prefix", "sys_path"} <= set(info)
    assert os.path.isabs(info["executable"])


def test_env_list_fields_sorted_deduplicated(tmp_path):
    data = run_json(["env", "list"], tmp_path)
    envs = extract_list(data, "environments")
    seen = set()
    for e in envs:
        assert ENV_FIELDS <= set(e), e
        assert os.path.isabs(e["executable"])
        assert isinstance(e["is_virtualenv"], bool)
        real = os.path.realpath(e["executable"])
        assert real not in seen
        seen.add(real)
    keys = [(tuple(-x for x in vtuple(e["version"])), e["executable"])
            for e in envs]
    assert keys == sorted(keys)
    assert not (tmp_path / ".sith").exists()


def test_env_find_virtualenvs_in_path(tmp_path):
    envs_root = tmp_path / "envs"
    envs_root.mkdir()
    for name in ("alpha", "beta"):
        venv.create(str(envs_root / name), with_pip=False, symlinks=False)
    (envs_root / "not_an_env").mkdir()
    work = tmp_path / "work"
    work.mkdir()
    data = run_json(["env", "find-virtualenvs", "--path", envs_root], work)
    envs = extract_list(data, "environments")
    exe_rel = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    expected = {os.path.normcase(os.path.abspath(str(envs_root / n / exe_rel)))
                for n in ("alpha", "beta")}
    found = {os.path.normcase(os.path.abspath(e["executable"])) for e in envs}
    assert expected <= found
    for e in envs:
        assert ENV_FIELDS <= set(e)
        assert e["is_virtualenv"] is True
        assert "not_an_env" not in e["executable"]
    keys = [(tuple(-x for x in vtuple(e["version"])), e["executable"])
            for e in envs]
    assert keys == sorted(keys)
    assert not (work / ".sith").exists()


def test_env_find_virtualenvs_dot_venv_in_cwd(tmp_path):
    work = tmp_path / "proj"
    work.mkdir()
    venv.create(str(work / ".venv"), with_pip=False, symlinks=False)
    data = run_json(["env", "find-virtualenvs"], work)
    envs = extract_list(data, "environments")
    exe_rel = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    target = os.path.normcase(os.path.abspath(str(work / ".venv" / exe_rel)))
    found = {os.path.normcase(os.path.abspath(e["executable"])) for e in envs}
    assert target in found
    assert all(e["is_virtualenv"] is True for e in envs)


# ---------------------------------------------------------------------------
# project init
# ---------------------------------------------------------------------------

def read_config(d):
    p = d / ".sith" / "project.json"
    assert p.is_file()
    return json.loads(p.read_text(encoding="utf-8"))


def test_project_init_defaults(tmp_path):
    proc = run(["project", "init", tmp_path], tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = read_config(tmp_path)
    assert cfg["environment_path"] == ""
    assert cfg["sys_path"] == []
    assert cfg["added_sys_path"] == []
    assert cfg["smart_sys_path"] is True


def test_project_init_defaults_to_cwd(tmp_path):
    proc = run(["project", "init"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = read_config(tmp_path)
    assert cfg["environment_path"] == ""
    assert cfg["smart_sys_path"] is True


def test_project_init_with_flags(tmp_path):
    proj = tmp_path / "proj"
    proc = run(["project", "init", proj, "--environment", sys.executable,
                "--sys-path", "/a/one,/b/two", "--added-sys-path", "/c/three"],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = read_config(proj)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == ["/a/one", "/b/two"]
    assert cfg["added_sys_path"] == ["/c/three"]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    proc = run(["project", "init", tmp_path, "--environment", sys.executable,
                "--sys-path", "/x/y"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    proc = run(["project", "init", tmp_path, "--added-sys-path", "/p/q,/r/s"],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = read_config(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == ["/x/y"]
    assert cfg["added_sys_path"] == ["/p/q", "/r/s"]
    assert cfg["smart_sys_path"] is True


def test_project_init_merge_preserves_manual_fields(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": ["/keep"],
        "smart_sys_path": False}), encoding="utf-8")
    proc = run(["project", "init", tmp_path, "--sys-path", "/new"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = read_config(tmp_path)
    assert cfg["sys_path"] == ["/new"]
    assert cfg["added_sys_path"] == ["/keep"]
    assert cfg["smart_sys_path"] is False


def _extlib_layout(tmp_path):
    libs = tmp_path / "libs"
    write(libs, "def ext_func():\n    return 1\n", "extlib_cp6.py")
    proj = tmp_path / "proj"
    main = write(proj, "from extlib_cp6 import ext_func\next_func\n", "main.py")
    return libs, proj, main


def test_added_sys_path_makes_module_resolvable(tmp_path):
    libs, proj, main = _extlib_layout(tmp_path)
    before = run_json(["infer", main, 2, 2, "--project", proj], tmp_path)
    assert before["definitions"] == []
    proc = run(["project", "init", proj, "--added-sys-path", str(libs)],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    after = run_json(["infer", main, 2, 2, "--project", proj], tmp_path)
    defs = after["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "ext_func"
    assert defs[0]["type"] == "function"
    assert os.path.realpath(defs[0]["module_path"]) == \
        os.path.realpath(str(libs / "extlib_cp6.py"))


def test_added_sys_path_used_without_project_flag(tmp_path):
    libs, proj, main = _extlib_layout(tmp_path)
    proc = run(["project", "init", proj, "--added-sys-path", str(libs)],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    # Without --follow-imports, goto stops at the import statement
    # (earlier-checkpoint behavior), so follow imports to reach extlib.
    data = run_json(["goto", main, 2, 2, "--follow-imports"], proj)
    defs = data["definitions"]
    assert len(defs) == 1
    assert os.path.realpath(defs[0]["module_path"]) == \
        os.path.realpath(str(libs / "extlib_cp6.py"))


def test_explicit_sys_path_makes_module_resolvable(tmp_path):
    libs, proj, main = _extlib_layout(tmp_path)
    proc = run(["project", "init", proj, "--sys-path", str(libs)], tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = run_json(["infer", main, 2, 2, "--project", proj], tmp_path)
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "ext_func"


def test_smart_sys_path_false_keeps_explicit_paths(tmp_path):
    libs, proj, main = _extlib_layout(tmp_path)
    (proj / ".sith").mkdir()
    (proj / ".sith" / "project.json").write_text(json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [str(libs)],
        "smart_sys_path": False}), encoding="utf-8")
    data = run_json(["infer", main, 2, 2, "--project", proj], tmp_path)
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "ext_func"


def test_added_sys_path_completion_of_module(tmp_path):
    libs, proj, _ = _extlib_layout(tmp_path)
    path = write(proj, "import extlib_cp6\nextlib_cp6.ext_\n", "use.py")
    proc = run(["project", "init", proj, "--added-sys-path", str(libs)],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    line, col = end_pos(path)
    data = run_json(["complete", path, line, col, "--project", proj], tmp_path)
    assert "ext_func" in by_name(data["completions"])


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

CTX_SRC = """\
import os

class Outer:
    attr = 1

    def method(self, x):
        def inner():
            return x
        y = x + 1
        return y

    async def amethod(self):
        return 2

def top():
    z = 3
    return z

value = 5
"""


def context(tmp_path, line, col):
    path = write(tmp_path, CTX_SRC, "ctx.py")
    data = run_json(["context", path, line, col], tmp_path)
    assert isinstance(data, dict) and "context" in data, data
    for c in data["context"]:
        assert set(c) == CTX_FIELDS, c
    return data["context"]


def test_context_module_level_empty(tmp_path):
    assert context(tmp_path, 19, 2) == []
    assert context(tmp_path, 1, 0) == []


def test_context_class_body(tmp_path):
    assert context(tmp_path, 4, 6) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0}]


def test_context_method_body(tmp_path):
    assert context(tmp_path, 9, 10) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 6, "column": 4}]


def test_context_nested_function(tmp_path):
    assert context(tmp_path, 8, 18) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 6, "column": 4},
        {"name": "inner", "type": "function", "line": 7, "column": 8}]


def test_context_async_method(tmp_path):
    assert context(tmp_path, 13, 12) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "amethod", "type": "function", "line": 12, "column": 4}]


def test_context_top_level_function(tmp_path):
    assert context(tmp_path, 17, 10) == [
        {"name": "top", "type": "function", "line": 15, "column": 0}]


def test_context_with_project_flag(tmp_path):
    path = write(tmp_path, CTX_SRC, "pkg/ctx.py")
    data = run_json(["context", path, 17, 10, "--project", tmp_path],
                    tmp_path)
    assert data["context"] == [
        {"name": "top", "type": "function", "line": 15, "column": 0}]


# ---------------------------------------------------------------------------
# --setting
# ---------------------------------------------------------------------------

CASE_SRC = "my_value = 1\nMY_OTHER = 2\nmy_\n"


def test_setting_case_insensitive_default_true(tmp_path):
    path = write(tmp_path, CASE_SRC)
    data = run_json(["complete", path, 3, 3], tmp_path)
    d = by_name(data["completions"])
    assert "my_value" in d and "MY_OTHER" in d


def test_setting_case_insensitive_false(tmp_path):
    path = write(tmp_path, CASE_SRC)
    data = run_json(["complete", path, 3, 3, "--setting",
                     "case_insensitive=false"], tmp_path)
    d = by_name(data["completions"])
    assert "my_value" in d
    assert "MY_OTHER" not in d


def test_setting_bool_value_case_insensitive(tmp_path):
    path = write(tmp_path, CASE_SRC)
    data = run_json(["complete", path, 3, 3, "--setting",
                     "case_insensitive=FALSE"], tmp_path)
    assert "MY_OTHER" not in by_name(data["completions"])
    data = run_json(["complete", path, 3, 3, "--setting",
                     "case_insensitive=True"], tmp_path)
    assert "MY_OTHER" in by_name(data["completions"])


BRACKET_SRC = """\
def my_func():
    pass
class MyClass:
    pass
my_var = 1
my
"""


def test_setting_add_bracket_default_false(tmp_path):
    path = write(tmp_path, BRACKET_SRC)
    data = run_json(["complete", path, 6, 2], tmp_path)
    d = by_name(data["completions"])
    assert d["my_func"]["complete"] == "_func"
    assert d["MyClass"]["complete"] == "Class"


def test_setting_add_bracket_true(tmp_path):
    path = write(tmp_path, BRACKET_SRC)
    data = run_json(["complete", path, 6, 2, "--setting", "add_bracket=true"],
                    tmp_path)
    d = by_name(data["completions"])
    assert d["my_func"]["complete"] == "_func("
    assert d["MyClass"]["complete"] == "Class("
    assert d["my_var"]["complete"] == "_var"
    assert d["my_func"]["name"] == "my_func"


def test_multiple_settings(tmp_path):
    path = write(tmp_path, BRACKET_SRC)
    data = run_json(["complete", path, 6, 2,
                     "--setting", "add_bracket=true",
                     "--setting", "case_insensitive=false"], tmp_path)
    d = by_name(data["completions"])
    assert d["my_func"]["complete"] == "_func("
    assert "MyClass" not in d


@pytest.mark.parametrize("cmd", ["infer", "goto", "signatures", "context"])
def test_setting_accepted_by_other_commands(tmp_path, cmd):
    path = write(tmp_path, "def f(a):\n    return a\nf(1)\n")
    proc = run([cmd, path, 3, 0, "--setting", "dynamic_params=false",
                "--setting", "smart_sys_path=true"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    json.loads(proc.stdout)


@pytest.mark.parametrize("setting", [
    "no_such_setting=true",
    "case_insensitive=maybe",
    "add_bracket=1x",
    "case_insensitive",
])
def test_setting_invalid_is_error(tmp_path, setting):
    path = write(tmp_path, CASE_SRC)
    proc = run(["complete", path, 3, 3, "--setting", setting], tmp_path)
    assert proc.returncode == 1


def test_setting_overrides_project_config(tmp_path):
    libs, proj, main = _extlib_layout(tmp_path)
    proc = run(["project", "init", proj, "--added-sys-path", str(libs)],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    path = write(proj, BRACKET_SRC, "b.py")
    data = run_json(["complete", path, 6, 2, "--project", proj,
                     "--setting", "add_bracket=true"], tmp_path)
    assert by_name(data["completions"])["my_func"]["complete"] == "_func("


def test_smart_sys_path_false_disables_project_root_imports(tmp_path):
    proj = tmp_path / "proj"
    write(proj, "def helper():\n    return 1\n", "localmod_cp6.py")
    main = write(proj, "from localmod_cp6 import helper\nhelper\n", "main.py")
    on = run_json(["infer", main, 2, 2, "--project", proj], tmp_path)
    assert [d["name"] for d in on["definitions"]] == ["helper"]
    off = run_json(["infer", main, 2, 2, "--project", proj,
                    "--setting", "smart_sys_path=false"], tmp_path)
    assert off["definitions"] == []
    # Explicitly configuring the root makes it participate again.
    proc = run(["project", "init", proj, "--sys-path", str(proj)], tmp_path)
    assert proc.returncode == 0, proc.stderr
    again = run_json(["infer", main, 2, 2, "--project", proj,
                      "--setting", "smart_sys_path=false"], tmp_path)
    assert [d["name"] for d in again["definitions"]] == ["helper"]


def test_interpreter_namespace_not_used_for_attribute_access(tmp_path):
    path = write(tmp_path, "import os\nos.rt_attr\n")
    ns = write_ns(tmp_path, [{"rt_attr": {"type": "int"}}])
    data = run_json(["infer", path, 2, 5, "--interpreter",
                     "--namespaces", ns], tmp_path)
    assert data["definitions"] == []
