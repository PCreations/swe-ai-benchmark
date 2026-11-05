"""Acceptance tests for checkpoint 6: interpreter mode, env commands,
project configuration, context, and global settings."""
import json
import os
import subprocess
import sys
import venv

import pytest

from conftest import CURSOR, run_sith

C = CURSOR


# ---------------------------------------------------------------- helpers

@pytest.fixture
def root(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    return r


def place(root, source, rel="main.py"):
    assert source.count(C) == 1
    idx = source.index(C)
    before = source[:idx]
    line = before.count("\n") + 1
    col = len(before.split("\n")[-1])
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source.replace(C, ""), encoding="utf-8")
    return path, line, col


def ok_json(proc):
    assert proc.returncode == 0, (proc.stdout + proc.stderr).decode("utf-8", "replace")
    return json.loads(proc.stdout.decode("utf-8"))


def fails(proc):
    assert proc.returncode == 1, (proc.stdout + proc.stderr).decode("utf-8", "replace")


def write_ns(tmp_path, namespaces, name="ns.json"):
    p = tmp_path / name
    p.write_text(json.dumps(namespaces), encoding="utf-8")
    return p


def at(root, command, source, *extra, rel="main.py"):
    path, line, col = place(root, source, rel=rel)
    return run_sith(command, path, line, col, "--project", root, *extra)


def comp_names(data):
    return [c["name"] for c in data["completions"]]


def comp(data, name):
    m = [c for c in data["completions"] if c["name"] == name]
    assert m, "%r not in %r" % (name, comp_names(data))
    return m[0]


def write_config(root, config):
    d = root / ".sith"
    d.mkdir(exist_ok=True)
    (d / "project.json").write_text(json.dumps(config), encoding="utf-8")


def read_config(root):
    return json.loads((root / ".sith" / "project.json").read_text(encoding="utf-8"))


def same_path(a, b):
    return os.path.realpath(str(a)) == os.path.realpath(str(b))


def make_venv(path):
    venv.EnvBuilder(with_pip=False, symlinks=False, clear=True).create(str(path))
    exe = os.path.join(str(path), "bin", "python")
    assert os.path.exists(exe)
    return exe


def py_version(exe):
    out = subprocess.run([exe, "-c", "import platform;print(platform.python_version())"],
                         capture_output=True, timeout=60)
    return out.stdout.decode().strip()


ENV_FIELDS = {"executable", "version", "is_virtualenv"}


def version_key(v):
    parts = []
    for p in v.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


# ================================================================ interpreter: completion

def test_interpreter_completion_includes_namespace_name(root, tmp_path):
    ns = write_ns(tmp_path, [{"runtime_value": {"type": "int", "value": "42"}}])
    data = ok_json(at(root, "complete", "x = 1\nruntime_v" + C + "\n",
                      "--interpreter", "--namespaces", ns))
    item = comp(data, "runtime_value")
    assert item["type"] == "int"
    assert item["description"] == "int (runtime)"
    assert item["complete"] == "alue"


def test_interpreter_completion_merges_static_and_runtime(root, tmp_path):
    ns = write_ns(tmp_path, [{"zz_runtime": {"type": "str"}}])
    data = ok_json(at(root, "complete", "zz_static = 1\nzz" + C + "\n",
                      "--interpreter", "--namespaces", ns))
    n = comp_names(data)
    assert "zz_static" in n
    assert "zz_runtime" in n
    assert comp(data, "zz_runtime")["description"] == "str (runtime)"
    assert comp(data, "zz_static")["description"] != "str (runtime)"


def test_interpreter_completion_static_has_priority(root, tmp_path):
    ns = write_ns(tmp_path, [{"shadowed": {"type": "dict"}}])
    data = ok_json(at(root, "complete", "def shadowed():\n    pass\nshado" + C + "\n",
                      "--interpreter", "--namespaces", ns))
    items = [c for c in data["completions"] if c["name"] == "shadowed"]
    assert len(items) == 1
    assert items[0]["type"] == "function"
    assert "(runtime)" not in items[0]["description"]


