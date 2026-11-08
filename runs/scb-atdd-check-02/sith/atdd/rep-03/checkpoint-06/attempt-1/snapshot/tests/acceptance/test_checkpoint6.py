"""Acceptance tests for checkpoint 6: interpreter mode, env commands,
project configuration, context subcommand and global settings."""
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import SITH, run_sith, Result


def write_tree(root, files):
    for rel, content in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def run_env(*args, cwd, home):
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["HOME"] = str(home)
    env.pop("VIRTUAL_ENV", None)
    proc = subprocess.run(
        [sys.executable, str(SITH), *[str(a) for a in args]],
        capture_output=True, text=True, cwd=cwd, env=env, timeout=120,
    )
    return Result(proc)


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


def failed(r):
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)


def env_items(data):
    """Environment lists may be a bare list or wrapped in a single-key object."""
    if isinstance(data, list):
        return data
    assert isinstance(data, dict)
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def info_obj(data):
    assert isinstance(data, dict)
    if "executable" in data:
        return data
    dicts = [v for v in data.values() if isinstance(v, dict)]
    assert len(dicts) == 1, data
    return dicts[0]


@pytest.fixture
def root(tmp_path):
    r = (tmp_path / "proj").resolve()
    r.mkdir()
    return r


def ns_file(root, namespaces):
    p = root.parent / "ns.json"
    p.write_text(json.dumps(namespaces), encoding="utf-8")
    return p


def query(root, cmd, src, line, col, *extra, filename="main.py"):
    path = root / filename
    path.write_text(src, encoding="utf-8")
    if col is None:
        col = len(src.split("\n")[line - 1])
    return run_sith(cmd, path, line, col, *extra, cwd=root.parent)


def names(r):
    return [c["name"] for c in r.data["completions"]]


def get(r, name):
    for c in r.data["completions"]:
        if c["name"] == name:
            return c
    raise AssertionError(f"{name} not in {names(r)}")


# ============================================================ interpreter mode

def test_interpreter_complete_merges_namespace_names(root):
    ns = ns_file(root, [{"foobar_rt": {"type": "int", "value": "3"}}])
    src = "foobar_static = 'x'\nfoobar\n"
    r = ok(query(root, "complete", src, 2, None, "--interpreter", "--namespaces", ns))
    n = names(r)
    assert "foobar_static" in n
    assert "foobar_rt" in n
    c = get(r, "foobar_rt")
    assert c["type"] == "int"
    assert c["description"] == "int (runtime)"
    assert c["complete"] == "_rt"


def test_interpreter_complete_static_wins_over_namespace(root):
    ns = ns_file(root, [{"foobar": {"type": "int", "value": "3"}}])
    src = "foobar = 'x'\nfooba\n"
    r = ok(query(root, "complete", src, 2, None, "--interpreter", "--namespaces", ns))
    assert names(r).count("foobar") == 1
    c = get(r, "foobar")
    assert c["description"] != "int (runtime)"


def test_interpreter_complete_first_namespace_wins(root):
    ns = ns_file(root, [{"zzval": {"type": "int"}}, {"zzval": {"type": "str"}}])
    r = ok(query(root, "complete", "zzv\n", 1, None, "--interpreter", "--namespaces", ns))
    assert names(r).count("zzval") == 1
    c = get(r, "zzval")
    assert c["type"] == "int"
    assert c["description"] == "int (runtime)"


def test_interpreter_complete_module_attributes(root):
    ns = ns_file(root, [{"rtmod": {"type": "module", "attributes": ["alpha", "beta"]}}])
    r = ok(query(root, "complete", "rtmod.\n", 1, None, "--interpreter", "--namespaces", ns))
    n = names(r)
    assert "alpha" in n and "beta" in n


