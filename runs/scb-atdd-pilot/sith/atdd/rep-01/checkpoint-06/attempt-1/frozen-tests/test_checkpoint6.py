"""Acceptance tests for checkpoint 6: interpreter mode, environments,
project configuration, the `context` command and global settings."""
import json
import os
import platform
import subprocess
import sys
import textwrap

import pytest

from conftest import MARK, SITH, by_name, names, run_sith


# ------------------------------------------------------------------ helpers

def locate(source):
    source = textwrap.dedent(source)
    assert source.count(MARK) == 1
    idx = source.index(MARK)
    before = source[:idx]
    line = before.count("\n") + 1
    col = len(before) - (before.rfind("\n") + 1)
    return line, col, source.replace(MARK, "")


class Proj:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content), encoding="utf-8")
        return p

    def namespaces(self, nss, rel="ns.json"):
        p = self.root / rel
        p.write_text(json.dumps(nss), encoding="utf-8")
        return p

    def config(self, cfg, root=None):
        d = (root or self.root) / ".sith"
        d.mkdir(parents=True, exist_ok=True)
        (d / "project.json").write_text(json.dumps(cfg), encoding="utf-8")

    def raw(self, cmd, source, *extra, rel="main.py"):
        line, col, text = locate(source)
        path = self.write(rel, text)
        return run_sith(cmd, path, line, col, *extra)

    def query(self, cmd, source, *extra, rel="main.py"):
        data = ok_json(self.raw(cmd, source, *extra, rel=rel))
        key = {"complete": "completions", "signatures": "signatures",
               "context": "context"}.get(cmd, "definitions")
        assert list(data.keys()) == [key], data
        assert isinstance(data[key], list)
        return data[key]


