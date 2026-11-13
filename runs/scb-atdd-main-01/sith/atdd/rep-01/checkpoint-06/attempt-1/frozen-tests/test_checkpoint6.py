"""Acceptance tests for checkpoint 6: interpreter mode, environment
commands, project configuration, the `context` subcommand and global
`--setting` flags."""
import json
import os
import platform
import subprocess
import sys

import pytest

from conftest import MARK, run_sith


def put(base, rel, text):
    p = base.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def locate(src):
    assert src.count(MARK) == 1
    idx = src.index(MARK)
    before = src[:idx]
    return before.count("\n") + 1, len(before.split("\n")[-1]), src.replace(MARK, "")


def ok_json(r):
    assert r.returncode == 0, (r.stdout, r.stderr.decode(errors="replace"))
    out = r.stdout.decode("utf-8")
    assert out.endswith("\n")
    return json.loads(out)


def run_cmd(base, cmd, src, *extra, rel="main.py"):
    line, col, text = locate(src)
    path = put(base, rel, text)
    return run_sith(cmd, path, line, col, *extra, cwd=base)


def write_ns(base, namespaces, name="ns.json"):
    p = base / name
    p.write_text(json.dumps(namespaces), encoding="utf-8")
    return p


def comps(base, src, *extra, rel="main.py"):
    data = ok_json(run_cmd(base, "complete", src, *extra, rel=rel))
    assert isinstance(data["completions"], list)
    return data["completions"]


def defs(base, cmd, src, *extra, rel="main.py"):
    data = ok_json(run_cmd(base, cmd, src, *extra, rel=rel))
    assert isinstance(data["definitions"], list)
    return data["definitions"]


def entry(items, name):
    found = [c for c in items if c["name"] == name]
    assert found, f"{name!r} not in {[c['name'] for c in items]}"
    return found[0]


def names(items):
    return [c["name"] for c in items]


# ================================================================ interpreter


def test_interpreter_complete_merges_static_and_runtime(tmp_path):
    ns = write_ns(tmp_path, [{"zq_runtime": {"type": "int", "value": "5"}}])
    src = "zq_static = 1\nzq<|>\n"
    out = comps(tmp_path, src, "--interpreter", "--namespaces", ns)
    assert set(names(out)) == {"zq_static", "zq_runtime"}
    rt = entry(out, "zq_runtime")
    assert rt["type"] == "int"
    assert rt["description"] == "int (runtime)"
    assert rt["complete"] == "_runtime"
    st = entry(out, "zq_static")
    assert st["description"] == "instance of int"


def test_interpreter_complete_runtime_type_string_preserved(tmp_path):
    ns = write_ns(tmp_path, [{
        "zq_fn": {"type": "function", "value": "<function zq_fn>"},
        "zq_df": {"type": "DataFrame", "module": "pandas"},
    }])
    out = comps(tmp_path, "zq<|>\n", "--interpreter", "--namespaces", ns)
    assert entry(out, "zq_fn")["type"] == "function"
    assert entry(out, "zq_fn")["description"] == "function (runtime)"
    assert entry(out, "zq_df")["type"] == "DataFrame"
    assert entry(out, "zq_df")["description"] == "DataFrame (runtime)"


def test_interpreter_static_has_priority_in_completion(tmp_path):
    ns = write_ns(tmp_path, [{"ZqThing": {"type": "int", "value": "3"}}])
    src = "class ZqThing:\n    pass\nZq<|>\n"
    out = comps(tmp_path, src, "--interpreter", "--namespaces", ns)
    assert names(out).count("ZqThing") == 1
    e = entry(out, "ZqThing")
    assert e["type"] == "class"
    assert e["description"] == "class ZqThing"


def test_interpreter_first_namespace_wins_completion(tmp_path):
    ns = write_ns(tmp_path, [
        {"zq_dup": {"type": "str", "value": "'a'"}},
        {"zq_dup": {"type": "int", "value": "1"}, "zq_other": {"type": "list"}},
    ])
    out = comps(tmp_path, "zq<|>\n", "--interpreter", "--namespaces", ns)
    assert names(out).count("zq_dup") == 1
    assert entry(out, "zq_dup")["type"] == "str"
    assert entry(out, "zq_dup")["description"] == "str (runtime)"
    assert entry(out, "zq_other")["type"] == "list"


