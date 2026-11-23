"""Acceptance tests for checkpoint 6: interpreter mode (--interpreter /
--namespaces), `env` commands, `project init` + project config loading,
`context` subcommand and global `--setting` flags."""

import json
import os
import platform
import subprocess
import sys

import pytest

from conftest import run_sith

DEF_KEYS = {"name", "type", "full_name", "module_path", "line", "column",
            "description", "docstring"}
ENV_KEYS = {"executable", "version", "is_virtualenv"}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _end(source, line=None):
    lines = source.split("\n")
    if line is None:
        line = len(lines)
    return line, len(lines[line - 1])


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _ns_file(tmp_path, namespaces, name="ns.json"):
    p = tmp_path / name
    p.write_text(json.dumps(namespaces), encoding="utf-8")
    return p


def _ok(res):
    assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
    return json.loads(res.stdout)


def _completions(res):
    data = _ok(res)
    assert list(data.keys()) == ["completions"]
    return data["completions"]


def _definitions(res):
    data = _ok(res)
    assert list(data.keys()) == ["definitions"]
    for d in data["definitions"]:
        assert set(d.keys()) == DEF_KEYS, d
    return data["definitions"]


def _by_name(items, name):
    found = [c for c in items if c["name"] == name]
    assert found, f"{name!r} not in {[c['name'] for c in items]}"
    return found


def _env_items(data):
    """Environment list output: accept a bare list or a single-key object."""
    if isinstance(data, list):
        items = data
    else:
        assert isinstance(data, dict) and len(data) == 1, data
        items = next(iter(data.values()))
    assert isinstance(items, list)
    for e in items:
        assert ENV_KEYS <= set(e.keys()), e
        assert isinstance(e["executable"], str)
        assert os.path.isabs(e["executable"])
        assert isinstance(e["version"], str)
        assert isinstance(e["is_virtualenv"], bool)
    return items


def _env_obj(data):
    """`env info` output: accept the object itself or a single-key wrapper."""
    assert isinstance(data, dict)
    if "executable" in data:
        return data
    assert len(data) == 1, data
    inner = next(iter(data.values()))
    assert isinstance(inner, dict) and "executable" in inner, data
    return inner


def _version_key(v):
    parts = []
    for p in v.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _assert_env_sorted(items):
    for a, b in zip(items, items[1:]):
        ka, kb = _version_key(a["version"]), _version_key(b["version"])
        assert ka >= kb, (a, b)
        if ka == kb:
            assert a["executable"] <= b["executable"], (a, b)


# ---------------------------------------------------------------------------
# Interpreter mode
# ---------------------------------------------------------------------------

def test_interpreter_completion_includes_runtime_names(tmp_path):
    src = "x = 1\nruntime_v"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"runtime_value": {"type": "int", "value": "42"}}])
    line, col = _end(src)
    comps = _completions(run_sith(
        ["complete", str(f), str(line), str(col), "--interpreter",
         "--namespaces", str(ns)], tmp_path))
    items = _by_name(comps, "runtime_value")
    assert len(items) == 1
    assert items[0]["type"] == "int"
    assert items[0]["description"] == "int (runtime)"
    assert items[0]["complete"] == "alue"


def test_interpreter_completion_merges_static_and_runtime(tmp_path):
    src = "shared_static = 1\nshared_"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"shared_runtime": {"type": "str", "value": "'a'"}}])
    line, col = _end(src)
    comps = _completions(run_sith(
        ["complete", str(f), str(line), str(col), "--interpreter",
         "--namespaces", str(ns)], tmp_path))
    names = [c["name"] for c in comps]
    assert "shared_static" in names
    assert "shared_runtime" in names
    assert _by_name(comps, "shared_runtime")[0]["description"] == "str (runtime)"


def test_interpreter_completion_static_has_priority(tmp_path):
    src = "dupname = 1\ndupn"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"dupname": {"type": "str", "value": "'x'"}}])
    line, col = _end(src)
    comps = _completions(run_sith(
        ["complete", str(f), str(line), str(col), "--interpreter",
         "--namespaces", str(ns)], tmp_path))
    items = _by_name(comps, "dupname")
    assert len(items) == 1
    assert items[0]["description"] != "str (runtime)"
    assert items[0]["type"] != "str"


