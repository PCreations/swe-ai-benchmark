"""QA round 1 for checkpoint 6: env discovery with fake interpreters,
runtime attribute completion from namespaces, smart_sys_path resolution."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX fake executables")


def run(args, cwd, env_updates=None):
    env = dict(os.environ)
    if env_updates:
        env.update(env_updates)
    proc = subprocess.run([sys.executable, str(SITH), *args], cwd=str(cwd),
                          capture_output=True, text=True, timeout=50, env=env,
                          stdin=subprocess.DEVNULL)
    return proc


def ok(proc):
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def env_items(data):
    if isinstance(data, list):
        return data
    assert isinstance(data, dict) and len(data) == 1, data
    return next(iter(data.values()))


def env_obj(data):
    if "executable" in data:
        return data
    return next(iter(data.values()))


def fake_python(path, version):
    """A fake interpreter: prints `Python <version>` whatever it is asked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho 'Python %s'\n" % version, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def fake_venv(venv_dir, version):
    exe = fake_python(venv_dir / "bin" / "python", version)
    (venv_dir / "pyvenv.cfg").write_text(
        "home = /usr/bin\nversion = %s\ninclude-system-site-packages = false\n" % version,
        encoding="utf-8")
    return exe


def path_with(*dirs):
    return os.pathsep.join([str(d) for d in dirs] + [os.environ.get("PATH", "")])


def under(items, base):
    base = str(base)
    return [e for e in items if e["executable"].startswith(base + os.sep)]


# ------------------------------------------------------------------ env list

def test_env_list_includes_fake_envs(tmp_path):
    tmp = tmp_path.resolve()
    b1 = tmp / "a" / "bin"
    b2 = tmp / "b" / "bin"
    fake_python(b1 / "python3.11", "3.11.6")
    fake_python(b2 / "python3.10", "3.10.2")
    items = under(env_items(ok(run(["env", "list"], tmp,
                                   {"PATH": path_with(b1, b2)}))), tmp)
    assert len(items) >= 2, items
    by_exe = {e["executable"]: e for e in items}
    assert by_exe[str(b1 / "python3.11")]["version"] == "3.11.6"
    assert by_exe[str(b2 / "python3.10")]["version"] == "3.10.2"
    assert by_exe[str(b1 / "python3.11")]["is_virtualenv"] is False


def test_env_list_sort_order_descending_version(tmp_path):
    tmp = tmp_path.resolve()
    dirs = []
    for d, name, v in (("x", "python3.9", "3.9.18"), ("y", "python3.12", "3.12.1"),
                       ("z", "python3.10", "3.10.13")):
        fake_python(tmp / d / "bin" / name, v)
        dirs.append(tmp / d / "bin")
    items = under(env_items(ok(run(["env", "list"], tmp,
                                   {"PATH": path_with(*dirs)}))), tmp)
    assert len(items) >= 3, items
    assert [e["version"] for e in items] == ["3.12.1", "3.10.13", "3.9.18"]


def test_env_list_equal_versions_sort_by_executable_path(tmp_path):
    tmp = tmp_path.resolve()
    b_dir = tmp / "bbb" / "bin"
    a_dir = tmp / "aaa" / "bin"
    fake_python(b_dir / "python3.11", "3.11.6")
    fake_python(a_dir / "python3.11", "3.11.6")
    items = under(env_items(ok(run(["env", "list"], tmp,
                                   {"PATH": path_with(b_dir, a_dir)}))), tmp)
    assert len(items) >= 2, items
    assert [e["executable"] for e in items] == [str(a_dir / "python3.11"),
                                                 str(b_dir / "python3.11")]


def test_env_list_dedupes_symlinked_fake_executables(tmp_path):
    tmp = tmp_path.resolve()
    b = tmp / "bin"
    real = fake_python(b / "python3.11", "3.11.6")
    os.symlink(str(real), str(b / "python3"))
    items = under(env_items(ok(run(["env", "list"], tmp, {"PATH": path_with(b)}))), tmp)
    exes = [e["executable"] for e in items]
    resolved = [os.path.realpath(e) for e in exes]
    assert resolved.count(str(real)) == 1, exes
    assert len(items) == 1, exes


# --------------------------------------------------------- find-virtualenvs