def test_interpreter_infer_runtime_fallback(tmp_path):
    ns = write_ns(tmp_path, [{"zq_val": {"type": "int", "value": "42"}}])
    d = defs(tmp_path, "infer", "print(<|>zq_val)\n", "--interpreter", "--namespaces", ns)
    assert len(d) == 1
    assert d[0]["type"] == "int"
    assert d[0]["description"] == "int (runtime)"


def test_interpreter_goto_runtime_fallback(tmp_path):
    ns = write_ns(tmp_path, [{"zq_val": {"type": "dict", "value": "{}"}}])
    d = defs(tmp_path, "goto", "<|>zq_val\n", "--interpreter", "--namespaces", ns)
    assert len(d) == 1
    assert d[0]["type"] == "dict"
    assert d[0]["description"] == "dict (runtime)"


def test_interpreter_infer_first_namespace_wins(tmp_path):
    ns = write_ns(tmp_path, [
        {"zq_val": {"type": "float"}},
        {"zq_val": {"type": "str"}},
    ])
    d = defs(tmp_path, "infer", "<|>zq_val\n", "--interpreter", "--namespaces", ns)
    assert [(x["type"], x["description"]) for x in d] == [("float", "float (runtime)")]


def test_interpreter_goto_first_namespace_wins(tmp_path):
    ns = write_ns(tmp_path, [
        {"zq_val": {"type": "float"}},
        {"zq_val": {"type": "str"}},
    ])
    d = defs(tmp_path, "goto", "<|>zq_val\n", "--interpreter", "--namespaces", ns)
    assert [(x["type"], x["description"]) for x in d] == [("float", "float (runtime)")]


def test_interpreter_static_has_priority_in_infer_and_goto(tmp_path):
    ns = write_ns(tmp_path, [{"zq_val": {"type": "str", "value": "'x'"}}])
    src = "zq_val = 1\n<|>zq_val\n"
    plain_inf = defs(tmp_path, "infer", src)
    inf = defs(tmp_path, "infer", src, "--interpreter", "--namespaces", ns)
    assert inf == plain_inf
    assert all("(runtime)" not in x["description"] for x in inf)
    plain_goto = defs(tmp_path, "goto", src)
    gt = defs(tmp_path, "goto", src, "--interpreter", "--namespaces", ns)
    assert gt == plain_goto
    assert [x["line"] for x in gt] == [1]


def test_interpreter_without_namespaces_is_normal_mode(tmp_path):
    src = "import os\nclass Foo:\n    pass\nfoo = Foo()\nf<|>\n"
    a = run_cmd(tmp_path, "complete", src)
    b = run_cmd(tmp_path, "complete", src, "--interpreter")
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout
    src2 = "class Foo:\n    pass\nfoo = Foo()\n<|>foo\n"
    for cmd in ("infer", "goto"):
        a = run_cmd(tmp_path, cmd, src2)
        b = run_cmd(tmp_path, cmd, src2, "--interpreter")
        assert a.returncode == 0, a.stderr
        assert a.stdout == b.stdout
    src3 = "def f(a, b):\n    pass\nf(1, <|>)\n"
    a = run_cmd(tmp_path, "signatures", src3)
    b = run_cmd(tmp_path, "signatures", src3, "--interpreter")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


def test_interpreter_signatures_accepts_namespaces(tmp_path):
    ns = write_ns(tmp_path, [{"zq_val": {"type": "int"}}])
    src = "def f(a, b):\n    pass\nf(1, <|>)\n"
    plain = ok_json(run_cmd(tmp_path, "signatures", src))
    data = ok_json(run_cmd(tmp_path, "signatures", src, "--interpreter", "--namespaces", ns))
    assert data == plain
    assert [s["index"] for s in data["signatures"]] == [1]


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_fails(tmp_path, cmd):
    ns = write_ns(tmp_path, [{"zq_val": {"type": "int"}}])
    r = run_cmd(tmp_path, cmd, "<|>zq_val\n", "--namespaces", ns)
    assert r.returncode == 1
    assert r.stderr.strip() or r.stdout.strip()