def test_interpreter_completion_first_namespace_wins(tmp_path):
    src = "pass\nfirstwin"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [
        {"firstwins": {"type": "int", "value": "1"}},
        {"firstwins": {"type": "str", "value": "'s'"}},
    ])
    line, col = _end(src)
    comps = _completions(run_sith(
        ["complete", str(f), str(line), str(col), "--interpreter",
         "--namespaces", str(ns)], tmp_path))
    items = _by_name(comps, "firstwins")
    assert len(items) == 1
    assert items[0]["type"] == "int"
    assert items[0]["description"] == "int (runtime)"


def test_interpreter_completion_later_namespace_adds_new_names(tmp_path):
    src = "pass\nnsname_"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [
        {"nsname_a": {"type": "int"}},
        {"nsname_b": {"type": "function", "name": "orig_b"}},
    ])
    line, col = _end(src)
    comps = _completions(run_sith(
        ["complete", str(f), str(line), str(col), "--interpreter",
         "--namespaces", str(ns)], tmp_path))
    assert _by_name(comps, "nsname_a")[0]["description"] == "int (runtime)"
    b = _by_name(comps, "nsname_b")[0]
    assert b["type"] == "function"
    assert b["description"] == "function (runtime)"


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_interpreter_infer_goto_runtime_fallback(tmp_path, cmd):
    src = "result = rt_func\n"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"rt_func": {"type": "function",
                                          "value": "<function rt_func>",
                                          "module": "mymod"}}])
    col = src.index("rt_func")
    defs = _definitions(run_sith(
        [cmd, str(f), "1", str(col), "--interpreter", "--namespaces", str(ns)],
        tmp_path))
    assert len(defs) >= 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["description"] == "function (runtime)"


@pytest.mark.parametrize("cmd", ["infer", "goto"])
def test_interpreter_infer_goto_first_namespace_wins(tmp_path, cmd):
    src = "use = rt_obj\n"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [
        {"rt_obj": {"type": "list", "value": "[1, 2]"}},
        {"rt_obj": {"type": "dict", "value": "{}"}},
    ])
    col = src.index("rt_obj")
    defs = _definitions(run_sith(
        [cmd, str(f), "1", str(col), "--interpreter", "--namespaces", str(ns)],
        tmp_path))
    assert len(defs) == 1
    assert defs[0]["type"] == "list"
    assert defs[0]["description"] == "list (runtime)"


def test_interpreter_infer_static_has_priority(tmp_path):
    src = "val = 1\nval\n"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"val": {"type": "str", "value": "'s'"}}])
    base = _definitions(run_sith(["infer", str(f), "2", "0"], tmp_path))
    defs = _definitions(run_sith(
        ["infer", str(f), "2", "0", "--interpreter", "--namespaces", str(ns)],
        tmp_path))
    assert defs == base
    assert all(d["description"] != "str (runtime)" for d in defs)


def test_interpreter_goto_static_has_priority(tmp_path):
    src = "def stat():\n    pass\nstat\n"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"stat": {"type": "int"}}])
    defs = _definitions(run_sith(
        ["goto", str(f), "3", "0", "--interpreter", "--namespaces", str(ns)],
        tmp_path))
    assert len(defs) == 1
    assert defs[0]["line"] == 1
    assert defs[0]["type"] == "function"
    assert defs[0]["description"] != "int (runtime)"


