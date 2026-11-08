"""Acceptance tests for `env` subcommands (checkpoint 6)."""
import os
import platform
import re
import shutil
import subprocess
import sys

import pytest

from cp6_helpers import ok_json, run_in, run_sith, same_file, single_list

ENV_FIELDS = {"executable", "version", "is_virtualenv"}
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+")


def _vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def make_venv(path):
    subprocess.run([sys.executable, "-m", "venv", "--copies", "--without-pip",
                    str(path)], check=True, capture_output=True, timeout=120)
    if os.name == "nt":
        return path / "Scripts" / "python.exe"
    return path / "bin" / "python"


@pytest.fixture(scope="module")
def venv_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("envs")
    exe = make_venv(root / "myenv")
    (root / "notanenv").mkdir()
    (root / "notanenv" / "README").write_text("x", encoding="utf-8")
    return root, exe


# ------------------------------------------------------------------ env list

def test_env_list_shape_and_order():
    envs = single_list(ok_json(run_sith("env", "list")))
    for e in envs:
        assert set(e) >= ENV_FIELDS
        assert os.path.isabs(e["executable"])
        assert VERSION_RE.match(e["version"])
        assert isinstance(e["is_virtualenv"], bool)
    keys = [(tuple(-x for x in _vkey(e["version"])), e["executable"])
            for e in envs]
    assert keys == sorted(keys)


def test_env_list_deduplicates_resolved_paths():
    envs = single_list(ok_json(run_sith("env", "list")))
    resolved = [os.path.normcase(os.path.realpath(e["executable"]))
                for e in envs]
    assert len(resolved) == len(set(resolved))


def test_env_list_is_deterministic():
    a = run_sith("env", "list")
    b = run_sith("env", "list")
    assert a.returncode == 0
    assert a.stdout == b.stdout


# -------------------------------------------------------- env info

def test_env_info_current_interpreter():
    data = ok_json(run_sith("env", "info", sys.executable))
    assert set(data) >= ENV_FIELDS | {"prefix", "sys_path"}
    assert same_file(data["executable"], sys.executable)
    assert data["version"] == platform.python_version()
    assert data["is_virtualenv"] == (sys.prefix != sys.base_prefix)
    assert same_file(data["prefix"], sys.prefix)
    assert isinstance(data["sys_path"], list)
    assert all(isinstance(p, str) for p in data["sys_path"])


def test_env_info_virtualenv(venv_root):
    root, exe = venv_root
    data = ok_json(run_sith("env", "info", exe))
    assert data["is_virtualenv"] is True
    assert same_file(data["prefix"], root / "myenv")
    assert data["version"] == platform.python_version()
    assert isinstance(data["sys_path"], list)


def test_env_info_missing_executable(tmp_path):
    r = run_sith("env", "info", tmp_path / "no-such-python")
    assert r.returncode == 1


def test_env_info_not_a_python(tmp_path):
    f = tmp_path / "fake_python"
    f.write_text("not python\n", encoding="utf-8")
    r = run_sith("env", "info", f)
    assert r.returncode == 1


def test_env_info_default_is_valid():
    if shutil.which("python3") is None:
        pytest.skip("no python3 on PATH")
    r = run_sith("env", "info")
    data = ok_json(r)
    assert set(data) >= ENV_FIELDS | {"prefix", "sys_path"}
    assert VERSION_RE.match(data["version"])


# ----------------------------------------------------- env find-virtualenvs

def test_find_virtualenvs_in_path(venv_root, tmp_path):
    root, exe = venv_root
    envs = single_list(ok_json(
        run_in(tmp_path, "env", "find-virtualenvs", "--path", root)))
    for e in envs:
        assert set(e) >= ENV_FIELDS
        assert e["is_virtualenv"] is True
    found = [e for e in envs if same_file(e["executable"], exe)]
    assert len(found) == 1
    assert found[0]["version"] == platform.python_version()
    assert not any("notanenv" in e["executable"] for e in envs)


def test_find_virtualenvs_in_cwd(tmp_path):
    exe = make_venv(tmp_path / ".venv")
    envs = single_list(ok_json(run_in(tmp_path, "env", "find-virtualenvs")))
    assert all(e["is_virtualenv"] is True for e in envs)
    assert any(same_file(e["executable"], exe) for e in envs)


def test_env_commands_do_not_write(tmp_path, venv_root):
    root, _ = venv_root
    before = sorted(os.listdir(tmp_path))
    run_in(tmp_path, "env", "list")
    run_in(tmp_path, "env", "find-virtualenvs", "--path", root)
    run_in(tmp_path, "env", "info", sys.executable)
    assert sorted(os.listdir(tmp_path)) == before