def test_interpreter_completion_first_namespace_wins(root, tmp_path):
    ns = write_ns(tmp_path, [{"dupname": {"type": "int"}},
                             {"dupname": {"type": "str"}, "other_rt": {"type": "list"}}])
    data = ok_json(at(root, "complete", "x = 1\n" + C + "\n",
                      "--interpreter", "--namespaces", ns))
    items = [c for c in data["completions"] if c["name"] == "dupname"]
    assert len(items) == 1
    assert items[0]["type"] == "int"
    assert items[0]["description"] == "int (runtime)"
    assert comp(data, "other_rt")["description"] == "list (runtime)"


def test_interpreter_completion_respects_prefix(root, tmp_path):
    ns = write_ns(tmp_path, [{"alpha_rt": {"type": "int"}, "beta_rt": {"type": "int"}}])
    data = ok_json(at(root, "complete", "alpha_r" + C + "\n",
                      "--interpreter", "--namespaces", ns))
    n = comp_names(data)
    assert "alpha_rt" in n
    assert "beta_rt" not in n


def test_interpreter_module_attributes_completion(root, tmp_path):
    ns = write_ns(tmp_path, [{"rtmod": {"type": "module", "module": "rtmod",
                                        "attributes": ["array_fn", "asum", "other"]}}])
    data = ok_json(at(root, "complete", "rtmod.a" + C + "\n",
                      "--interpreter", "--namespaces", ns))
    n = comp_names(data)
    assert "array_fn" in n
    assert "asum" in n
    assert "other" not in n


def test_interpreter_without_namespaces_is_normal_mode(root):
    src = "import os\nvalue = 3\nval" + C + "\n"
    path, line, col = place(root, src)
    normal = run_sith("complete", path, line, col, "--project", root)
    interp = run_sith("complete", path, line, col, "--project", root, "--interpreter")
    assert normal.returncode == 0
    assert interp.returncode == 0
    assert interp.stdout == normal.stdout


@pytest.mark.parametrize("command", ["infer", "goto", "signatures"])
def test_interpreter_without_namespaces_other_commands(root, command):
    src = "def fn(a, b):\n    return a\nfn(" + C + "1, 2)\n"
    path, line, col = place(root, src)
    normal = run_sith(command, path, line, col, "--project", root)
    interp = run_sith(command, path, line, col, "--project", root, "--interpreter")
    assert normal.returncode == 0
    assert interp.returncode == 0
    assert interp.stdout == normal.stdout


