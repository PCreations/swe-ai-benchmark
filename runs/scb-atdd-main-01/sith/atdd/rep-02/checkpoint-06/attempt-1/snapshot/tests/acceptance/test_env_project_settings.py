"""Acceptance tests for checkpoint 6: env commands, project config, context, settings."""
import json
import os
import platform
import re
import subprocess
import sys

import pytest

from conftest import run_sith

ENV_KEYS = {"executable", "version", "is_virtualenv"}
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+")


def ok_json(res):
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def env_entries(res):
    data = ok_json(res)
    if isinstance(data, list):
        return data
    assert isinstance(data, dict)
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def env_object(res):
    data = ok_json(res)
    assert isinstance(data, dict)
    if "executable" in data:
        return data
    dicts = [v for v in data.values() if isinstance(v, dict)]
    assert len(dicts) == 1, data
    return dicts[0]


def real(p):
    return os.path.realpath(str(p))


def version_key(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def make_venv(path):
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", "--copies", str(path)],
        check=True, capture_output=True, timeout=50,
    )
    if os.name == "nt":
        return path / "Scripts" / "python.exe"
    return path / "bin" / "python"


def under(executable, directory):
    exe_variants = {os.path.abspath(executable), real(executable)}
    dir_variants = {os.path.abspath(str(directory)), real(directory)}
    return any(e.startswith(d + os.sep) for e in exe_variants for d in dir_variants)


# ====================================================================== env list


def test_env_list_structure_and_sorting(tmp_path):
    envs = env_entries(run_sith(["env", "list"], tmp_path))
    assert len(envs) >= 1
    for e in envs:
        assert ENV_KEYS <= set(e.keys()), e
        assert os.path.isabs(e["executable"])
        assert isinstance(e["is_virtualenv"], bool)
        assert VERSION_RE.match(e["version"]), e
    keys = [(tuple(-x for x in version_key(e["version"])), e["executable"]) for e in envs]
    assert keys == sorted(keys)
    resolved = [real(e["executable"]) for e in envs]
    assert len(resolved) == len(set(resolved))


def test_env_list_is_deterministic(tmp_path):
    a = run_sith(["env", "list"], tmp_path)
    b = run_sith(["env", "list"], tmp_path)
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout


# ====================================================================== find-virtualenvs


@pytest.fixture(scope="module")
def venv_dir(tmp_path_factory):
    base = tmp_path_factory.mktemp("venvs")
    exe = make_venv(base / "myenv")
    (base / "notanenv").mkdir()
    (base / "notanenv" / "readme.txt").write_text("hi", encoding="utf-8")
    return base, exe


def test_find_virtualenvs_with_path(tmp_path, venv_dir):
    base, exe = venv_dir
    envs = env_entries(run_sith(["env", "find-virtualenvs", "--path", base], tmp_path))
    for e in envs:
        assert ENV_KEYS <= set(e.keys()), e
        assert e["is_virtualenv"] is True
    mine = [e for e in envs if under(e["executable"], base / "myenv")]
    assert len(mine) == 1, envs
    assert mine[0]["version"] == platform.python_version()
    assert not any(under(e["executable"], base / "notanenv") for e in envs)


def test_find_virtualenvs_dot_venv_in_cwd(tmp_path):
    make_venv(tmp_path / ".venv")
    envs = env_entries(run_sith(["env", "find-virtualenvs"], tmp_path))
    mine = [e for e in envs if under(e["executable"], tmp_path / ".venv")]
    assert len(mine) == 1, envs
    assert mine[0]["is_virtualenv"] is True


# ====================================================================== env info


def test_env_info_current_interpreter(tmp_path):
    info = env_object(run_sith(["env", "info", sys.executable], tmp_path))
    assert ENV_KEYS | {"prefix", "sys_path"} <= set(info.keys())
    assert real(info["executable"]) == real(sys.executable)
    assert info["version"] == platform.python_version()
    assert info["is_virtualenv"] is (sys.prefix != sys.base_prefix)
    assert real(info["prefix"]) == real(sys.prefix)
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert len(info["sys_path"]) >= 1