def test_interpreter_empty_namespaces_list(tmp_path):
    ns = write_ns(tmp_path, [])
    src = "zq_static = 1\nzq<|>\n"
    a = run_cmd(tmp_path, "complete", src)
    b = run_cmd(tmp_path, "complete", src, "--interpreter", "--namespaces", ns)
    assert b.returncode == 0, b.stderr
    assert a.stdout == b.stdout


def test_interpreter_runtime_names_filtered_by_prefix(tmp_path):
    ns = write_ns(tmp_path, [{"zq_a": {"type": "int"}, "other_b": {"type": "int"}}])
    out = comps(tmp_path, "zq<|>\n", "--interpreter", "--namespaces", ns)
    assert "zq_a" in names(out)
    assert "other_b" not in names(out)


# ================================================================ context


def ctx(base, src):
    data = ok_json(run_cmd(base, "context", src, "--project", base))
    assert isinstance(data["context"], list)
    return data["context"]


def test_context_module_level_empty(tmp_path):
    assert ctx(tmp_path, "x = 1\n<|>y = 2\n") == []


def test_context_nested_class_method(tmp_path):
    src = (
        "class Outer:\n"
        "    def method(self):\n"
        "        x = 1\n"
        "        <|>return x\n"
    )
    assert ctx(tmp_path, src) == [
        {"name": "Outer", "type": "class", "line": 1, "column": 0},
        {"name": "method", "type": "function", "line": 2, "column": 4},
    ]


def test_context_nested_functions(tmp_path):
    src = (
        "import os\n"
        "\n"
        "def outer():\n"
        "    def inner():\n"
        "        <|>pass\n"
        "    return inner\n"
    )
    assert ctx(tmp_path, src) == [
        {"name": "outer", "type": "function", "line": 3, "column": 0},
        {"name": "inner", "type": "function", "line": 4, "column": 4},
    ]


def test_context_after_function_body_is_module(tmp_path):
    src = "def f():\n    return 1\n\n<|>z = 3\n"
    assert ctx(tmp_path, src) == []


def test_context_class_body(tmp_path):
    src = "class A:\n    x = 1\n    <|>y = 2\n"
    assert ctx(tmp_path, src) == [{"name": "A", "type": "class", "line": 1, "column": 0}]


# ================================================================ settings


def test_setting_case_insensitive_false(tmp_path):
    out = comps(tmp_path, "pr<|>", "--setting", "case_insensitive=false")
    assert "print" in names(out) and "property" in names(out)
    assert "ProcessLookupError" not in names(out)


def test_setting_case_insensitive_true_default(tmp_path):
    out = comps(tmp_path, "pr<|>", "--setting", "case_insensitive=TRUE")
    assert "ProcessLookupError" in names(out)


def test_setting_add_bracket(tmp_path):
    src = "def my_func():\n    pass\nclass MyClass:\n    pass\nmy_value = 1\nmy<|>\n"
    out = comps(tmp_path, src, "--setting", "add_bracket=true")
    assert entry(out, "my_func")["complete"] == "_func("
    assert entry(out, "MyClass")["complete"] == "Class("
    assert entry(out, "my_value")["complete"] == "_value"


def test_setting_add_bracket_default_false(tmp_path):
    src = "def my_func():\n    pass\nmy<|>\n"
    out = comps(tmp_path, src)
    assert entry(out, "my_func")["complete"] == "_func"


def test_setting_dynamic_params_false(tmp_path):
    base_src = "def f(x):\n    return <|>x\n"
    with_call = base_src + "\nf(5)\n"
    on = defs(tmp_path, "infer", with_call)
    assert [d["full_name"] for d in on] == ["builtins.int"]
    no_call = defs(tmp_path, "infer", base_src, rel="other.py")
    off = defs(tmp_path, "infer", with_call, "--setting", "dynamic_params=false")
    assert off == no_call
    assert "builtins.int" not in [d["full_name"] for d in off]