@pytest.mark.parametrize("command", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_fails(root, tmp_path, command):
    ns = write_ns(tmp_path, [{"foo": {"type": "int"}}])
    proc = at(root, command, "foo" + C + "\n", "--namespaces", ns)
    fails(proc)
    assert proc.stderr.strip()


@pytest.mark.parametrize("command", ["complete", "infer", "goto", "signatures"])
def test_interpreter_accepted_by_all_analysis_commands(root, tmp_path, command):
    ns = write_ns(tmp_path, [{"rt_fn": {"type": "function"}}])
    proc = at(root, command, "def f(a):\n    pass\nf(" + C + "1)\n",
              "--interpreter", "--namespaces", ns)
    assert proc.returncode == 0, proc.stderr.decode()
    json.loads(proc.stdout.decode())


# ================================================================ interpreter: infer / goto

@pytest.mark.parametrize("command", ["infer", "goto"])
def test_interpreter_fallback_definition(root, tmp_path, command):
    ns = write_ns(tmp_path, [{"rtval": {"type": "int", "value": "5"}}])
    data = ok_json(at(root, command, "x = 1\nprint(rt" + C + "val)\n",
                      "--interpreter", "--namespaces", ns))
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["type"] == "int"
    assert defs[0]["description"] == "int (runtime)"


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_interpreter_fallback_first_namespace_wins(root, tmp_path, command):
    ns = write_ns(tmp_path, [{"dup": {"type": "str"}}, {"dup": {"type": "list"}}])
    data = ok_json(at(root, command, "print(d" + C + "up)\n",
                      "--interpreter", "--namespaces", ns))
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["type"] == "str"
    assert defs[0]["description"] == "str (runtime)"


@pytest.mark.parametrize("command", ["infer", "goto"])
def test_interpreter_later_namespace_used_when_earlier_lacks_name(root, tmp_path, command):
    ns = write_ns(tmp_path, [{"unrelated": {"type": "str"}}, {"late": {"type": "dict"}}])
    data = ok_json(at(root, command, "print(la" + C + "te)\n",
                      "--interpreter", "--namespaces", ns))
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["type"] == "dict"
    assert defs[0]["description"] == "dict (runtime)"


def test_interpreter_goto_static_has_priority(root, tmp_path):
    ns = write_ns(tmp_path, [{"target": {"type": "int"}}])
    data = ok_json(at(root, "goto", "def target():\n    pass\ntar" + C + "get()\n",
                      "--interpreter", "--namespaces", ns))
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["type"] == "function"
    assert (defs[0]["line"], defs[0]["column"]) == (1, 4)
    assert "(runtime)" not in defs[0]["description"]


def test_interpreter_infer_static_has_priority(root, tmp_path):
    ns = write_ns(tmp_path, [{"num": {"type": "str"}}])
    data = ok_json(at(root, "infer", "num = 3\nprint(n" + C + "um)\n",
                      "--interpreter", "--namespaces", ns))
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "int"
    assert "(runtime)" not in defs[0]["description"]


def test_infer_unknown_without_interpreter_is_empty(root):
    data = ok_json(at(root, "infer", "print(rt" + C + "val)\n"))
    assert data["definitions"] == []


# ================================================================ context

def ctx(root, source):
    data = ok_json(at(root, "context", source))
    assert list(data.keys()) == ["context"]
    return data["context"]


def test_context_module_level_is_empty(root):
    assert ctx(root, "x = 1\ny" + C + " = 2\n") == []


def test_context_inside_function(root):
    src = "x = 1\n\ndef handler(a):\n    b = a\n    re" + C + "turn b\n"
    assert ctx(root, src) == [{"name": "handler", "type": "function",
                               "line": 3, "column": 0}]


def test_context_method_in_class_outer_to_inner(root):
    src = ("class Outer:\n"
           "    attr = 1\n"
           "    def method(self):\n"
           "        val = self.at" + C + "tr\n"
           "        return val\n")
    assert ctx(root, src) == [
        {"name": "Outer", "type": "class", "line": 1, "column": 0},
        {"name": "method", "type": "function", "line": 3, "column": 4},
    ]


def test_context_nested_functions(root):
    src = ("def outer():\n"
           "    def inner():\n"
           "        return 1" + C + "\n"
           "    return inner\n")
    assert ctx(root, src) == [
        {"name": "outer", "type": "function", "line": 1, "column": 0},
        {"name": "inner", "type": "function", "line": 2, "column": 4},
    ]


def test_context_class_body(root):
    src = "class K:\n    x = 1" + C + "\n"
    assert ctx(root, src) == [{"name": "K", "type": "class", "line": 1, "column": 0}]


def test_context_after_function_back_to_module(root):
    src = "def f():\n    return 1\n\nz = " + C + "2\n"
    assert ctx(root, src) == []


# ================================================================ settings

def test_setting_case_insensitive_default(root):
    data = ok_json(at(root, "complete", "Foo_cls = 1\nfoo_var = 2\nFoo" + C + "\n"))
    n = comp_names(data)
    assert "Foo_cls" in n
    assert "foo_var" in n


def test_setting_case_insensitive_false(root):
    data = ok_json(at(root, "complete", "Foo_cls = 1\nfoo_var = 2\nFoo" + C + "\n",
                      "--setting", "case_insensitive=false"))
    n = comp_names(data)
    assert "Foo_cls" in n
    assert "foo_var" not in n


def test_setting_boolean_values_case_insensitive(root):
    data = ok_json(at(root, "complete", "Foo_cls = 1\nfoo_var = 2\nFoo" + C + "\n",
                      "--setting", "case_insensitive=FALSE"))
    assert "foo_var" not in comp_names(data)


def test_setting_add_bracket(root):
    src = "def my_func():\n    pass\nclass MyClass:\n    pass\nmy_value = 1\nmy" + C + "\n"
    data = ok_json(at(root, "complete", src, "--setting", "add_bracket=true"))
    assert comp(data, "my_func")["complete"] == "_func("
    assert comp(data, "my_value")["complete"] == "_value"
    data = ok_json(at(root, "complete", "class MyClass:\n    pass\nMyC" + C + "\n",
                      "--setting", "add_bracket=true"))
    assert comp(data, "MyClass")["complete"] == "lass("


def test_setting_add_bracket_default_off(root):
    src = "def my_func():\n    pass\nmy_f" + C + "\n"
    data = ok_json(at(root, "complete", src))
    assert comp(data, "my_func")["complete"] == "unc"


def test_multiple_settings(root):
    src = "def my_func():\n    pass\nMY_CONST = 1\nmy" + C + "\n"
    data = ok_json(at(root, "complete", src, "--setting", "add_bracket=true",
                      "--setting", "case_insensitive=false"))
    assert comp(data, "my_func")["complete"] == "_func("
    assert "MY_CONST" not in comp_names(data)


def test_setting_dynamic_params(root):
    src = "def f(a):\n    return a" + C + "\nf(1)\n"
    data = ok_json(at(root, "infer", src))
    assert "int" in [d["name"] for d in data["definitions"]]
    data = ok_json(at(root, "infer", src, "--setting", "dynamic_params=false"))
    assert "int" not in [d["name"] for d in data["definitions"]]


@pytest.mark.parametrize("setting", ["bogus=true", "case_insensitive=maybe",
                                     "add_bracket=1x", "noequals"])
def test_invalid_setting_fails(root, setting):
    fails(at(root, "complete", "x = 1\nx" + C + "\n", "--setting", setting))


def test_setting_accepted_by_other_commands(root):
    proc = at(root, "infer", "x = 1\nx" + C + "\n", "--setting", "dynamic_params=true")
    ok_json(proc)
    proc = at(root, "context", "x = 1\nx" + C + "\n", "--setting", "add_bracket=false")
    ok_json(proc)


# ================================================================ project init

def test_project_init_defaults(root):
    proc = run_sith("project", "init", root)
    assert proc.returncode == 0, proc.stderr.decode()
    cfg = read_config(root)
    assert cfg["environment_path"] == ""
    assert cfg["sys_path"] == []
    assert cfg["added_sys_path"] == []
    assert cfg["smart_sys_path"] is True


def test_project_init_with_flags(root, tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    proc = run_sith("project", "init", root, "--environment", sys.executable,
                    "--sys-path", a + "," + b, "--added-sys-path", a)
    assert proc.returncode == 0, proc.stderr.decode()
    cfg = read_config(root)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a, b]
    assert cfg["added_sys_path"] == [a]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(root, tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    assert run_sith("project", "init", root, "--added-sys-path", a,
                    "--environment", sys.executable).returncode == 0
    assert run_sith("project", "init", root, "--sys-path", b).returncode == 0
    cfg = read_config(root)
    assert cfg["environment_path"] == sys.executable
    assert cfg["added_sys_path"] == [a]
    assert cfg["sys_path"] == [b]
    assert cfg["smart_sys_path"] is True


def test_project_init_preserves_existing_smart_sys_path(root, tmp_path):
    write_config(root, {"environment_path": "", "sys_path": [], "added_sys_path": [],
                        "smart_sys_path": False})
    assert run_sith("project", "init", root, "--added-sys-path",
                    str(tmp_path)).returncode == 0
    cfg = read_config(root)
    assert cfg["smart_sys_path"] is False
    assert cfg["added_sys_path"] == [str(tmp_path)]


def test_project_init_default_dir_is_cwd(root):
    proc = subprocess.run([sys.executable, os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "sith.py"), "project", "init"], capture_output=True, cwd=str(root), timeout=60)
    assert proc.returncode == 0, proc.stderr.decode()
    assert read_config(root)["smart_sys_path"] is True


# ================================================================ project config loading

@pytest.fixture
def layout(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    libs = tmp_path / "libs"
    libs.mkdir()
    (proj / "helper.py").write_text("def helpfn():\n    pass\n", encoding="utf-8")
    (libs / "extlib.py").write_text("def libfn():\n    pass\n", encoding="utf-8")
    return proj, libs


def complete_in(proj, source, *extra):
    path, line, col = place(proj, source, rel="src/main.py")
    return ok_json(run_sith("complete", path, line, col, "--project", proj, *extra))


def test_external_lib_not_importable_by_default(layout):
    proj, libs = layout
    data = complete_in(proj, "import extlib\nextlib.l" + C + "\n")
    assert "libfn" not in comp_names(data)


def test_added_sys_path_makes_module_importable(layout):
    proj, libs = layout
    write_config(proj, {"added_sys_path": [str(libs)]})
    data = complete_in(proj, "import extlib\nextlib.l" + C + "\n")
    assert "libfn" in comp_names(data)
    # auto-detected project root still works
    data = complete_in(proj, "import helper\nhelper.h" + C + "\n")
    assert "helpfn" in comp_names(data)


def test_added_sys_path_via_project_init(layout):
    proj, libs = layout
    assert run_sith("project", "init", proj, "--added-sys-path",
                    str(libs)).returncode == 0
    data = complete_in(proj, "import extlib\nextlib.l" + C + "\n")
    assert "libfn" in comp_names(data)


def test_added_sys_path_goto(layout):
    proj, libs = layout
    write_config(proj, {"added_sys_path": [str(libs)]})
    path, line, col = place(proj, "from extlib import libfn\nlib" + C + "fn()\n",
                            rel="src/main.py")
    data = ok_json(run_sith("goto", path, line, col, "--project", proj,
                            "--follow-imports"))
    defs = data["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "libfn"
    assert defs[0]["line"] == 1


def test_sys_path_replaces_auto_detected(layout):
    proj, libs = layout
    write_config(proj, {"sys_path": [str(libs)]})
    data = complete_in(proj, "import extlib\nextlib.l" + C + "\n")
    assert "libfn" in comp_names(data)


def test_smart_sys_path_false_disables_auto_paths(layout):
    proj, libs = layout
    write_config(proj, {"smart_sys_path": False, "added_sys_path": [str(libs)]})
    data = complete_in(proj, "import helper\nhelper.h" + C + "\n")
    assert "helpfn" not in comp_names(data)
    data = complete_in(proj, "import extlib\nextlib.l" + C + "\n")
    assert "libfn" in comp_names(data)


def test_smart_sys_path_setting_overrides_project_config(layout):
    proj, libs = layout
    write_config(proj, {"smart_sys_path": False})
    data = complete_in(proj, "import helper\nhelper.h" + C + "\n",
                       "--setting", "smart_sys_path=true")
    assert "helpfn" in comp_names(data)


def test_smart_sys_path_setting_false(layout):
    proj, libs = layout
    data = complete_in(proj, "import helper\nhelper.h" + C + "\n",
                       "--setting", "smart_sys_path=false")
    assert "helpfn" not in comp_names(data)


def test_stdlib_still_resolves_with_project_config(layout):
    proj, libs = layout
    write_config(proj, {"smart_sys_path": False})
    data = complete_in(proj, "import os\nos.pat" + C + "\n")
    assert "path" in comp_names(data)


# ================================================================ env commands

def env_list(data):
    assert list(data.keys()) == ["environments"]
    envs = data["environments"]
    assert isinstance(envs, list)
    for e in envs:
        assert set(e.keys()) == ENV_FIELDS, e
        assert isinstance(e["executable"], str) and os.path.isabs(e["executable"])
        assert isinstance(e["version"], str)
        assert isinstance(e["is_virtualenv"], bool)
    return envs


def test_env_list_format_and_order():
    envs = env_list(ok_json(run_sith("env", "list")))
    assert envs, "expected at least one python installation"
    keys = [(tuple(-x for x in version_key(e["version"])), e["executable"]) for e in envs]
    assert keys == sorted(keys)
    resolved = [os.path.realpath(e["executable"]) for e in envs]
    assert len(resolved) == len(set(resolved))


def test_env_find_virtualenvs_in_path(tmp_path):
    envs_dir = tmp_path / "envs"
    envs_dir.mkdir()
    exe = make_venv(envs_dir / "myenv")
    (envs_dir / "notanenv").mkdir()
    data = ok_json(run_sith("env", "find-virtualenvs", "--path", envs_dir))
    envs = env_list(data)
    found = [e for e in envs if same_path(e["executable"], exe)]
    assert len(found) == 1
    assert found[0]["is_virtualenv"] is True
    assert found[0]["version"] == py_version(exe)
    assert all(e["is_virtualenv"] for e in envs)
    assert not any("notanenv" in e["executable"] for e in envs)


def test_env_find_virtualenvs_multiple_sorted(tmp_path):
    envs_dir = tmp_path / "envs"
    envs_dir.mkdir()
    exe_b = make_venv(envs_dir / "b_env")
    exe_a = make_venv(envs_dir / "a_env")
    envs = env_list(ok_json(run_sith("env", "find-virtualenvs", "--path", envs_dir)))
    mine = [e["executable"] for e in envs
            if same_path(e["executable"], exe_a) or same_path(e["executable"], exe_b)]
    assert len(mine) == 2
    # same version -> sorted by executable path ascending
    assert same_path(mine[0], exe_a)
    assert same_path(mine[1], exe_b)


def test_env_info_default():
    data = ok_json(run_sith("env", "info"))
    assert ENV_FIELDS | {"prefix", "sys_path"} <= set(data.keys())
    assert os.path.isabs(data["executable"])
    assert isinstance(data["version"], str) and data["version"]
    assert isinstance(data["is_virtualenv"], bool)
    assert isinstance(data["prefix"], str)
    assert isinstance(data["sys_path"], list)
    assert all(isinstance(p, str) for p in data["sys_path"])


def test_env_info_virtualenv(tmp_path):
    exe = make_venv(tmp_path / "venv1")
    data = ok_json(run_sith("env", "info", exe))
    assert same_path(data["executable"], exe)
    assert data["is_virtualenv"] is True
    assert data["version"] == py_version(exe)
    assert same_path(data["prefix"], tmp_path / "venv1")
    assert isinstance(data["sys_path"], list) and data["sys_path"]


def test_env_info_current_interpreter():
    data = ok_json(run_sith("env", "info", sys.executable))
    import platform
    assert data["version"] == platform.python_version()
    assert same_path(data["prefix"], sys.prefix)
    assert data["is_virtualenv"] is (sys.prefix != sys.base_prefix)


def test_env_info_missing_executable(tmp_path):
    fails(run_sith("env", "info", tmp_path / "no-such-python"))


def test_env_info_not_python(tmp_path):
    f = tmp_path / "fake"
    f.write_text("not a python\n", encoding="utf-8")
    fails(run_sith("env", "info", f))


def test_env_commands_do_not_write_project_config(root):
    proc = subprocess.run([sys.executable, os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "sith.py"), "env", "find-virtualenvs"], capture_output=True, cwd=str(root),
        timeout=120)
    assert proc.returncode == 0, proc.stderr.decode()
    assert not (root / ".sith").exists()