def test_env_info_virtualenv(tmp_path, venv_dir):
    base, exe = venv_dir
    info = env_object(run_sith(["env", "info", exe], tmp_path))
    assert info["is_virtualenv"] is True
    assert real(info["prefix"]) == real(base / "myenv")
    assert info["version"] == platform.python_version()


def test_env_info_default(tmp_path):
    info = env_object(run_sith(["env", "info"], tmp_path))
    assert ENV_KEYS | {"prefix", "sys_path"} <= set(info.keys())
    assert VERSION_RE.match(info["version"])


def test_env_info_missing_executable(tmp_path):
    res = run_sith(["env", "info", tmp_path / "no" / "such" / "python"], tmp_path)
    assert res.returncode == 1


def test_env_info_not_python(tmp_path):
    bogus = tmp_path / "notpython.txt"
    bogus.write_text("just text\n", encoding="utf-8")
    res = run_sith(["env", "info", bogus], tmp_path)
    assert res.returncode == 1


# ====================================================================== project init


def load_cfg(d):
    return json.loads((d / ".sith" / "project.json").read_text(encoding="utf-8"))


def test_project_init_defaults(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    res = run_sith(["project", "init", proj], tmp_path)
    assert res.returncode == 0, res.stderr
    cfg = load_cfg(proj)
    assert cfg["environment_path"] == ""
    assert cfg["sys_path"] == []
    assert cfg["added_sys_path"] == []
    assert cfg["smart_sys_path"] is True


def test_project_init_default_dir_is_cwd(tmp_path):
    res = run_sith(["project", "init"], tmp_path)
    assert res.returncode == 0, res.stderr
    cfg = load_cfg(tmp_path)
    assert cfg["smart_sys_path"] is True


def test_project_init_with_flags(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    res = run_sith(["project", "init", proj, "--environment", sys.executable,
                    "--sys-path", "/a,/b", "--added-sys-path", "/c"], tmp_path)
    assert res.returncode == 0, res.stderr
    cfg = load_cfg(proj)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == ["/a", "/b"]
    assert cfg["added_sys_path"] == ["/c"]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    r1 = run_sith(["project", "init", proj, "--environment", sys.executable,
                   "--sys-path", "/a"], tmp_path)
    assert r1.returncode == 0, r1.stderr
    r2 = run_sith(["project", "init", proj, "--added-sys-path", "/x,/y"], tmp_path)
    assert r2.returncode == 0, r2.stderr
    cfg = load_cfg(proj)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == ["/a"]
    assert cfg["added_sys_path"] == ["/x", "/y"]


def test_project_init_preserves_manual_fields(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".sith").mkdir(parents=True)
    (proj / ".sith" / "project.json").write_text(json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": ["/keep"],
        "smart_sys_path": False,
    }), encoding="utf-8")
    res = run_sith(["project", "init", proj, "--sys-path", "/new"], tmp_path)
    assert res.returncode == 0, res.stderr
    cfg = load_cfg(proj)
    assert cfg["smart_sys_path"] is False
    assert cfg["added_sys_path"] == ["/keep"]
    assert cfg["sys_path"] == ["/new"]


# ====================================================================== config loading


MAIN_SRC = "import helper\nimport alpha\nhelper.helper_fn\nalpha.X\n"


def make_import_project(tmp_path, cfg=None):
    proj = tmp_path / "proj"
    (proj / "libs").mkdir(parents=True)
    (proj / "libs" / "helper.py").write_text("def helper_fn():\n    pass\n", encoding="utf-8")
    (proj / "alpha.py").write_text("X = 1\n", encoding="utf-8")
    (proj / "main.py").write_text(MAIN_SRC, encoding="utf-8")
    if cfg is not None:
        (proj / ".sith").mkdir()
        (proj / ".sith" / "project.json").write_text(json.dumps(cfg), encoding="utf-8")
    return proj


def goto_helper(tmp_path, proj, extra=()):
    res = run_sith(["goto", proj / "main.py", 3, 10, "--follow-imports", "--project", proj,
                    *extra], tmp_path)
    return ok_json(res)["definitions"]


def goto_alpha(tmp_path, proj, extra=()):
    res = run_sith(["goto", proj / "main.py", 4, 7, "--follow-imports", "--project", proj,
                    *extra], tmp_path)
    return ok_json(res)["definitions"]