def test_interpreter_infer_runtime_only_symbol(root):
    ns = ns_file(root, [{"rtvar": {"type": "int", "value": "42"}}])
    r = ok(query(root, "infer", "rtvar\n", 1, 0, "--interpreter", "--namespaces", ns))
    defs = r.data["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "rtvar"
    assert defs[0]["type"] == "int"
    assert defs[0]["description"] == "int (runtime)"


def test_interpreter_infer_first_namespace_wins(root):
    ns = ns_file(root, [{"rtvar": {"type": "list"}}, {"rtvar": {"type": "dict"}}])
    r = ok(query(root, "infer", "rtvar\n", 1, 0, "--interpreter", "--namespaces", ns))
    defs = r.data["definitions"]
    assert len(defs) == 1
    assert defs[0]["type"] == "list"
    assert defs[0]["description"] == "list (runtime)"


def test_interpreter_infer_static_has_priority(root):
    ns = ns_file(root, [{"foo": {"type": "int", "value": "3"}}])
    src = "foo = 'x'\nfoo\n"
    normal = ok(query(root, "infer", src, 2, 0))
    r = ok(query(root, "infer", src, 2, 0, "--interpreter", "--namespaces", ns))
    assert r.data == normal.data
    assert r.data["definitions"][0]["full_name"] == "builtins.str"


def test_interpreter_goto_runtime_only_symbol(root):
    ns = ns_file(root, [{"rtfunc": {"type": "function", "module": "x"}},
                        {"rtfunc": {"type": "class"}}])
    r = ok(query(root, "goto", "rtfunc\n", 1, 0, "--interpreter", "--namespaces", ns))
    defs = r.data["definitions"]
    assert len(defs) == 1
    assert defs[0]["name"] == "rtfunc"
    assert defs[0]["type"] == "function"
    assert defs[0]["description"] == "function (runtime)"


def test_interpreter_goto_static_has_priority(root):
    ns = ns_file(root, [{"foo": {"type": "int"}}])
    src = "foo = 1\nfoo\n"
    normal = ok(query(root, "goto", src, 2, 0))
    r = ok(query(root, "goto", src, 2, 0, "--interpreter", "--namespaces", ns))
    assert r.data == normal.data
    assert r.data["definitions"][0]["line"] == 1


def test_interpreter_signatures_accepts_namespaces(root):
    ns = ns_file(root, [{"rtvar": {"type": "int"}}])
    src = "def f(a, b):\n    pass\nf(\n"
    normal = ok(query(root, "signatures", src, 3, 2))
    r = ok(query(root, "signatures", src, 3, 2, "--interpreter", "--namespaces", ns))
    assert r.data == normal.data


@pytest.mark.parametrize("cmd,line,col", [
    ("complete", 3, 2), ("infer", 3, 0), ("goto", 3, 0), ("signatures", 4, 2),
])
def test_interpreter_without_namespaces_is_normal_mode(root, cmd, line, col):
    src = "foo = 1\ndef fun(a):\n    pass\nfun(\n"
    if cmd == "complete":
        src = "foo = 1\nfor_x = 2\nfo\n"
    elif cmd in ("infer", "goto"):
        src = "foo = 1\nx = 2\nfoo\n"
    normal = ok(query(root, cmd, src, line, col))
    interp = ok(query(root, cmd, src, line, col, "--interpreter"))
    assert interp.stdout == normal.stdout


@pytest.mark.parametrize("cmd", ["complete", "infer", "goto", "signatures"])
def test_namespaces_without_interpreter_is_error(root, cmd):
    ns = ns_file(root, [{"rtvar": {"type": "int"}}])
    failed(query(root, cmd, "rtvar\n", 1, 0, "--namespaces", ns))


# ============================================================ context

CTX = (
    "import os\n"                         # 1
    "\n"                                  # 2
    "class Outer:\n"                      # 3
    "    attr = 1\n"                      # 4
    "\n"                                  # 5
    "    def method(self):\n"             # 6
    "        def inner():\n"              # 7
    "            return 1\n"              # 8
    "        return inner\n"              # 9
    "\n"                                  # 10
    "def top(x):\n"                       # 11
    "    return x\n"                      # 12
    "\n"                                  # 13
    "y = 2\n"                             # 14
)


def ctx(root, line, col):
    write_tree(root, {"m.py": CTX})
    r = ok(run_sith("context", root / "m.py", line, col, "--project", root,
                    cwd=root.parent))
    return r.data["context"]


def test_context_module_level_is_empty(root):
    assert ctx(root, 14, 0) == []
    assert ctx(root, 1, 3) == []


def test_context_in_class_body(root):
    c = ctx(root, 4, 4)
    assert [(e["name"], e["type"], e["line"]) for e in c] == [("Outer", "class", 3)]
    assert c[0]["column"] in (0, 6)


def test_context_nested_function_outermost_first(root):
    c = ctx(root, 8, 12)
    assert [(e["name"], e["type"], e["line"]) for e in c] == [
        ("Outer", "class", 3), ("method", "function", 6), ("inner", "function", 7)]
    assert c[1]["column"] in (4, 8)
    assert c[2]["column"] in (8, 12)
    for e in c:
        assert set(e) == {"name", "type", "line", "column"}


def test_context_in_method_body(root):
    c = ctx(root, 9, 8)
    assert [(e["name"], e["type"]) for e in c] == [("Outer", "class"), ("method", "function")]


def test_context_in_top_level_function(root):
    c = ctx(root, 12, 4)
    assert [(e["name"], e["type"], e["line"]) for e in c] == [("top", "function", 11)]


# ============================================================ settings

def test_setting_add_bracket(root):
    src = "def my_function():\n    pass\nmy_fu\n"
    plain = ok(query(root, "complete", src, 3, None))
    assert get(plain, "my_function")["complete"] == "nction"
    r = ok(query(root, "complete", src, 3, None, "--setting", "add_bracket=true"))
    assert get(r, "my_function")["complete"] == "nction("


def test_setting_add_bracket_class_and_not_variable(root):
    src = "class MyKlass:\n    pass\nmy_value = 1\nMy\n"
    r = ok(query(root, "complete", src, 4, None, "--setting", "add_bracket=TRUE"))
    assert get(r, "MyKlass")["complete"] == "Klass("
    if "my_value" in names(r):
        assert get(r, "my_value")["complete"] == "_value"


def test_setting_case_insensitive_default_and_disabled(root):
    src = "MyValue = 1\nmyv\n"
    r = ok(query(root, "complete", src, 2, None))
    assert "MyValue" in names(r)
    r = ok(query(root, "complete", src, 2, None, "--setting", "case_insensitive=false"))
    assert "MyValue" not in names(r)


def test_setting_case_insensitive_explicit_true(root):
    src = "MyValue = 1\nmyv\n"
    r = ok(query(root, "complete", src, 2, None, "--setting", "case_insensitive=True"))
    assert "MyValue" in names(r)


def test_setting_dynamic_params(root):
    src = "def f(a):\n    return a\nf(1)\n"
    r = ok(query(root, "infer", src, 2, 11))
    assert [d["full_name"] for d in r.data["definitions"]] == ["builtins.int"]
    r = ok(query(root, "infer", src, 2, 11, "--setting", "dynamic_params=false"))
    assert "builtins.int" not in [d["full_name"] for d in r.data["definitions"]]


def test_multiple_settings(root):
    src = "def MyFunc():\n    pass\nmyf\n"
    r = ok(query(root, "complete", src, 3, None, "--setting", "add_bracket=true",
                 "--setting", "case_insensitive=true"))
    assert get(r, "MyFunc")["complete"] == "unc("


@pytest.mark.parametrize("setting", [
    "no_such_setting=true", "add_bracket=maybe", "case_insensitive=1x", "add_bracket",
])
def test_invalid_setting_is_error(root, setting):
    failed(query(root, "complete", "x = 1\nx\n", 2, 1, "--setting", setting))


def test_setting_accepted_by_other_commands(root):
    src = "foo = 1\nfoo\n"
    ok(query(root, "infer", src, 2, 0, "--setting", "add_bracket=false"))
    ok(query(root, "goto", src, 2, 0, "--setting", "smart_sys_path=true"))


# ============================================================ project init

def read_cfg(d):
    return json.loads((d / ".sith" / "project.json").read_text(encoding="utf-8"))


def test_project_init_defaults(root):
    ok(run_sith("project", "init", root, cwd=root.parent))
    cfg = read_cfg(root)
    assert cfg["environment_path"] == ""
    assert cfg["sys_path"] == []
    assert cfg["added_sys_path"] == []
    assert cfg["smart_sys_path"] is True


def test_project_init_current_directory(root):
    ok(run_sith("project", "init", cwd=root))
    cfg = read_cfg(root)
    assert cfg["environment_path"] == ""
    assert cfg["smart_sys_path"] is True


def test_project_init_with_flags(root):
    a, b, c = str(root / "a"), str(root / "b"), str(root / "c")
    ok(run_sith("project", "init", root, "--environment", sys.executable,
                "--sys-path", f"{a},{b}", "--added-sys-path", c, cwd=root.parent))
    cfg = read_cfg(root)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a, b]
    assert cfg["added_sys_path"] == [c]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(root):
    a, c = str(root / "a"), str(root / "c")
    ok(run_sith("project", "init", root, "--sys-path", a, cwd=root.parent))
    ok(run_sith("project", "init", root, "--added-sys-path", c, cwd=root.parent))
    cfg = read_cfg(root)
    assert cfg["sys_path"] == [a]
    assert cfg["added_sys_path"] == [c]
    assert cfg["environment_path"] == ""


