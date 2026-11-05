"""Checkpoint 6: env commands, project config, context, --setting."""
import json
import os
import platform
import subprocess
import sys

import pytest

from conftest import MARK, names, run_sith

ENV_FIELDS = {"executable", "version", "is_virtualenv"}
CTX_FIELDS = {"name", "type", "line", "column"}


def load(res):
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)


def env_entries(data):
    """env list / find-virtualenvs output: a list, possibly wrapped in a one-key object."""
    if isinstance(data, dict):
        assert len(data) == 1
        (data,) = data.values()
    assert isinstance(data, list)
    for e in data:
        assert ENV_FIELDS <= set(e.keys())
        assert isinstance(e["executable"], str) and os.path.isabs(e["executable"])
        assert isinstance(e["version"], str)
        assert isinstance(e["is_virtualenv"], bool)
    return data


def env_info(data):
    if isinstance(data, dict) and "executable" not in data and len(data) == 1:
        (data,) = data.values()
    assert isinstance(data, dict)
    return data


def vkey(v):
    return tuple(int(p) if p.isdigit() else 0 for p in v.split("."))


def exe_info(exe):
    out = subprocess.run(
        [exe, "-c", "import sys,json,platform;print(json.dumps([platform.python_version(),sys.prefix,sys.prefix!=sys.base_prefix]))"],
        capture_output=True, text=True, timeout=30,
    )
    return json.loads(out.stdout)


# ----------------------------------------------------------------- env list


def test_env_list_format_sorted_dedup(tmp_path):
    envs = env_entries(load(run_sith("env", "list", cwd=str(tmp_path))))
    keys = [(vkey(e["version"]), e["executable"]) for e in envs]
    expected = sorted(keys, key=lambda k: (tuple(-x for x in k[0]), k[1]))
    assert keys == expected
    resolved = [os.path.realpath(e["executable"]) for e in envs]
    assert len(resolved) == len(set(resolved))


# ----------------------------------------------------------------- find-virtualenvs


@pytest.fixture(scope="module")
def venv_dir(tmp_path_factory):
    base = tmp_path_factory.mktemp("venvs")
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(base / "myenv")],
        check=True, capture_output=True, timeout=120,
    )
    (base / "notanenv").mkdir()
    return base


def test_find_virtualenvs_in_path(venv_dir, tmp_path):
    envs = env_entries(load(run_sith("env", "find-virtualenvs", "--path", venv_dir, cwd=str(tmp_path))))
    assert envs
    assert all(e["is_virtualenv"] is True for e in envs)
    mine = [e for e in envs if e["executable"].startswith(str(venv_dir / "myenv"))]
    assert len(mine) == 1
    assert mine[0]["version"] == platform.python_version()
    assert not any("notanenv" in e["executable"] for e in envs)


def test_find_virtualenvs_dot_venv_in_cwd(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(tmp_path / ".venv")],
        check=True, capture_output=True, timeout=120,
    )
    envs = env_entries(load(run_sith("env", "find-virtualenvs", cwd=str(tmp_path))))
    mine = [e for e in envs if e["executable"].startswith(str(tmp_path / ".venv"))
            or e["executable"].startswith(os.path.realpath(tmp_path / ".venv"))]
    assert len(mine) == 1
    assert mine[0]["is_virtualenv"] is True


# ----------------------------------------------------------------- env info


def test_env_info_current_python(tmp_path):
    version, prefix, is_venv = exe_info(sys.executable)
    info = env_info(load(run_sith("env", "info", sys.executable, cwd=str(tmp_path))))
    assert ENV_FIELDS | {"prefix", "sys_path"} <= set(info.keys())
    assert os.path.isabs(info["executable"])
    assert info["version"] == version
    assert os.path.realpath(info["prefix"]) == os.path.realpath(prefix)
    assert info["is_virtualenv"] is is_venv
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert info["sys_path"]


def test_env_info_venv(venv_dir, tmp_path):
    exe = venv_dir / "myenv" / "bin" / "python"
    info = env_info(load(run_sith("env", "info", exe, cwd=str(tmp_path))))
    assert info["is_virtualenv"] is True
    assert os.path.realpath(info["prefix"]) == os.path.realpath(venv_dir / "myenv")
    assert info["version"] == platform.python_version()


def test_env_info_default(tmp_path):
    info = env_info(load(run_sith("env", "info", cwd=str(tmp_path))))
    assert ENV_FIELDS | {"prefix", "sys_path"} <= set(info.keys())


def test_env_info_missing_executable(tmp_path):
    res = run_sith("env", "info", tmp_path / "nope" / "python", cwd=str(tmp_path))
    assert res.returncode == 1