def ok_json(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    return json.loads(out)


def fails(proc):
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert proc.stdout.strip() == b"", proc.stdout
    assert proc.stderr.strip()


def one(defs):
    assert len(defs) == 1, defs
    return defs[0]


@pytest.fixture
def proj(tmp_path):
    return Proj(tmp_path)


# ========================================================== interpreter mode

def test_complete_includes_namespace_name(proj):
    ns = proj.namespaces([{"runtime_var": {"type": "int", "value": "42"}}])
    comps = proj.query("complete", "x = 1\nruntime_v<|>\n", "--interpreter", "--namespaces", ns)
    c = by_name(comps, "runtime_var")
    assert c["type"] == "int"
    assert c["description"] == "int (runtime)"
    assert c["complete"] == "ar"


def test_complete_merges_static_and_namespace_names(proj):
    ns = proj.namespaces([{"zzq_runtime": {"type": "function", "value": "<function zzq_runtime>"}}])
    comps = proj.query("complete", "zzq_static = 1\nzzq<|>\n",
                       "--interpreter", "--namespaces", ns)
    assert "zzq_static" in names(comps)
    assert "zzq_runtime" in names(comps)
    assert by_name(comps, "zzq_runtime")["description"] == "function (runtime)"
    assert by_name(comps, "zzq_runtime")["type"] == "function"


def test_complete_static_name_wins_over_namespace(proj):
    ns = proj.namespaces([{"zzq_shared": {"type": "str", "value": "'s'"}}])
    comps = proj.query("complete", "zzq_shared = 1\nzzq_sh<|>\n",
                       "--interpreter", "--namespaces", ns)
    assert names(comps).count("zzq_shared") == 1
    assert by_name(comps, "zzq_shared")["description"] != "str (runtime)"


def test_complete_first_namespace_wins(proj):
    ns = proj.namespaces([
        {"zzq_dup": {"type": "int", "value": "1"}},
        {"zzq_dup": {"type": "str", "value": "'a'"}, "zzq_other": {"type": "list"}},
    ])
    comps = proj.query("complete", "zzq<|>\n", "--interpreter", "--namespaces", ns)
    assert names(comps).count("zzq_dup") == 1
    assert by_name(comps, "zzq_dup")["type"] == "int"
    assert by_name(comps, "zzq_dup")["description"] == "int (runtime)"
    assert by_name(comps, "zzq_other")["description"] == "list (runtime)"


def test_complete_without_interpreter_has_no_runtime_names(proj):
    comps = proj.query("complete", "zzq_static = 1\nzzq<|>\n")
    assert names(comps) == ["zzq_static"]


def test_infer_namespace_fallback(proj):
    ns = proj.namespaces([{"runtime_obj": {"type": "dict", "value": "{}"}}])
    d = one(proj.query("infer", "<|>runtime_obj\n", "--interpreter", "--namespaces", ns))
    assert d["name"] == "runtime_obj"
    assert d["type"] == "dict"
    assert d["description"] == "dict (runtime)"


def test_goto_namespace_fallback(proj):
    ns = proj.namespaces([{"runtime_fn": {"type": "function", "module": "somewhere"}}])
    d = one(proj.query("goto", "<|>runtime_fn()\n", "--interpreter", "--namespaces", ns))
    assert d["name"] == "runtime_fn"
    assert d["type"] == "function"
    assert d["description"] == "function (runtime)"


def test_infer_static_has_priority(proj):
    ns = proj.namespaces([{"x": {"type": "str", "value": "'s'"}}])
    defs = proj.query("infer", "x = 1\n<|>x\n", "--interpreter", "--namespaces", ns)
    d = one(defs)
    assert d["name"] == "int"
    assert d["description"] != "str (runtime)"


def test_goto_static_has_priority(proj):
    ns = proj.namespaces([{"x": {"type": "str"}}])
    d = one(proj.query("goto", "x = 1\n<|>x\n", "--interpreter", "--namespaces", ns))
    assert d["line"] == 1 and d["column"] == 0
    assert d["description"] != "str (runtime)"


def test_infer_first_namespace_wins(proj):
    ns = proj.namespaces([{"dupe": {"type": "int"}}, {"dupe": {"type": "str"}}])
    d = one(proj.query("infer", "<|>dupe\n", "--interpreter", "--namespaces", ns))
    assert d["type"] == "int"
    assert d["description"] == "int (runtime)"


def test_goto_first_namespace_wins(proj):
    ns = proj.namespaces([{}, {"dupe": {"type": "class"}}, {"dupe": {"type": "module"}}])
    d = one(proj.query("goto", "<|>dupe\n", "--interpreter", "--namespaces", ns))
    assert d["type"] == "class"
    assert d["description"] == "class (runtime)"


def test_infer_unknown_name_not_in_namespaces_is_empty(proj):
    ns = proj.namespaces([{"other": {"type": "int"}}])
    assert proj.query("infer", "<|>missing_name\n", "--interpreter", "--namespaces", ns) == []


@pytest.mark.parametrize("cmd,src", [
    ("complete", "value_one = 1\nvalue_<|>\n"),
    ("infer", "value_one = 1\n<|>value_one\n"),
    ("goto", "value_one = 1\n<|>value_one\n"),
    ("signatures", "def f(a, b):\n    pass\nf(<|>)\n"),
])
def test_interpreter_without_namespaces_same_as_normal(proj, cmd, src):
    normal = proj.raw(cmd, src)
    interp = proj.raw(cmd, src, "--interpreter")
    assert normal.returncode == 0
    assert interp.returncode == 0, interp.stderr
    assert interp.stdout == normal.stdout


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_exits_1(proj, cmd):
    ns = proj.namespaces([{"a": {"type": "int"}}])
    fails(proj.raw(cmd, "a = 1\n<|>a\n", "--namespaces", ns))


def test_signatures_accepts_interpreter_with_namespaces(proj):
    ns = proj.namespaces([{"other": {"type": "int"}}])
    sigs = proj.query("signatures", "def f(a, b):\n    pass\nf(<|>)\n",
                      "--interpreter", "--namespaces", ns)
    assert len(sigs) == 1


# ============================================================ env commands

def env_list(proc):
    data = ok_json(proc)
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        assert len(lists) == 1, data
        data = lists[0]
    assert isinstance(data, list)
    for e in data:
        assert {"executable", "version", "is_virtualenv"} <= set(e.keys()), e
        assert isinstance(e["executable"], str) and os.path.isabs(e["executable"])
        assert isinstance(e["version"], str)
        assert isinstance(e["is_virtualenv"], bool)
    return data


def env_info(proc):
    data = ok_json(proc)
    assert isinstance(data, dict)
    if "executable" not in data:
        inner = [v for v in data.values() if isinstance(v, dict)]
        assert len(inner) == 1, data
        data = inner[0]
    return data


def vkey(v):
    return tuple(int(p) if p.isdigit() else 0 for p in v.split(".")[:3])


def test_env_list_format_and_order():
    envs = env_list(run_sith("env", "list"))
    keys = [(tuple(-x for x in vkey(e["version"])), e["executable"]) for e in envs]
    assert keys == sorted(keys)
    resolved = [os.path.realpath(e["executable"]) for e in envs]
    assert len(resolved) == len(set(resolved))


def _make_venv(path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(path)],
                   check=True, capture_output=True, timeout=120)