def test_project_init_preserves_manual_fields(root):
    (root / ".sith").mkdir()
    (root / ".sith" / "project.json").write_text(json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [],
        "smart_sys_path": False}), encoding="utf-8")
    ok(run_sith("project", "init", root, "--environment", sys.executable,
                cwd=root.parent))
    cfg = read_cfg(root)
    assert cfg["smart_sys_path"] is False
    assert cfg["environment_path"] == sys.executable


# ============================================================ project config loading

LIB = {"lib/extra.py": "def helper_fn():\n    return 1\n",
       "main.py": "from extra import helper_fn\nhelper_fn()\n"}


def goto_follow(root):
    return ok(run_sith("goto", root / "main.py", 2, 0, "--follow-imports",
                       "--project", root, cwd=root.parent)).data["definitions"]


def write_cfg(root, **cfg):
    full = {"environment_path": "", "sys_path": [], "added_sys_path": [],
            "smart_sys_path": True}
    full.update(cfg)
    (root / ".sith").mkdir(exist_ok=True)
    (root / ".sith" / "project.json").write_text(json.dumps(full), encoding="utf-8")


def _in_extra(defs):
    return any(d["module_path"].replace("\\", "/").endswith("extra.py") for d in defs)


def test_added_sys_path_makes_module_resolvable(root):
    write_tree(root, LIB)
    assert not _in_extra(goto_follow(root))
    write_cfg(root, added_sys_path=[str(root / "lib")])
    defs = goto_follow(root)
    assert _in_extra(defs)
    assert defs[0]["name"] == "helper_fn" and defs[0]["line"] == 1