def test_interpreter_signatures_accepts_flags(tmp_path):
    src = "def add(a, b):\n    pass\nadd(1, "
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"other": {"type": "int"}}])
    line, col = _end(src)
    base = _ok(run_sith(["signatures", str(f), str(line), str(col)], tmp_path))
    data = _ok(run_sith(
        ["signatures", str(f), str(line), str(col), "--interpreter",
         "--namespaces", str(ns)], tmp_path))
    assert data == base
    assert data["signatures"][0]["name"] == "add"
    assert data["signatures"][0]["index"] == 1


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_interpreter_without_namespaces_is_normal_mode(tmp_path, cmd):
    src = "def foo(a):\n    return 1\nfoobar = foo(\nfo"
    f = _write(tmp_path / "main.py", src)
    if cmd == "signatures":
        line, col = 3, len("foobar = foo(")
    elif cmd == "complete":
        line, col = 4, 2
    else:
        line, col = 3, len("foobar = ")
    plain = run_sith([cmd, str(f), str(line), str(col)], tmp_path)
    interp = run_sith([cmd, str(f), str(line), str(col), "--interpreter"],
                      tmp_path)
    assert plain.returncode == 0, plain.stderr
    assert interp.returncode == 0, interp.stderr
    assert interp.stdout == plain.stdout


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_exits_1(tmp_path, cmd):
    src = "x = 1\nx\n"
    f = _write(tmp_path / "main.py", src)
    ns = _ns_file(tmp_path, [{"x": {"type": "int"}}])
    res = run_sith([cmd, str(f), "2", "1", "--namespaces", str(ns)], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_interpreter_runtime_name_absent_without_namespaces(tmp_path):
    src = "pass\nruntime_on"
    f = _write(tmp_path / "main.py", src)
    line, col = _end(src)
    comps = _completions(run_sith(
        ["complete", str(f), str(line), str(col), "--interpreter"], tmp_path))
    assert "runtime_only" not in [c["name"] for c in comps]


# ---------------------------------------------------------------------------
# env commands
# ---------------------------------------------------------------------------

def test_env_list_format_sorted_and_deduplicated(tmp_path):
    items = _env_items(_ok(run_sith(["env", "list"], tmp_path)))
    _assert_env_sorted(items)
    resolved = [os.path.realpath(e["executable"]) for e in items]
    assert len(resolved) == len(set(resolved))


def test_env_list_is_deterministic(tmp_path):
    a = run_sith(["env", "list"], tmp_path)
    b = run_sith(["env", "list"], tmp_path)
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout


def test_env_info_current_interpreter(tmp_path):
    exe = sys.executable
    info = _env_obj(_ok(run_sith(["env", "info", exe], tmp_path)))
    assert ENV_KEYS | {"prefix", "sys_path"} <= set(info.keys())
    assert os.path.isabs(info["executable"])
    assert os.path.realpath(info["executable"]) == os.path.realpath(exe)
    assert info["version"] == platform.python_version()
    assert info["is_virtualenv"] == (sys.prefix != sys.base_prefix)
    assert os.path.realpath(info["prefix"]) == os.path.realpath(sys.prefix)
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert info["sys_path"]


def test_env_info_default_executable(tmp_path):
    res = run_sith(["env", "info"], tmp_path)
    if res.returncode == 0:
        info = _env_obj(json.loads(res.stdout))
        assert ENV_KEYS | {"prefix", "sys_path"} <= set(info.keys())
        assert isinstance(info["sys_path"], list)
    else:
        # Only acceptable if no python3 is available at all.
        assert res.returncode == 1


def test_env_info_missing_executable_exits_1(tmp_path):
    res = run_sith(["env", "info", str(tmp_path / "no_such_python")], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_env_info_not_a_python_exits_1(tmp_path):
    bogus = tmp_path / "notpython.txt"
    bogus.write_text("hello\n", encoding="utf-8")
    res = run_sith(["env", "info", str(bogus)], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def _make_venv(path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(path)],
                   check=True, capture_output=True, timeout=50)
    if os.name == "nt":
        return path / "Scripts" / "python.exe"
    return path / "bin" / "python"


def _matches_venv(entry, venv_dir, venv_python):
    exe = entry["executable"]
    vd = os.path.realpath(str(venv_dir))
    if os.path.realpath(os.path.dirname(os.path.dirname(exe))) == vd:
        return True
    if os.path.abspath(exe).startswith(str(venv_dir)) or \
            os.path.abspath(exe).startswith(vd):
        return True
    return False


def test_env_find_virtualenvs_with_path(tmp_path):
    envs = tmp_path / "envs"
    envs.mkdir()
    py = _make_venv(envs / "myenv")
    (envs / "not_an_env").mkdir()
    _write(envs / "not_an_env" / "readme.txt", "x\n")
    work = tmp_path / "work"
    work.mkdir()
    res = run_sith(["env", "find-virtualenvs", "--path", str(envs)], work)
    items = _env_items(_ok(res))
    assert all(e["is_virtualenv"] is True for e in items)
    matching = [e for e in items if _matches_venv(e, envs / "myenv", py)]
    assert len(matching) == 1
    assert matching[0]["version"] == platform.python_version()
    assert not any("not_an_env" in e["executable"] for e in items)
    _assert_env_sorted(items)


def test_env_find_virtualenvs_dot_venv_in_cwd(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    py = _make_venv(work / ".venv")
    res = run_sith(["env", "find-virtualenvs"], work)
    items = _env_items(_ok(res))
    assert all(e["is_virtualenv"] is True for e in items)
    assert any(_matches_venv(e, work / ".venv", py) for e in items)


def test_env_commands_do_not_write_project_config(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    run_sith(["env", "list"], work)
    run_sith(["env", "find-virtualenvs"], work)
    run_sith(["env", "info", sys.executable], work)
    assert not (work / ".sith").exists()


# ---------------------------------------------------------------------------
# project init
# ---------------------------------------------------------------------------

def _cfg(d):
    return json.loads((d / ".sith" / "project.json").read_text(encoding="utf-8"))


def test_project_init_defaults(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    res = run_sith(["project", "init", str(proj)], tmp_path)
    assert res.returncode == 0, res.stderr
    cfg = _cfg(proj)
    assert cfg["environment_path"] == ""
    assert cfg["sys_path"] == []
    assert cfg["added_sys_path"] == []
    assert cfg["smart_sys_path"] is True


def test_project_init_defaults_to_cwd(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    res = run_sith(["project", "init"], proj)
    assert res.returncode == 0, res.stderr
    cfg = _cfg(proj)
    assert cfg["environment_path"] == ""
    assert cfg["smart_sys_path"] is True


def test_project_init_with_flags(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    a, b, c = str(tmp_path / "a"), str(tmp_path / "b"), str(tmp_path / "c")
    res = run_sith(["project", "init", str(proj), "--environment", sys.executable,
                    "--sys-path", f"{a},{b}", "--added-sys-path", c], tmp_path)
    assert res.returncode == 0, res.stderr
    cfg = _cfg(proj)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a, b]
    assert cfg["added_sys_path"] == [c]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    extra = str(tmp_path / "extra")
    assert run_sith(["project", "init", str(proj), "--environment",
                     sys.executable], tmp_path).returncode == 0
    assert run_sith(["project", "init", str(proj), "--added-sys-path", extra],
                    tmp_path).returncode == 0
    cfg = _cfg(proj)
    assert cfg["environment_path"] == sys.executable
    assert cfg["added_sys_path"] == [extra]
    assert cfg["sys_path"] == []


def test_project_init_preserves_manual_fields(tmp_path):
    proj = tmp_path / "proj"
    _write(proj / ".sith" / "project.json", json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [],
        "smart_sys_path": False}))
    extra = str(tmp_path / "x")
    assert run_sith(["project", "init", str(proj), "--added-sys-path", extra],
                    tmp_path).returncode == 0
    cfg = _cfg(proj)
    assert cfg["smart_sys_path"] is False
    assert cfg["added_sys_path"] == [extra]


# ---------------------------------------------------------------------------
# project config loading
# ---------------------------------------------------------------------------

def _ext_layout(tmp_path):
    proj = tmp_path / "proj"
    ext = tmp_path / "ext"
    _write(ext / "extlib.py", "VALUE = 1\ndef helper():\n    pass\n")
    _write(proj / "main.py", "import extlib\nextlib.\n")
    return proj, ext


def _ext_completion_names(tmp_path, proj, *extra):
    res = run_sith(["complete", str(proj / "main.py"), "2", "7",
                    "--project", str(proj), *extra], tmp_path)
    return [c["name"] for c in _completions(res)]


def test_added_sys_path_from_project_init_resolves_imports(tmp_path):
    proj, ext = _ext_layout(tmp_path)
    assert "helper" not in _ext_completion_names(tmp_path, proj)
    assert run_sith(["project", "init", str(proj), "--added-sys-path", str(ext)],
                    tmp_path).returncode == 0
    names = _ext_completion_names(tmp_path, proj)
    assert "helper" in names and "VALUE" in names


def test_added_sys_path_goto_follow_imports(tmp_path):
    proj, ext = _ext_layout(tmp_path)
    _write(proj / "main.py", "from extlib import helper\nhelper()\n")
    _write(proj / ".sith" / "project.json", json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [str(ext)],
        "smart_sys_path": True}))
    defs = _definitions(run_sith(
        ["goto", str(proj / "main.py"), "2", "0", "--follow-imports",
         "--project", str(proj)], tmp_path))
    assert len(defs) == 1
    assert os.path.realpath(defs[0]["module_path"]) == \
        os.path.realpath(str(ext / "extlib.py"))
    assert defs[0]["line"] == 2


def test_explicit_sys_path_resolves_imports(tmp_path):
    proj, ext = _ext_layout(tmp_path)
    _write(proj / ".sith" / "project.json", json.dumps({
        "environment_path": "", "sys_path": [str(ext)], "added_sys_path": [],
        "smart_sys_path": True}))
    assert "helper" in _ext_completion_names(tmp_path, proj)


def test_smart_sys_path_false_disables_project_root(tmp_path):
    proj = tmp_path / "proj"
    _write(proj / "localmod.py", "LOCAL_THING = 1\n")
    _write(proj / "main.py", "import localmod\nlocalmod.\n")
    args = ["complete", str(proj / "main.py"), "2", "9", "--project", str(proj)]
    assert "LOCAL_THING" in [c["name"] for c in
                             _completions(run_sith(args, tmp_path))]
    _write(proj / ".sith" / "project.json", json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [],
        "smart_sys_path": False}))
    assert "LOCAL_THING" not in [c["name"] for c in
                                 _completions(run_sith(args, tmp_path))]
    # CLI --setting overrides project config.
    names = [c["name"] for c in _completions(
        run_sith(args + ["--setting", "smart_sys_path=true"], tmp_path))]
    assert "LOCAL_THING" in names