def test_multiple_settings(tmp_path):
    src = "def my_func():\n    pass\ndef My_Other():\n    pass\nmy<|>\n"
    out = comps(tmp_path, src, "--setting", "case_insensitive=false",
                "--setting", "add_bracket=True")
    assert names(out) == ["my_func"]
    assert out[0]["complete"] == "_func("


@pytest.mark.parametrize("setting", ["bogus_setting=true", "case_insensitive=maybe",
                                     "add_bracket", "dynamic_params=1x"])
def test_invalid_setting_fails(tmp_path, setting):
    r = run_cmd(tmp_path, "complete", "pr<|>", "--setting", setting)
    assert r.returncode == 1
    assert b"completions" not in r.stdout


def test_setting_accepted_by_other_commands(tmp_path):
    r = run_cmd(tmp_path, "infer", "x = 1\n<|>x\n", "--setting", "case_insensitive=false")
    assert r.returncode == 0, r.stderr
    r = run_cmd(tmp_path, "context", "x = 1\n<|>x\n", "--setting", "add_bracket=false")
    assert r.returncode == 0, r.stderr


def test_setting_smart_sys_path_false_disables_project_root(tmp_path):
    put(tmp_path, "zqhelper.py", "def zq_fn():\n    pass\n")
    src = "from zqhelper import zq_fn\n<|>zq_fn\n"
    on = defs(tmp_path, "infer", src, "--project", tmp_path)
    assert [d["name"] for d in on] == ["zq_fn"]
    off = defs(tmp_path, "infer", src, "--project", tmp_path,
               "--setting", "smart_sys_path=false")
    assert off == []


# ================================================================ project init


def read_cfg(d):
    p = d / ".sith" / "project.json"
    assert p.is_file()
    return json.loads(p.read_text(encoding="utf-8"))