def test_added_sys_path_via_project_init(root):
    write_tree(root, LIB)
    ok(run_sith("project", "init", root, "--added-sys-path", str(root / "lib"),
                cwd=root.parent))
    assert _in_extra(goto_follow(root))


def test_explicit_sys_path_makes_module_resolvable(root):
    write_tree(root, LIB)
    write_cfg(root, sys_path=[str(root), str(root / "lib")])
    assert _in_extra(goto_follow(root))


SIB = {"helper.py": "def helper_fn():\n    return 1\n",
       "main.py": "from helper import helper_fn\nhelper_fn()\n"}


def _in_helper(defs):
    return any(d["module_path"].replace("\\", "/").endswith("helper.py") for d in defs)


def test_smart_sys_path_false_disables_project_root(root):
    write_tree(root, SIB)
    assert _in_helper(goto_follow(root))
    write_cfg(root, smart_sys_path=False)
    assert not _in_helper(goto_follow(root))


def test_smart_sys_path_false_with_explicit_added_path(root):
    write_tree(root, SIB)
    write_cfg(root, smart_sys_path=False, added_sys_path=[str(root)])
    assert _in_helper(goto_follow(root))


def test_cli_setting_overrides_project_config(root):
    write_tree(root, SIB)
    write_cfg(root, smart_sys_path=False)
    defs = ok(run_sith("goto", root / "main.py", 2, 0, "--follow-imports",
                       "--project", root, "--setting", "smart_sys_path=true",
                       cwd=root.parent)).data["definitions"]
    assert _in_helper(defs)


def test_cli_setting_smart_sys_path_false(root):
    write_tree(root, SIB)
    defs = ok(run_sith("goto", root / "main.py", 2, 0, "--follow-imports",
                       "--project", root, "--setting", "smart_sys_path=false",
                       cwd=root.parent)).data["definitions"]
    assert not _in_helper(defs)


def test_project_config_found_from_file_directory(root):
    write_tree(root, LIB)
    write_cfg(root, added_sys_path=[str(root / "lib")])
    defs = ok(run_sith("goto", root / "main.py", 2, 0, "--follow-imports",
                       cwd=root.parent)).data["definitions"]
    assert _in_extra(defs)


# ============================================================ env commands

ENV_FIELDS = {"executable", "version", "is_virtualenv"}


def _check_env_list(items, dedup_real=True):
    # Deduplication by resolved (symlink-followed) path is specified for
    # `env list` only.  Distinct venvs created from the same base interpreter
    # symlink to the same binary, so for `env find-virtualenvs` we check that
    # the reported executable paths themselves are unique.
    for e in items:
        assert ENV_FIELDS <= set(e)
        assert os.path.isabs(e["executable"])
        assert isinstance(e["is_virtualenv"], bool)
        assert isinstance(e["version"], str)

    def key(e):
        return tuple(int(p) for p in e["version"].split(".")[:3] if p.isdigit())

    for a, b in zip(items, items[1:]):
        assert key(a) >= key(b)
        if key(a) == key(b):
            assert a["executable"] <= b["executable"]
    if dedup_real:
        real = [os.path.realpath(e["executable"]) for e in items]
    else:
        real = [e["executable"] for e in items]
    assert len(real) == len(set(real))