def test_smart_sys_path_false_with_added_path(tmp_path):
    proj, ext = _ext_layout(tmp_path)
    _write(proj / ".sith" / "project.json", json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [str(ext)],
        "smart_sys_path": False}))
    assert "helper" in _ext_completion_names(tmp_path, proj)


def test_setting_smart_sys_path_false_on_cli(tmp_path):
    proj = tmp_path / "proj"
    _write(proj / "localmod.py", "LOCAL_THING = 1\n")
    _write(proj / "main.py", "import localmod\nlocalmod.\n")
    args = ["complete", str(proj / "main.py"), "2", "9", "--project", str(proj)]
    names = [c["name"] for c in _completions(
        run_sith(args + ["--setting", "smart_sys_path=false"], tmp_path))]
    assert "LOCAL_THING" not in names


# ---------------------------------------------------------------------------
# context
# ---------------------------------------------------------------------------

CTX_SRC = (
    "import os\n"                       # 1
    "\n"                                # 2
    "class Outer:\n"                    # 3
    "    attr = 1\n"                    # 4
    "    def method(self):\n"           # 5
    "        def inner():\n"            # 6
    "            return 1\n"            # 7
    "        return inner\n"            # 8
    "\n"                                # 9
    "def top(a):\n"                     # 10
    "    return a\n"                    # 11
    "\n"                                # 12
    "async def coro():\n"               # 13
    "    pass\n"                        # 14
)