def test_without_config_subdir_module_unresolved(tmp_path):
    proj = make_import_project(tmp_path)
    assert goto_helper(tmp_path, proj) == []
    assert len(goto_alpha(tmp_path, proj)) == 1


def test_added_sys_path_via_project_init(tmp_path):
    proj = make_import_project(tmp_path)
    res = run_sith(["project", "init", proj, "--added-sys-path", str(proj / "libs")], tmp_path)
    assert res.returncode == 0, res.stderr
    defs = goto_helper(tmp_path, proj)
    assert len(defs) == 1, defs
    assert defs[0]["name"] == "helper_fn"
    assert defs[0]["module_path"].replace("\\", "/").endswith("helper.py")
    assert defs[0]["line"] == 1
    # auto-detected root is still on the path
    assert len(goto_alpha(tmp_path, proj)) == 1


def test_added_sys_path_infer(tmp_path):
    proj = make_import_project(tmp_path, {"added_sys_path": [str(proj_libs(tmp_path))]})
    res = run_sith(["infer", proj / "main.py", 3, 10, "--project", proj], tmp_path)
    defs = ok_json(res)["definitions"]
    assert len(defs) == 1, defs
    assert defs[0]["name"] == "helper_fn"


def proj_libs(tmp_path):
    return tmp_path / "proj" / "libs"


def test_sys_path_replaces_auto_detected(tmp_path):
    proj = make_import_project(tmp_path, {
        "environment_path": "", "sys_path": [str(proj_libs(tmp_path))],
        "added_sys_path": [], "smart_sys_path": True,
    })
    assert len(goto_helper(tmp_path, proj)) == 1
    assert goto_alpha(tmp_path, proj) == []


def test_smart_sys_path_false_in_config(tmp_path):
    proj = make_import_project(tmp_path, {
        "environment_path": "", "sys_path": [],
        "added_sys_path": [str(proj_libs(tmp_path))], "smart_sys_path": False,
    })
    assert len(goto_helper(tmp_path, proj)) == 1
    assert goto_alpha(tmp_path, proj) == []


def test_setting_overrides_project_config(tmp_path):
    proj = make_import_project(tmp_path, {
        "environment_path": "", "sys_path": [],
        "added_sys_path": [str(proj_libs(tmp_path))], "smart_sys_path": False,
    })
    defs = goto_alpha(tmp_path, proj, ["--setting", "smart_sys_path=true"])
    assert len(defs) == 1, defs
    assert defs[0]["full_name"] == "alpha.X"


def test_setting_smart_sys_path_false_cli(tmp_path):
    proj = make_import_project(tmp_path)
    assert goto_alpha(tmp_path, proj, ["--setting", "smart_sys_path=false"]) == []


# ====================================================================== context


def context_at(tmp_path, source, line, col):
    path = tmp_path / "ctx.py"
    path.write_text(source, encoding="utf-8")
    data = ok_json(run_sith(["context", path, line, col], tmp_path))
    assert list(data.keys()) == ["context"]
    for c in data["context"]:
        assert set(c.keys()) == {"name", "type", "line", "column"}, c
    return data["context"]


CTX_SRC = (
    "import os\n"                    # 1
    "\n"                             # 2
    "class Outer:\n"                 # 3
    "    attr = 1\n"                 # 4
    "    def method(self):\n"        # 5
    "        x = 1\n"                # 6
    "        def inner():\n"         # 7
    "            y = 2\n"            # 8
    "        return x\n"             # 9
    "\n"                             # 10
    "async def coro():\n"            # 11
    "    await something()\n"        # 12
    "\n"                             # 13
    "z = 3\n"                        # 14
)


def test_context_module_level(tmp_path):
    assert context_at(tmp_path, CTX_SRC, 14, 2) == []
    assert context_at(tmp_path, CTX_SRC, 1, 3) == []


def test_context_class_body(tmp_path):
    assert context_at(tmp_path, CTX_SRC, 4, 6) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
    ]


def test_context_method(tmp_path):
    assert context_at(tmp_path, CTX_SRC, 6, 10) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 5, "column": 4},
    ]