def test_env_find_virtualenvs_in_path(tmp_path):
    base = tmp_path / "envs"
    base.mkdir()
    _make_venv(base / "myenv")
    (base / "notanenv").mkdir()
    (base / "notanenv" / "file.txt").write_text("x")
    envs = env_list(run_sith("env", "find-virtualenvs", "--path", base))
    venv_dir = os.path.realpath(str(base / "myenv"))
    ours = [e for e in envs
            if os.path.realpath(os.path.dirname(os.path.dirname(e["executable"]))) == venv_dir]
    assert len(ours) == 1, envs
    assert ours[0]["is_virtualenv"] is True
    assert ours[0]["version"] == platform.python_version()
    assert all(e["is_virtualenv"] for e in envs)
    assert not any("notanenv" in e["executable"] for e in envs)


def test_env_info_for_executable():
    info = env_info(run_sith("env", "info", sys.executable))
    assert {"executable", "version", "is_virtualenv", "prefix", "sys_path"} <= set(info)
    assert info["version"] == platform.python_version()
    assert os.path.realpath(info["prefix"]) == os.path.realpath(sys.prefix)
    assert info["is_virtualenv"] is (sys.prefix != sys.base_prefix)
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert os.path.isabs(info["executable"])


def test_env_info_venv_is_virtualenv(tmp_path):
    _make_venv(tmp_path / "v")
    exe = tmp_path / "v" / "bin" / "python"
    info = env_info(run_sith("env", "info", exe))
    assert info["is_virtualenv"] is True
    assert os.path.realpath(info["prefix"]) == os.path.realpath(str(tmp_path / "v"))


def test_env_info_default_python3():
    info = env_info(run_sith("env", "info"))
    assert {"executable", "version", "is_virtualenv", "prefix", "sys_path"} <= set(info)
    assert info["version"].startswith("3.")


def test_env_info_missing_executable(tmp_path):
    fails(run_sith("env", "info", tmp_path / "no-such-python"))


def test_env_info_not_a_python(tmp_path):
    p = tmp_path / "fake"
    p.write_text("not python\n")
    fails(run_sith("env", "info", p))


def test_env_unknown_subcommand_exits_1():
    fails(run_sith("env", "bogus"))


# ========================================================== project init

DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
            "smart_sys_path": True}


def read_cfg(d):
    with open(os.path.join(str(d), ".sith", "project.json"), encoding="utf-8") as fh:
        return json.load(fh)


def test_project_init_defaults(tmp_path):
    proc = run_sith("project", "init", tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert read_cfg(tmp_path) == DEFAULTS


def test_project_init_with_flags(tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("a", "b", "c"))
    proc = run_sith("project", "init", tmp_path, "--environment", sys.executable,
                    "--sys-path", a + "," + b, "--added-sys-path", c)
    assert proc.returncode == 0, proc.stderr
    cfg = read_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a, b]
    assert cfg["added_sys_path"] == [c]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    extra = str(tmp_path / "extra")
    assert run_sith("project", "init", tmp_path, "--environment", sys.executable).returncode == 0
    assert run_sith("project", "init", tmp_path, "--added-sys-path", extra).returncode == 0
    cfg = read_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["added_sys_path"] == [extra]
    assert cfg["sys_path"] == []


def test_project_init_preserves_manual_fields(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps(
        {"environment_path": "", "sys_path": [], "added_sys_path": [], "smart_sys_path": False}))
    assert run_sith("project", "init", tmp_path, "--environment", sys.executable).returncode == 0
    cfg = read_cfg(tmp_path)
    assert cfg["smart_sys_path"] is False
    assert cfg["environment_path"] == sys.executable