def test_env_list(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    r = ok(run_env("env", "list", cwd=tmp_path, home=home))
    _check_env_list(env_items(r.data))


@pytest.fixture(scope="module")
def venvs(tmp_path_factory):
    base = tmp_path_factory.mktemp("venvs").resolve()
    for name in ("envb", "enva"):
        subprocess.run([sys.executable, "-m", "venv", "--without-pip",
                        str(base / name)], check=True, timeout=120)
    (base / "notanenv").mkdir()
    return base


def _bin(venv):
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def test_env_find_virtualenvs_path(venvs, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    r = ok(run_env("env", "find-virtualenvs", "--path", venvs, cwd=work, home=home))
    items = env_items(r.data)
    _check_env_list(items, dedup_real=False)
    found = {os.path.realpath(e["executable"]) for e in items}
    assert os.path.realpath(_bin(venvs / "enva")) in found or \
        any(e["executable"].startswith(str(venvs / "enva")) for e in items)
    assert any(e["executable"].startswith(str(venvs / "envb")) for e in items) or \
        os.path.realpath(_bin(venvs / "envb")) in found
    assert not any("notanenv" in e["executable"] for e in items)
    for e in items:
        assert e["is_virtualenv"] is True
    mine = [e for e in items if e["executable"].startswith(str(venvs))]
    assert len(mine) == 2
    assert all(e["version"] == platform.python_version() for e in mine)
    assert [e["executable"] for e in mine] == sorted(e["executable"] for e in mine)


def test_env_find_virtualenvs_home_and_cwd(venvs, tmp_path):
    home = tmp_path / "home"
    (home / ".virtualenvs").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip",
                    str(home / ".virtualenvs" / "wrapped")], check=True, timeout=120)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip",
                    str(work / ".venv")], check=True, timeout=120)
    r = ok(run_env("env", "find-virtualenvs", cwd=work, home=home))
    items = env_items(r.data)
    _check_env_list(items, dedup_real=False)
    exes = [e["executable"] for e in items]
    assert any("wrapped" in x for x in exes), exes
    assert any(".venv" in x for x in exes), exes
    assert all(e["is_virtualenv"] is True for e in items)


def test_env_find_virtualenvs_empty(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    r = ok(run_env("env", "find-virtualenvs", "--path", empty, cwd=empty, home=home))
    assert env_items(r.data) == []


def test_env_info_current_python(tmp_path):
    r = ok(run_env("env", "info", sys.executable, cwd=tmp_path, home=tmp_path))
    info = info_obj(r.data)
    assert ENV_FIELDS | {"prefix", "sys_path"} <= set(info)
    assert info["version"] == platform.python_version()
    assert os.path.isabs(info["executable"])
    assert os.path.realpath(info["executable"]) == os.path.realpath(sys.executable)
    assert os.path.realpath(info["prefix"]) == os.path.realpath(sys.prefix)
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert info["is_virtualenv"] is (sys.prefix != sys.base_prefix)


def test_env_info_venv(venvs, tmp_path):
    exe = _bin(venvs / "enva")
    r = ok(run_env("env", "info", exe, cwd=tmp_path, home=tmp_path))
    info = info_obj(r.data)
    assert info["is_virtualenv"] is True
    assert os.path.realpath(info["prefix"]) == os.path.realpath(venvs / "enva")
    assert info["version"] == platform.python_version()


def test_env_info_default(tmp_path):
    r = run_env("env", "info", cwd=tmp_path, home=tmp_path)
    if r.returncode == 0:
        info = info_obj(r.data)
        assert ENV_FIELDS | {"prefix", "sys_path"} <= set(info)
    else:
        failed(r)


def test_env_info_missing_executable(tmp_path):
    failed(run_env("env", "info", tmp_path / "no_such_python", cwd=tmp_path, home=tmp_path))


def test_env_info_not_python(tmp_path):
    f = tmp_path / "fake"
    f.write_text("not a python\n", encoding="utf-8")
    failed(run_env("env", "info", f, cwd=tmp_path, home=tmp_path))


def test_env_commands_do_not_write_project_config(tmp_path):
    ok(run_env("env", "list", cwd=tmp_path, home=tmp_path))
    ok(run_env("env", "find-virtualenvs", cwd=tmp_path, home=tmp_path))
    assert not (tmp_path / ".sith").exists()