def test_context_nested_function(tmp_path):
    assert context_at(tmp_path, CTX_SRC, 8, 14) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 5, "column": 4},
        {"name": "inner", "type": "function", "line": 7, "column": 8},
    ]


def test_context_after_nested_function_returns_to_method(tmp_path):
    assert context_at(tmp_path, CTX_SRC, 9, 12) == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "method", "type": "function", "line": 5, "column": 4},
    ]


def test_context_async_function(tmp_path):
    assert context_at(tmp_path, CTX_SRC, 12, 8) == [
        {"name": "coro", "type": "function", "line": 11, "column": 0},
    ]


# ====================================================================== settings


SET_SRC = "xylophone = 1\ndef xyfunc(): pass\nclass XyClass: pass\n"


def complete_with(tmp_path, prefix, settings=()):
    src = SET_SRC + prefix
    path = tmp_path / "s.py"
    path.write_text(src, encoding="utf-8")
    args = ["complete", path, 4, len(prefix)]
    for s in settings:
        args += ["--setting", s]
    data = ok_json(run_sith(args, tmp_path))
    return {c["name"]: c for c in data["completions"]}


def test_case_insensitive_default(tmp_path):
    names = complete_with(tmp_path, "Xy")
    assert {"XyClass", "xyfunc", "xylophone"} <= set(names)


def test_case_insensitive_false(tmp_path):
    names = complete_with(tmp_path, "Xy", ["case_insensitive=false"])
    assert "XyClass" in names
    assert "xyfunc" not in names
    assert "xylophone" not in names


def test_case_insensitive_value_is_case_insensitive(tmp_path):
    names = complete_with(tmp_path, "Xy", ["case_insensitive=FALSE"])
    assert "xyfunc" not in names
    names = complete_with(tmp_path, "Xy", ["case_insensitive=True"])
    assert "xyfunc" in names


def test_add_bracket_default_off(tmp_path):
    names = complete_with(tmp_path, "xy")
    assert names["xyfunc"]["complete"] == "func"
    assert names["XyClass"]["complete"] == "Class"


def test_add_bracket_true(tmp_path):
    names = complete_with(tmp_path, "xy", ["add_bracket=true"])
    assert names["xyfunc"]["complete"] == "func("
    assert names["XyClass"]["complete"] == "Class("
    assert names["xylophone"]["complete"] == "lophone"
    assert names["xyfunc"]["name"] == "xyfunc"


def test_multiple_settings(tmp_path):
    names = complete_with(tmp_path, "Xy", ["add_bracket=true", "case_insensitive=false"])
    assert set(names) == {"XyClass"}
    assert names["XyClass"]["complete"] == "Class("


DYN_SRC = "def f(a):\n    return a\nf(1)\n"


def test_dynamic_params_default(tmp_path):
    path = tmp_path / "d.py"
    path.write_text(DYN_SRC, encoding="utf-8")
    defs = ok_json(run_sith(["infer", path, 2, 12], tmp_path))["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_dynamic_params_false(tmp_path):
    path = tmp_path / "d.py"
    path.write_text(DYN_SRC, encoding="utf-8")
    res = run_sith(["infer", path, 2, 12, "--setting", "dynamic_params=false"], tmp_path)
    defs = ok_json(res)["definitions"]
    assert "builtins.int" not in [d["full_name"] for d in defs]


@pytest.mark.parametrize("setting", [
    "no_such_setting=true",
    "case_insensitive=maybe",
    "add_bracket=1x",
    "case_insensitive",
])
def test_invalid_setting_exits_1(tmp_path, setting):
    path = tmp_path / "s.py"
    path.write_text(SET_SRC + "xy", encoding="utf-8")
    res = run_sith(["complete", path, 4, 2, "--setting", setting], tmp_path)
    assert res.returncode == 1


def test_settings_accepted_by_other_commands(tmp_path):
    path = tmp_path / "s.py"
    path.write_text(SET_SRC + "xyfunc()\n", encoding="utf-8")
    for args in (["infer", path, 4, 2], ["goto", path, 4, 2], ["signatures", path, 4, 7],
                 ["context", path, 4, 2]):
        res = run_sith([*args, "--setting", "add_bracket=true"], tmp_path)
        assert res.returncode == 0, (args, res.stderr)