def test_env_info_not_python(tmp_path):
    p = tmp_path / "fake"
    p.write_text("not a python\n")
    res = run_sith("env", "info", p, cwd=str(tmp_path))
    assert res.returncode == 1


# ----------------------------------------------------------------- project init


def cfg(root):
    return json.loads((root / ".sith" / "project.json").read_text())


def test_project_init_defaults(tmp_path):
    res = run_sith("project", "init", tmp_path, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    c = cfg(tmp_path)
    assert c["environment_path"] == ""
    assert c["sys_path"] == []
    assert c["added_sys_path"] == []
    assert c["smart_sys_path"] is True


def test_project_init_default_dir_is_cwd(tmp_path):
    res = run_sith("project", "init", cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    assert cfg(tmp_path)["smart_sys_path"] is True


def test_project_init_flags_and_merge(tmp_path):
    a, b, c_ = str(tmp_path / "a"), str(tmp_path / "b"), str(tmp_path / "c")
    res = run_sith("project", "init", tmp_path, "--environment", sys.executable,
                   "--sys-path", a + "," + b, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    c = cfg(tmp_path)
    assert c["environment_path"] == sys.executable
    assert c["sys_path"] == [a, b]
    assert c["added_sys_path"] == []
    # second run only changes added_sys_path
    res = run_sith("project", "init", tmp_path, "--added-sys-path", c_, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    c = cfg(tmp_path)
    assert c["environment_path"] == sys.executable
    assert c["sys_path"] == [a, b]
    assert c["added_sys_path"] == [c_]
    assert c["smart_sys_path"] is True


def test_project_init_preserves_existing_fields(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps(
        {"environment_path": "", "sys_path": [], "added_sys_path": [], "smart_sys_path": False}))
    res = run_sith("project", "init", tmp_path, "--environment", sys.executable, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    c = cfg(tmp_path)
    assert c["smart_sys_path"] is False
    assert c["environment_path"] == sys.executable


# ----------------------------------------------------------------- project config loading


def ext_project(root, config):
    (root / "libs").mkdir()
    (root / "libs" / "extlib.py").write_text("def thing():\n    pass\n")
    src = "import extlib\nextlib.th<|>\n"
    (root / "main.py").write_text(src.replace(MARK, ""))
    if config is not None:
        (root / ".sith").mkdir()
        (root / ".sith" / "project.json").write_text(json.dumps(config))
    return root / "main.py"


def complete_ext(root, *flags):
    data = load(run_sith("complete", root / "main.py", 2, 9, "--project", root, *flags, cwd=str(root)))
    return names(data["completions"])


def test_unconfigured_external_module_unresolved(tmp_path):
    ext_project(tmp_path, None)
    assert "thing" not in complete_ext(tmp_path)


def test_added_sys_path_resolves_module(tmp_path):
    ext_project(tmp_path, {"environment_path": "", "sys_path": [], "smart_sys_path": True,
                           "added_sys_path": [str(tmp_path / "libs")]})
    assert "thing" in complete_ext(tmp_path)


def test_added_sys_path_via_project_init(tmp_path):
    ext_project(tmp_path, None)
    res = run_sith("project", "init", tmp_path, "--added-sys-path", tmp_path / "libs", cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    assert "thing" in complete_ext(tmp_path)
    (tmp_path / "main.py").write_text("import extlib\nextlib.thing\n")
    data = load(run_sith("goto", tmp_path / "main.py", 2, 8, "--project", tmp_path,
                         "--follow-imports", cwd=str(tmp_path)))
    defs = data["definitions"]
    assert defs and defs[0]["name"] == "thing" and defs[0]["line"] == 1


def test_explicit_sys_path_resolves_module(tmp_path):
    ext_project(tmp_path, {"environment_path": "", "sys_path": [str(tmp_path / "libs")],
                           "added_sys_path": [], "smart_sys_path": True})
    assert "thing" in complete_ext(tmp_path)


def test_smart_sys_path_false_keeps_explicit_paths(tmp_path):
    ext_project(tmp_path, {"environment_path": "", "sys_path": [], "smart_sys_path": False,
                           "added_sys_path": [str(tmp_path / "libs")]})
    assert "thing" in complete_ext(tmp_path)
    assert "thing" in complete_ext(tmp_path, "--setting", "smart_sys_path=false")


# ----------------------------------------------------------------- context


CTX_SRC = (
    "import os\n"                    # 1
    "class Outer:\n"                 # 2
    "    x = 1\n"                    # 3
    "    def method(self):\n"        # 4
    "        def inner():\n"         # 5
    "            return 1\n"         # 6
    "        return inner\n"         # 7
    "\n"                             # 8
    "def top():\n"                   # 9
    "    pass\n"                     # 10
    "y = 2\n"                        # 11
)


def context(tmp_path, line, col):
    p = tmp_path / "main.py"
    p.write_text(CTX_SRC)
    data = load(run_sith("context", p, line, col, "--project", tmp_path, cwd=str(tmp_path)))
    assert list(data.keys()) == ["context"]
    for s in data["context"]:
        assert set(s.keys()) == CTX_FIELDS
    return data["context"]


def test_context_module_level(tmp_path):
    assert context(tmp_path, 11, 0) == []
    assert context(tmp_path, 1, 3) == []


def test_context_nested(tmp_path):
    assert context(tmp_path, 6, 12) == [
        {"name": "Outer", "type": "class", "line": 2, "column": 0},
        {"name": "method", "type": "function", "line": 4, "column": 4},
        {"name": "inner", "type": "function", "line": 5, "column": 8},
    ]


def test_context_class_body(tmp_path):
    assert context(tmp_path, 3, 4) == [{"name": "Outer", "type": "class", "line": 2, "column": 0}]


def test_context_method_body(tmp_path):
    assert context(tmp_path, 7, 8) == [
        {"name": "Outer", "type": "class", "line": 2, "column": 0},
        {"name": "method", "type": "function", "line": 4, "column": 4},
    ]


def test_context_top_function(tmp_path):
    assert context(tmp_path, 10, 4) == [{"name": "top", "type": "function", "line": 9, "column": 0}]


# ----------------------------------------------------------------- --setting


SET_SRC = "def func():\n    pass\nclass Klass:\n    pass\nfuncvar = 1\n"


def complete_at(tmp_path, src, line, col, *flags):
    p = tmp_path / "main.py"
    p.write_text(src)
    return load(run_sith("complete", p, line, col, *flags, cwd=str(tmp_path)))["completions"]


def by(comps, n):
    m = [c for c in comps if c["name"] == n]
    assert m, (n, names(comps))
    return m[0]


def test_case_insensitive_default(tmp_path):
    comps = complete_at(tmp_path, SET_SRC + "fu\n", 6, 2)
    assert "FutureWarning" in names(comps)


def test_case_insensitive_false(tmp_path):
    comps = complete_at(tmp_path, SET_SRC + "fu\n", 6, 2, "--setting", "case_insensitive=false")
    assert "FutureWarning" not in names(comps)
    assert "func" in names(comps) and "funcvar" in names(comps)


def test_setting_bool_case_insensitive_value(tmp_path):
    comps = complete_at(tmp_path, SET_SRC + "fu\n", 6, 2, "--setting", "case_insensitive=FALSE")
    assert "FutureWarning" not in names(comps)


def test_add_bracket(tmp_path):
    comps = complete_at(tmp_path, SET_SRC + "fu\n", 6, 2, "--setting", "add_bracket=true")
    assert by(comps, "func")["complete"] == "nc("
    assert by(comps, "funcvar")["complete"] == "ncvar"
    comps = complete_at(tmp_path, SET_SRC + "Kl\n", 6, 2, "--setting", "add_bracket=True")
    assert by(comps, "Klass")["complete"] == "ass("


def test_add_bracket_default_off(tmp_path):
    comps = complete_at(tmp_path, SET_SRC + "fu\n", 6, 2)
    assert by(comps, "func")["complete"] == "nc"


def test_multiple_settings(tmp_path):
    comps = complete_at(tmp_path, SET_SRC + "fu\n", 6, 2, "--setting", "add_bracket=true",
                        "--setting", "case_insensitive=false", "--setting", "dynamic_params=false")
    assert by(comps, "func")["complete"] == "nc("
    assert "FutureWarning" not in names(comps)


@pytest.mark.parametrize("cmd", ["infer", "goto", "signatures"])
def test_setting_accepted_by_other_commands(tmp_path, cmd):
    p = tmp_path / "main.py"
    p.write_text(SET_SRC + "func()\n")
    res = run_sith(cmd, p, 6, 1, "--setting", "dynamic_params=false", cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("setting", ["bogus=true", "case_insensitive=maybe", "add_bracket=1",
                                     "noequals"])
def test_invalid_setting(tmp_path, setting):
    p = tmp_path / "main.py"
    p.write_text(SET_SRC + "fu\n")
    res = run_sith("complete", p, 6, 2, "--setting", setting, cwd=str(tmp_path))
    assert res.returncode == 1