def _context(tmp_path, line, col, src=CTX_SRC):
    f = _write(tmp_path / "main.py", src)
    data = _ok(run_sith(["context", str(f), str(line), str(col)], tmp_path))
    assert list(data.keys()) == ["context"]
    for c in data["context"]:
        assert set(c.keys()) == {"name", "type", "line", "column"}, c
    return data["context"]


def test_context_module_level_is_empty(tmp_path):
    assert _context(tmp_path, 1, 3) == []
    assert _context(tmp_path, 12, 0) == []


def test_context_class_body(tmp_path):
    assert _context(tmp_path, 4, 6) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0}]


def test_context_method(tmp_path):
    assert _context(tmp_path, 8, 10) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 5, "column": 4},
    ]


def test_context_nested_function(tmp_path):
    assert _context(tmp_path, 7, 15) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 5, "column": 4},
        {"name": "inner", "type": "function", "line": 6, "column": 8},
    ]


def test_context_top_level_function(tmp_path):
    assert _context(tmp_path, 11, 10) == [
        {"name": "top", "type": "function", "line": 10, "column": 0}]


def test_context_async_function(tmp_path):
    ctx = _context(tmp_path, 14, 6)
    assert [(c["name"], c["type"], c["line"]) for c in ctx] == \
        [("coro", "function", 13)]


def test_context_with_project_flag(tmp_path):
    proj = tmp_path / "proj"
    f = _write(proj / "main.py", CTX_SRC)
    data = _ok(run_sith(["context", str(f), "11", "6", "--project", str(proj)],
                        tmp_path))
    assert data == {"context": [
        {"name": "top", "type": "function", "line": 10, "column": 0}]}