def test_env_find_virtualenvs_with_path_finds_immediate_subdirs(tmp_path):
    tmp = tmp_path.resolve()
    envs = tmp / "envs"
    exe1 = fake_venv(envs / "one", "3.11.6")
    exe2 = fake_venv(envs / "two", "3.10.2")
    fake_venv(envs / "nested" / "deep", "3.9.1")  # not an immediate subdir
    home = tmp / "home"
    home.mkdir()
    work = tmp / "work"
    work.mkdir()
    items = env_items(ok(run(["env", "find-virtualenvs", "--path", str(envs)], work,
                             {"HOME": str(home)})))
    exes = [e["executable"] for e in items]
    assert any(os.path.realpath(e) == str(exe1) or e == str(exe1) for e in exes), exes
    assert any(os.path.realpath(e) == str(exe2) or e == str(exe2) for e in exes), exes
    assert not any("deep" in e for e in exes), exes
    assert all(e["is_virtualenv"] is True for e in items)


def test_env_find_virtualenvs_scans_default_locations(tmp_path):
    tmp = tmp_path.resolve()
    home = tmp / "home"
    wrapper = fake_venv(home / ".virtualenvs" / "wrapped", "3.11.6")
    work = tmp / "work"
    dot = fake_venv(work / ".venv", "3.12.1")
    plain = fake_venv(work / "venv", "3.10.2")
    items = env_items(ok(run(["env", "find-virtualenvs"], work, {"HOME": str(home)})))
    exes = [e["executable"] for e in items]
    for exe in (wrapper, dot, plain):
        assert any(e == str(exe) or os.path.realpath(e) == str(exe) for e in exes), \
            (exe, exes)
    assert all(e["is_virtualenv"] is True for e in items)


# ------------------------------------------------------------------ env info

def test_env_info_with_explicit_executable(tmp_path):
    tmp = tmp_path.resolve()
    exe = fake_venv(tmp / "venv", "3.11.6")
    proc = run(["env", "info", str(exe)], tmp)
    info = env_obj(ok(proc))
    assert info["executable"] == str(exe)
    assert info["version"] == "3.11.6"
    assert info["is_virtualenv"] is True
    assert isinstance(info["prefix"], str)
    assert isinstance(info["sys_path"], list)


# ------------------------------------------------- runtime attribute completion

def _complete_names(tmp_path, src, ns):
    f = tmp_path / "main.py"
    f.write_text(src, encoding="utf-8")
    nsf = tmp_path / "ns.json"
    nsf.write_text(json.dumps(ns), encoding="utf-8")
    lines = src.split("\n")
    data = ok(run(["complete", str(f), str(len(lines)), str(len(lines[-1])),
                   "--interpreter", "--namespaces", str(nsf)], tmp_path))
    return [c["name"] for c in data["completions"]]


def test_runtime_module_attribute_completion_from_namespaces(tmp_path):
    ns = [{"pd": {"type": "module", "module": "pandas",
                  "attributes": ["groupby", "DataFrame", "read_csv"]}}]
    names = _complete_names(tmp_path, "pd.gr", ns)
    assert "groupby" in names
    assert "read_csv" not in names
    assert "groupby" in _complete_names(tmp_path, "pd.", ns)


def test_runtime_class_attribute_completion_from_namespaces(tmp_path):
    ns = [{"Frame": {"type": "class", "attributes": ["groupby", "head"]}}]
    names = _complete_names(tmp_path, "Frame.", ns)
    assert "groupby" in names and "head" in names


def test_runtime_attribute_completion_first_namespace_wins(tmp_path):
    ns = [{"obj": {"type": "module", "attributes": ["groupby"]}},
          {"obj": {"type": "module", "attributes": ["other_attr"]}}]
    names = _complete_names(tmp_path, "obj.", ns)
    assert "groupby" in names
    assert "other_attr" not in names


# -------------------------------------------------------------- smart_sys_path

def test_setting_smart_sys_path_changes_resolution(tmp_path):
    proj = tmp_path / "proj"
    pkg = proj / "src" / "mypkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "consts.py").write_text("VALUE = 1\nOTHER = 2\n", encoding="utf-8")
    src = "from mypkg.consts import VAL"
    (pkg / "main.py").write_text(src, encoding="utf-8")
    args = ["complete", str(pkg / "main.py"), "1", str(len(src)), "--project", str(proj)]
    on = ok(run(args + ["--setting", "smart_sys_path=true"], tmp_path))
    assert "VALUE" in [c["name"] for c in on["completions"]]
    default = ok(run(args, tmp_path))
    assert "VALUE" in [c["name"] for c in default["completions"]]
    off = ok(run(args + ["--setting", "smart_sys_path=false"], tmp_path))
    assert "VALUE" not in [c["name"] for c in off["completions"]]