def test_project_init_defaults(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    r = run_sith("project", "init", proj, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    cfg = read_cfg(proj)
    assert cfg["environment_path"] == ""
    assert cfg["sys_path"] == []
    assert cfg["added_sys_path"] == []
    assert cfg["smart_sys_path"] is True


def test_project_init_current_dir(tmp_path):
    r = run_sith("project", "init", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    cfg = read_cfg(tmp_path)
    assert cfg["environment_path"] == ""
    assert cfg["smart_sys_path"] is True


def test_project_init_with_flags(tmp_path):
    r = run_sith("project", "init", tmp_path, "--environment", sys.executable,
                 "--sys-path", "/a,/b", "--added-sys-path", "/c", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    cfg = read_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == ["/a", "/b"]
    assert cfg["added_sys_path"] == ["/c"]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    r = run_sith("project", "init", tmp_path, "--sys-path", "/a,/b",
                 "--added-sys-path", "/c", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    r = run_sith("project", "init", tmp_path, "--added-sys-path", "/d,/e", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    cfg = read_cfg(tmp_path)
    assert cfg["sys_path"] == ["/a", "/b"]
    assert cfg["added_sys_path"] == ["/d", "/e"]
    assert cfg["environment_path"] == ""
    assert cfg["smart_sys_path"] is True


def test_project_init_preserves_manual_fields(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps({
        "environment_path": "/usr/bin/python3",
        "sys_path": [],
        "added_sys_path": ["/x"],
        "smart_sys_path": False,
    }), encoding="utf-8")
    r = run_sith("project", "init", tmp_path, "--sys-path", "/s", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    cfg = read_cfg(tmp_path)
    assert cfg["environment_path"] == "/usr/bin/python3"
    assert cfg["sys_path"] == ["/s"]
    assert cfg["added_sys_path"] == ["/x"]
    assert cfg["smart_sys_path"] is False


def write_cfg(proj, **fields):
    cfg = {"environment_path": "", "sys_path": [], "added_sys_path": [], "smart_sys_path": True}
    cfg.update(fields)
    (proj / ".sith").mkdir(parents=True, exist_ok=True)
    (proj / ".sith" / "project.json").write_text(json.dumps(cfg), encoding="utf-8")


EXT = "\ndef zq_ext():\n    return 1\n"


def test_project_added_sys_path_resolves_module(tmp_path):
    proj = tmp_path / "proj"
    put(tmp_path, "libs/zqext.py", EXT)
    src = "from zqext import zq_ext\n<|>zq_ext\n"
    before = defs(proj, "infer", src, "--project", proj)
    assert before == []
    write_cfg(proj, added_sys_path=[str(tmp_path / "libs")])
    after = defs(proj, "infer", src, "--project", proj)
    assert [(d["name"], d["type"], d["line"]) for d in after] == [("zq_ext", "function", 2)]


def test_project_config_found_without_project_flag(tmp_path):
    proj = tmp_path / "proj"
    put(tmp_path, "libs/zqext.py", EXT)
    write_cfg(proj, added_sys_path=[str(tmp_path / "libs")])
    out = comps(proj, "import zqe<|>\n")
    assert "zqext" in names(out)


def test_project_added_sys_path_goto_follow(tmp_path):
    proj = tmp_path / "proj"
    put(tmp_path, "libs/zqext.py", EXT)
    write_cfg(proj, added_sys_path=[str(tmp_path / "libs")])
    d = defs(proj, "goto", "from zqext import zq_ext\n<|>zq_ext\n",
             "--follow-imports", "--project", proj)
    assert [(x["name"], x["line"], x["column"]) for x in d] == [("zq_ext", 2, 4)]


def test_project_sys_path_explicit(tmp_path):
    proj = tmp_path / "proj"
    put(tmp_path, "libs/zqext.py", EXT)
    write_cfg(proj, sys_path=[str(tmp_path / "libs")])
    d = defs(proj, "infer", "from zqext import zq_ext\n<|>zq_ext\n", "--project", proj)
    assert [x["name"] for x in d] == ["zq_ext"]


def test_project_smart_sys_path_false(tmp_path):
    proj = tmp_path / "proj"
    put(proj, "zqhelper.py", "def zq_fn():\n    pass\n")
    src = "from zqhelper import zq_fn\n<|>zq_fn\n"
    assert [x["name"] for x in defs(proj, "infer", src, "--project", proj)] == ["zq_fn"]
    write_cfg(proj, smart_sys_path=False)
    assert defs(proj, "infer", src, "--project", proj) == []
    # explicitly configured paths still participate
    write_cfg(proj, smart_sys_path=False, added_sys_path=[str(proj)])
    assert [x["name"] for x in defs(proj, "infer", src, "--project", proj)] == ["zq_fn"]


def test_setting_overrides_project_config(tmp_path):
    proj = tmp_path / "proj"
    put(proj, "zqhelper.py", "def zq_fn():\n    pass\n")
    write_cfg(proj, smart_sys_path=False)
    src = "from zqhelper import zq_fn\n<|>zq_fn\n"
    assert defs(proj, "infer", src, "--project", proj) == []
    d = defs(proj, "infer", src, "--project", proj, "--setting", "smart_sys_path=true")
    assert [x["name"] for x in d] == ["zq_fn"]


# ================================================================ env


ENV_KEYS = {"executable", "version", "is_virtualenv"}


def env_list_of(data):
    if isinstance(data, list):
        return data
    assert isinstance(data, dict)
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def env_obj_of(data):
    assert isinstance(data, dict)
    if "executable" in data:
        return data
    objs = [v for v in data.values() if isinstance(v, dict)]
    assert len(objs) == 1, data
    return objs[0]


def vkey(v):
    return tuple(int(p) for p in v.split(".") if p.isdigit())


def check_envs(envs):
    for e in envs:
        assert ENV_KEYS <= set(e), e
        assert os.path.isabs(e["executable"])
        assert isinstance(e["is_virtualenv"], bool)
        assert isinstance(e["version"], str) and e["version"][0].isdigit()
    keys = [(tuple(-x for x in vkey(e["version"])), e["executable"]) for e in envs]
    assert keys == sorted(keys)
    real = [os.path.realpath(e["executable"]) for e in envs]
    assert len(real) == len(set(real))


def test_env_list(tmp_path):
    r = run_sith("env", "list", cwd=tmp_path, timeout=55)
    envs = env_list_of(ok_json(r))
    check_envs(envs)


def test_env_info_current_python(tmp_path):
    r = run_sith("env", "info", sys.executable, cwd=tmp_path, timeout=55)
    info = env_obj_of(ok_json(r))
    assert ENV_KEYS | {"prefix", "sys_path"} <= set(info)
    assert os.path.isabs(info["executable"])
    assert info["version"] == platform.python_version()
    assert os.path.realpath(info["prefix"]) == os.path.realpath(sys.prefix)
    assert info["is_virtualenv"] == (sys.prefix != sys.base_prefix)
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert info["sys_path"]


def test_env_info_default(tmp_path):
    r = run_sith("env", "info", cwd=tmp_path, timeout=55)
    if r.returncode == 0:
        info = env_obj_of(json.loads(r.stdout))
        assert ENV_KEYS | {"prefix", "sys_path"} <= set(info)
    else:
        # no python3 on PATH is acceptable only as an error exit
        assert r.returncode == 1


def test_env_info_missing_executable(tmp_path):
    r = run_sith("env", "info", tmp_path / "no_such_python", cwd=tmp_path, timeout=55)
    assert r.returncode == 1


def test_env_info_not_python(tmp_path):
    fake = tmp_path / "fakepy"
    fake.write_text("not a python\n", encoding="utf-8")
    r = run_sith("env", "info", fake, cwd=tmp_path, timeout=55)
    assert r.returncode == 1


@pytest.fixture
def venv_dir(tmp_path):
    envs = tmp_path / "envs"
    envs.mkdir()
    target = envs / "zqvenv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(target)],
                   check=True, capture_output=True, timeout=55)
    (envs / "not_a_venv").mkdir()
    return envs, target


def venv_python(target):
    if os.name == "nt":
        return target / "Scripts" / "python.exe"
    return target / "bin" / "python"


def test_env_info_virtualenv(tmp_path, venv_dir):
    _, target = venv_dir
    r = run_sith("env", "info", venv_python(target), cwd=tmp_path, timeout=55)
    info = env_obj_of(ok_json(r))
    assert info["is_virtualenv"] is True
    assert os.path.realpath(info["prefix"]) == os.path.realpath(target)
    assert info["version"] == platform.python_version()


def test_env_find_virtualenvs_path(tmp_path, venv_dir):
    envs, target = venv_dir
    work = tmp_path / "work"
    work.mkdir()
    r = run_sith("env", "find-virtualenvs", "--path", envs, cwd=work, timeout=55)
    found = env_list_of(ok_json(r))
    check_envs(found)
    assert all(e["is_virtualenv"] is True for e in found)
    root = os.path.realpath(target)
    hits = [e for e in found
            if os.path.realpath(os.path.dirname(os.path.dirname(e["executable"]))) == root
            or os.path.abspath(e["executable"]).startswith(str(target))
            or os.path.abspath(e["executable"]).startswith(root)]
    assert len(hits) == 1, found
    assert hits[0]["version"] == platform.python_version()


def test_env_find_virtualenvs_dot_venv_in_cwd(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    target = work / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(target)],
                   check=True, capture_output=True, timeout=55)
    r = run_sith("env", "find-virtualenvs", cwd=work, timeout=55)
    found = env_list_of(ok_json(r))
    check_envs(found)
    root = os.path.realpath(target)
    assert any(os.path.abspath(e["executable"]).startswith((str(target), root)) for e in found), found


def test_env_commands_do_not_write(tmp_path, venv_dir):
    envs, _ = venv_dir
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    run_sith("env", "find-virtualenvs", "--path", envs, cwd=tmp_path, timeout=55)
    run_sith("env", "info", sys.executable, cwd=tmp_path, timeout=55)
    after = sorted(str(p) for p in tmp_path.rglob("*"))
    assert before == after
    assert not (tmp_path / ".sith").exists()