def test_context_missing_file_exits_1(tmp_path):
    res = run_sith(["context", str(tmp_path / "nope.py"), "1", "0"], tmp_path)
    assert res.returncode == 1


# ---------------------------------------------------------------------------
# --setting
# ---------------------------------------------------------------------------

def _complete_names(tmp_path, src, *extra):
    f = _write(tmp_path / "main.py", src)
    line, col = _end(src)
    return _completions(run_sith(
        ["complete", str(f), str(line), str(col), *extra], tmp_path))


CASE_SRC = "Alphacap = 1\nalphalow = 2\nalpha"


def test_setting_case_insensitive_default(tmp_path):
    names = [c["name"] for c in _complete_names(tmp_path, CASE_SRC)]
    assert "Alphacap" in names and "alphalow" in names


def test_setting_case_insensitive_false(tmp_path):
    names = [c["name"] for c in _complete_names(
        tmp_path, CASE_SRC, "--setting", "case_insensitive=false")]
    assert "alphalow" in names
    assert "Alphacap" not in names


def test_setting_bool_value_is_case_insensitive(tmp_path):
    names = [c["name"] for c in _complete_names(
        tmp_path, CASE_SRC, "--setting", "case_insensitive=FALSE")]
    assert "Alphacap" not in names
    names = [c["name"] for c in _complete_names(
        tmp_path, CASE_SRC, "--setting", "case_insensitive=True")]
    assert "Alphacap" in names


def test_setting_add_bracket(tmp_path):
    src = ("def funcx():\n    pass\nclass Funcy:\n    pass\nfuncz = 1\nfunc")
    comps = _complete_names(tmp_path, src, "--setting", "add_bracket=true")
    assert _by_name(comps, "funcx")[0]["complete"] == "x("
    assert _by_name(comps, "Funcy")[0]["complete"] == "y("
    assert _by_name(comps, "funcz")[0]["complete"] == "z"
    assert _by_name(comps, "funcx")[0]["name"] == "funcx"


def test_setting_add_bracket_default_off(tmp_path):
    src = "def funcx():\n    pass\nfunc"
    comps = _complete_names(tmp_path, src)
    assert _by_name(comps, "funcx")[0]["complete"] == "x"


def test_multiple_settings(tmp_path):
    src = "def Funcx():\n    pass\ndef funcw():\n    pass\nfunc"
    comps = _complete_names(tmp_path, src, "--setting", "add_bracket=true",
                            "--setting", "case_insensitive=false")
    names = [c["name"] for c in comps]
    assert "Funcx" not in names
    assert _by_name(comps, "funcw")[0]["complete"] == "w("


DYN_SRC = "def f(x):\n    return x\n\nf(1)\n"


def test_setting_dynamic_params_default_on(tmp_path):
    f = _write(tmp_path / "main.py", DYN_SRC)
    defs = _definitions(run_sith(["infer", str(f), "2", "11"], tmp_path))
    assert any(d["full_name"] == "builtins.int" for d in defs)


def test_setting_dynamic_params_false(tmp_path):
    f = _write(tmp_path / "main.py", DYN_SRC)
    defs = _definitions(run_sith(["infer", str(f), "2", "11", "--setting",
                                  "dynamic_params=false"], tmp_path))
    assert not any(d["full_name"] == "builtins.int" for d in defs)


@pytest.mark.parametrize("bad", ["no_such_setting=true", "add_bracket=maybe",
                                 "case_insensitive=1", "add_bracket"])
def test_setting_invalid_exits_1(tmp_path, bad):
    f = _write(tmp_path / "main.py", "x = 1\nx")
    res = run_sith(["complete", str(f), "2", "1", "--setting", bad], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


@pytest.mark.parametrize("cmd", ["infer", "goto", "signatures", "context"])
def test_setting_accepted_by_other_commands(tmp_path, cmd):
    f = _write(tmp_path / "main.py", "x = 1\nx\n")
    res = run_sith([cmd, str(f), "2", "0", "--setting", "add_bracket=true"],
                   tmp_path)
    assert res.returncode == 0, res.stderr
    json.loads(res.stdout)


def test_setting_invalid_exits_1_for_infer(tmp_path):
    f = _write(tmp_path / "main.py", "x = 1\nx\n")
    res = run_sith(["infer", str(f), "2", "0", "--setting", "bogus=true"],
                   tmp_path)
    assert res.returncode == 1