def test_project_init_default_dir_is_cwd(tmp_path):
    proc = subprocess.run([sys.executable, SITH, "project", "init"], capture_output=True,
                          cwd=str(tmp_path), timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert read_cfg(tmp_path) == DEFAULTS


# ===================================================== project config loading

def test_added_sys_path_makes_external_module_resolvable(tmp_path):
    proj = Proj(tmp_path / "proj")
    libs = tmp_path / "libs"
    libs.mkdir()
    (libs / "extmod.py").write_text("def ext_fn():\n    pass\n")
    src = "from extmod import ext_fn\n<|>ext_fn\n"
    assert proj.query("infer", src, "--project", proj.root) == []
    proj.config({"added_sys_path": [str(libs)]})
    d = one(proj.query("infer", src, "--project", proj.root))
    assert d["name"] == "ext_fn"
    assert d["type"] == "function"
    assert d["line"] == 1


def test_explicit_sys_path_resolves_modules(tmp_path):
    proj = Proj(tmp_path / "proj")
    libs = tmp_path / "libs2"
    libs.mkdir()
    (libs / "othermod.py").write_text("class Other:\n    pass\n")
    proj.config({"sys_path": [str(libs)]})
    d = one(proj.query("infer", "from othermod import Other\n<|>Other\n", "--project", proj.root))
    assert d["name"] == "Other"
    assert d["type"] == "class"


def test_project_config_loaded_without_project_flag(tmp_path):
    proj = Proj(tmp_path / "proj")
    libs = tmp_path / "libs3"
    libs.mkdir()
    (libs / "extmod3.py").write_text("VALUE = 1\n")
    proj.config({"added_sys_path": [str(libs)]})
    comps = proj.query("complete", "import extmod3\nextmod3.VAL<|>\n")
    assert names(comps) == ["VALUE"]


SUBDIR_SRC = "from helper import helper_fn\n<|>helper_fn\n"


def _subdir_proj(proj):
    proj.write("helper.py", "def helper_fn():\n    pass\n")


def test_smart_sys_path_default_resolves_project_root(proj):
    _subdir_proj(proj)
    d = one(proj.query("infer", SUBDIR_SRC, "--project", proj.root, rel="app/main.py"))
    assert d["name"] == "helper_fn"


def test_smart_sys_path_false_disables_project_root(proj):
    _subdir_proj(proj)
    proj.config({"smart_sys_path": False})
    assert proj.query("infer", SUBDIR_SRC, "--project", proj.root, rel="app/main.py") == []


def test_smart_sys_path_false_with_explicit_added_path(proj):
    _subdir_proj(proj)
    proj.config({"smart_sys_path": False, "added_sys_path": [str(proj.root)]})
    d = one(proj.query("infer", SUBDIR_SRC, "--project", proj.root, rel="app/main.py"))
    assert d["name"] == "helper_fn"


def test_setting_overrides_project_config(proj):
    _subdir_proj(proj)
    proj.config({"smart_sys_path": False})
    d = one(proj.query("infer", SUBDIR_SRC, "--project", proj.root,
                       "--setting", "smart_sys_path=true", rel="app/main.py"))
    assert d["name"] == "helper_fn"


def test_setting_smart_sys_path_false_without_config(proj):
    _subdir_proj(proj)
    assert proj.query("infer", SUBDIR_SRC, "--project", proj.root,
                      "--setting", "smart_sys_path=false", rel="app/main.py") == []


# ============================================================ context

NESTED = """\
class Outer:
    def method(self):
        def inner():
            return 1
        return inner
"""


def _ctx(proj, line, col, rel="main.py", source=NESTED):
    path = proj.write(rel, source)
    data = ok_json(run_sith("context", path, line, col))
    assert list(data.keys()) == ["context"], data
    for item in data["context"]:
        assert set(item.keys()) == {"name", "type", "line", "column"}, item
    return data["context"]


def test_context_innermost_function(proj):
    assert _ctx(proj, 4, 12) == [
        {"name": "Outer", "type": "class", "line": 1, "column": 0},
        {"name": "method", "type": "function", "line": 2, "column": 4},
        {"name": "inner", "type": "function", "line": 3, "column": 8},
    ]


def test_context_method_body(proj):
    assert _ctx(proj, 5, 8) == [
        {"name": "Outer", "type": "class", "line": 1, "column": 0},
        {"name": "method", "type": "function", "line": 2, "column": 4},
    ]


def test_context_module_level_is_empty(proj):
    src = NESTED + "x = 1\n"
    assert _ctx(proj, 6, 0, source=src) == []


def test_context_class_body(proj):
    src = "class A:\n    attr = 1\n    def m(self):\n        pass\n"
    assert _ctx(proj, 2, 4, source=src) == [{"name": "A", "type": "class", "line": 1, "column": 0}]


def test_context_with_project_flag(proj):
    path = proj.write("pkg/mod.py", "def f():\n    return 1\n")
    data = ok_json(run_sith("context", path, 2, 4, "--project", proj.root))
    assert data == {"context": [{"name": "f", "type": "function", "line": 1, "column": 0}]}


def test_context_missing_file(tmp_path):
    fails(run_sith("context", tmp_path / "nope.py", 1, 0))


def test_context_line_out_of_range(proj):
    path = proj.write("main.py", "x = 1\n")
    fails(run_sith("context", path, 40, 0))


# ============================================================ settings

def test_add_bracket_function_and_class(proj):
    src = "def my_func():\n    pass\nclass MyClass:\n    pass\nmy_value = 1\nmy<|>\n"
    comps = proj.query("complete", src, "--setting", "add_bracket=true")
    assert by_name(comps, "my_func")["complete"] == "_func("
    assert by_name(comps, "my_value")["complete"] == "_value"
    comps = proj.query("complete", src.replace("my<|>", "My<|>"), "--setting", "add_bracket=true",
                       "--setting", "case_insensitive=false")
    assert by_name(comps, "MyClass")["complete"] == "Class("


def test_add_bracket_default_false(proj):
    comps = proj.query("complete", "def my_func():\n    pass\nmy_f<|>\n")
    assert by_name(comps, "my_func")["complete"] == "unc"


def test_add_bracket_explicit_false(proj):
    comps = proj.query("complete", "def my_func():\n    pass\nmy_f<|>\n",
                       "--setting", "add_bracket=FALSE")
    assert by_name(comps, "my_func")["complete"] == "unc"


def test_case_insensitive_default(proj):
    comps = proj.query("complete", "Value_one = 1\nvalue_<|>\n")
    assert names(comps) == ["Value_one"]


def test_case_insensitive_false(proj):
    comps = proj.query("complete", "Value_one = 1\nvalue_two = 2\nvalue_<|>\n",
                       "--setting", "case_insensitive=false")
    assert names(comps) == ["value_two"]


def test_boolean_setting_case_insensitive_value(proj):
    comps = proj.query("complete", "def my_func():\n    pass\nmy_f<|>\n",
                       "--setting", "add_bracket=True")
    assert by_name(comps, "my_func")["complete"] == "unc("


def test_dynamic_params_setting_accepted(proj):
    proj.query("infer", "def f(a):\n    return <|>a\nf(1)\n", "--setting", "dynamic_params=false")


@pytest.mark.parametrize("setting", ["bogus=true", "add_bracket=maybe", "add_bracket",
                                     "case_insensitive=1x", "=true"])
def test_invalid_setting_exits_1(proj, setting):
    fails(proj.raw("complete", "value_one = 1\nvalue_<|>\n", "--setting", setting))


@pytest.mark.parametrize("cmd", ["infer", "goto", "references", "context"])
def test_setting_accepted_on_other_commands(proj, cmd):
    proc = proj.raw(cmd, "def f():\n    x = 1\n    return <|>x\n",
                    "--setting", "case_insensitive=false")
    assert proc.returncode == 0, proc.stderr


def test_invalid_setting_on_infer_exits_1(proj):
    fails(proj.raw("infer", "x = 1\n<|>x\n", "--setting", "nope=false"))


def test_project_config_setting_respected_by_complete(proj):
    """Project config `smart_sys_path` affects completion of imported modules."""
    _subdir_proj(proj)
    proj.config({"smart_sys_path": False})
    comps = proj.query("complete", "import helper\nhelper.helper_<|>\n",
                       "--project", proj.root, rel="app/main.py")
    assert comps == []
