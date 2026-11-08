"""Acceptance tests for checkpoint 6: ``env`` discovery commands, ``project
init`` and project configuration loading."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import SITH, locate, run_sith


def make_project(root, files):
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return root


def run_env(*args, cwd, home=None):
    env = dict(os.environ)
    if home is not None:
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
    return subprocess.run(
        [sys.executable, str(SITH), *[str(a) for a in args]],
        capture_output=True, text=True, cwd=str(cwd), env=env, timeout=120,
    )


def result_list(data):
    if isinstance(data, list):
        return data
    assert isinstance(data, dict)
    lists = [v for v in data.values() if isinstance(v, list)]
    assert len(lists) == 1, data
    return lists[0]


def result_obj(data):
    assert isinstance(data, dict)
    if "executable" in data:
        return data
    dicts = [v for v in data.values() if isinstance(v, dict)]
    assert len(dicts) == 1, data
    return dicts[0]


def version_tuple(v):
    return tuple(int(p) for p in v.split(".")[:3] if p.isdigit())


def bin_python(venv):
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def make_venv(path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(path)],
                   check=True, capture_output=True, timeout=300)
    return path


def same_file(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def venv_of(exe):
    """Return the venv directory for a bin/python style executable path."""
    return Path(exe).parent.parent


CURRENT_VERSION = "%d.%d.%d" % sys.version_info[:3]


@pytest.fixture(scope="module")
def venvs(tmp_path_factory):
    base = tmp_path_factory.mktemp("venvs")
    search = base / "search"
    search.mkdir()
    make_venv(search / "envA")
    (search / "notenv").mkdir()
    (search / "notenv" / "readme.txt").write_text("x", encoding="utf-8")
    home = base / "home"
    (home / ".virtualenvs").mkdir(parents=True)
    make_venv(home / ".virtualenvs" / "wrapped")
    proj = base / "proj"
    proj.mkdir()
    make_venv(proj / ".venv")
    empty = base / "empty"
    empty.mkdir()
    return {"search": search, "home": home, "proj": proj, "empty": empty}


def check_entry_fields(e):
    assert isinstance(e["executable"], str) and os.path.isabs(e["executable"])
    assert isinstance(e["version"], str) and version_tuple(e["version"])
    assert isinstance(e["is_virtualenv"], bool)


# ---------------------------------------------------------------- env list


def test_env_list_format_sorted_and_deduplicated(tmp_path):
    proc = run_env("env", "list", cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    envs = result_list(json.loads(proc.stdout))
    for e in envs:
        check_entry_fields(e)
    keys = [(tuple(-x for x in version_tuple(e["version"])), e["executable"]) for e in envs]
    assert keys == sorted(keys)
    resolved = [os.path.realpath(e["executable"]) for e in envs]
    assert len(resolved) == len(set(resolved))


# ---------------------------------------------------------------- find-virtualenvs


def find_venvs(venvs, cwd, path=None):
    args = ["env", "find-virtualenvs"]
    if path is not None:
        args += ["--path", path]
    proc = run_env(*args, cwd=cwd, home=venvs["home"])
    assert proc.returncode == 0, proc.stderr
    envs = result_list(json.loads(proc.stdout))
    for e in envs:
        check_entry_fields(e)
        assert e["is_virtualenv"] is True
    return envs


def has_venv(envs, venv_dir):
    return any(same_file(venv_of(e["executable"]), venv_dir) for e in envs)


def test_find_virtualenvs_in_path(venvs):
    envs = find_venvs(venvs, venvs["empty"], path=venvs["search"])
    assert has_venv(envs, venvs["search"] / "envA")
    assert not has_venv(envs, venvs["search"] / "notenv")
    entry = [e for e in envs if same_file(venv_of(e["executable"]), venvs["search"] / "envA")][0]
    assert entry["version"] == CURRENT_VERSION


def test_find_virtualenvs_in_home_virtualenvs(venvs):
    envs = find_venvs(venvs, venvs["empty"])
    assert has_venv(envs, venvs["home"] / ".virtualenvs" / "wrapped")
    assert not has_venv(envs, venvs["search"] / "envA")


def test_find_virtualenvs_dot_venv_in_cwd(venvs):
    envs = find_venvs(venvs, venvs["proj"])
    assert has_venv(envs, venvs["proj"] / ".venv")
    assert has_venv(envs, venvs["home"] / ".virtualenvs" / "wrapped")


def test_find_virtualenvs_sorted(venvs):
    envs = find_venvs(venvs, venvs["proj"], path=venvs["search"])
    keys = [(tuple(-x for x in version_tuple(e["version"])), e["executable"]) for e in envs]
    assert keys == sorted(keys)
    assert len(envs) >= 3


# ---------------------------------------------------------------- env info


def real_prefix(exe):
    out = subprocess.run([str(exe), "-c", "import sys; print(sys.prefix)"],
                         capture_output=True, text=True, check=True, timeout=60)
    return out.stdout.strip()


def test_env_info_current_python(tmp_path):
    proc = run_env("env", "info", sys.executable, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    info = result_obj(json.loads(proc.stdout))
    check_entry_fields(info)
    assert info["version"] == CURRENT_VERSION
    assert same_file(info["prefix"], real_prefix(sys.executable))
    assert isinstance(info["sys_path"], list)
    assert all(isinstance(p, str) for p in info["sys_path"])
    assert info["is_virtualenv"] == (sys.prefix != sys.base_prefix)


def test_env_info_virtualenv(venvs, tmp_path):
    exe = bin_python(venvs["search"] / "envA")
    proc = run_env("env", "info", exe, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    info = result_obj(json.loads(proc.stdout))
    check_entry_fields(info)
    assert info["is_virtualenv"] is True
    assert info["version"] == CURRENT_VERSION
    assert same_file(info["prefix"], venvs["search"] / "envA")
    assert any("site-packages" in p for p in info["sys_path"])


def test_env_info_missing_executable(tmp_path):
    proc = run_env("env", "info", tmp_path / "no" / "python", cwd=tmp_path)
    assert proc.returncode == 1


@pytest.mark.skipif(os.name == "nt", reason="shell script executable")
def test_env_info_not_python(tmp_path):
    fake = tmp_path / "fakepython"
    fake.write_text("#!/bin/sh\necho hello\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    proc = run_env("env", "info", fake, cwd=tmp_path)
    assert proc.returncode == 1


def test_env_commands_do_not_write_project_config(venvs, tmp_path):
    run_env("env", "list", cwd=tmp_path)
    run_env("env", "find-virtualenvs", cwd=tmp_path, home=venvs["home"])
    run_env("env", "info", sys.executable, cwd=tmp_path)
    assert not (tmp_path / ".sith").exists()


# ---------------------------------------------------------------- project init


DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
            "smart_sys_path": True}


def load_cfg(root):
    return json.loads((root / ".sith" / "project.json").read_text(encoding="utf-8"))


def test_project_init_defaults_in_dir(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    proc = run_env("project", "init", proj, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = load_cfg(proj)
    for k, v in DEFAULTS.items():
        assert cfg[k] == v


def test_project_init_defaults_cwd(tmp_path):
    proc = run_env("project", "init", cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = load_cfg(tmp_path)
    for k, v in DEFAULTS.items():
        assert cfg[k] == v


def test_project_init_with_flags(tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("a", "b", "c"))
    proc = run_env("project", "init", tmp_path, "--environment", sys.executable,
                   "--sys-path", f"{a},{b}", "--added-sys-path", c, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = load_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a, b]
    assert cfg["added_sys_path"] == [c]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    extra = str(tmp_path / "extra")
    proc = run_env("project", "init", tmp_path, "--environment", sys.executable, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    proc = run_env("project", "init", tmp_path, "--added-sys-path", extra, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = load_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["added_sys_path"] == [extra]
    assert cfg["sys_path"] == []


def test_project_init_preserves_handwritten_fields(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps({
        "environment_path": "", "sys_path": [], "added_sys_path": [],
        "smart_sys_path": False}), encoding="utf-8")
    proc = run_env("project", "init", tmp_path, "--environment", sys.executable, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    cfg = load_cfg(tmp_path)
    assert cfg["smart_sys_path"] is False
    assert cfg["environment_path"] == sys.executable


# ---------------------------------------------------------------- config loading


def write_cfg(root, **fields):
    cfg = dict(DEFAULTS)
    cfg.update(fields)
    (root / ".sith").mkdir(exist_ok=True)
    (root / ".sith" / "project.json").write_text(json.dumps(cfg), encoding="utf-8")


def infer_at(root, rel, needle, *extra):
    path = root / rel
    line, col = locate(path.read_text(encoding="utf-8"), needle)
    proc = run_sith("infer", path, line, col, "--project", root, *extra)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def external_setup(tmp_path):
    proj = tmp_path / "proj"
    ext = tmp_path / "ext"
    make_project(proj, {"main.py": "from zqextlib import zq_thing\n\nzq_thing\n"})
    make_project(ext, {"zqextlib.py": "def zq_thing():\n    pass\n"})
    return proj, ext


def test_added_sys_path_makes_module_resolvable(tmp_path):
    proj, ext = external_setup(tmp_path)
    assert infer_at(proj, "main.py", "zq_thing") == []
    write_cfg(proj, added_sys_path=[str(ext)])
    defs = infer_at(proj, "main.py", "zq_thing")
    assert [d["full_name"] for d in defs] == ["zqextlib.zq_thing"]


def test_sys_path_makes_module_resolvable(tmp_path):
    proj, ext = external_setup(tmp_path)
    write_cfg(proj, sys_path=[str(ext)])
    defs = infer_at(proj, "main.py", "zq_thing")
    assert [d["full_name"] for d in defs] == ["zqextlib.zq_thing"]


def test_added_sys_path_works_for_complete(tmp_path):
    proj, ext = external_setup(tmp_path)
    (proj / "main.py").write_text("import zqextlib\nzqextlib.zq_", encoding="utf-8")
    write_cfg(proj, added_sys_path=[str(ext)])
    proc = run_sith("complete", proj / "main.py", 2, 12, "--project", proj)
    assert proc.returncode == 0, proc.stderr
    comps = json.loads(proc.stdout)["completions"]
    assert [c["name"] for c in comps] == ["zq_thing"]


def local_setup(tmp_path):
    return make_project(tmp_path, {
        "zqlib/__init__.py": "",
        "zqlib/util.py": "def util_fn():\n    pass\n",
        "app/main.py": "from zqlib.util import util_fn\n\nutil_fn\n",
    })


def test_smart_sys_path_default_resolves_project_root(tmp_path):
    local_setup(tmp_path)
    write_cfg(tmp_path)
    defs = infer_at(tmp_path, "app/main.py", "util_fn")
    assert [d["full_name"] for d in defs] == ["zqlib.util.util_fn"]


def test_smart_sys_path_false_in_config_disables_auto_paths(tmp_path):
    local_setup(tmp_path)
    write_cfg(tmp_path, smart_sys_path=False)
    assert infer_at(tmp_path, "app/main.py", "util_fn") == []


def test_smart_sys_path_false_with_explicit_path(tmp_path):
    local_setup(tmp_path)
    write_cfg(tmp_path, smart_sys_path=False, added_sys_path=[str(tmp_path)])
    defs = infer_at(tmp_path, "app/main.py", "util_fn")
    assert [d["full_name"] for d in defs] == ["zqlib.util.util_fn"]


def test_smart_sys_path_setting_flag(tmp_path):
    local_setup(tmp_path)
    assert infer_at(tmp_path, "app/main.py", "util_fn", "--setting",
                    "smart_sys_path=false") == []


def test_setting_overrides_project_config(tmp_path):
    local_setup(tmp_path)
    write_cfg(tmp_path, smart_sys_path=False)
    defs = infer_at(tmp_path, "app/main.py", "util_fn", "--setting", "smart_sys_path=true")
    assert [d["full_name"] for d in defs] == ["zqlib.util.util_fn"]


def test_project_init_then_analysis(tmp_path):
    proj, ext = external_setup(tmp_path)
    proc = run_env("project", "init", proj, "--added-sys-path", ext, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    defs = infer_at(proj, "main.py", "zq_thing")
    assert [d["full_name"] for d in defs] == ["zqextlib.zq_thing"]
