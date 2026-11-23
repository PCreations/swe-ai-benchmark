"""QA round 2 for checkpoint 6.

* env discovery must trust the metadata reported by the interpreter itself
  (prefix / base_prefix / sys_path), whether it prints its JSON on one line
  or pretty-printed, and must not require an explicit `is_virtualenv` key
  nor a pyvenv.cfg marker file.
* runtime attribute completions derived from a namespace entry carry the
  namespace type string (`type`) and `"{type} (runtime)"` description.
* smart_sys_path adds directories containing `__init__.py` to the import
  search path.
"""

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

PREFIX = "/tmp/fakevenv"


def run(args, cwd, env_updates=None):
    env = dict(os.environ)
    if env_updates:
        env.update(env_updates)
    return subprocess.run([sys.executable, str(SITH), *args], cwd=str(cwd),
                          capture_output=True, text=True, timeout=50, env=env,
                          stdin=subprocess.DEVNULL)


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


def _meta(version):
    return {"version": version, "prefix": PREFIX, "base_prefix": "/usr",
            "sys_path": [PREFIX + "/lib/python3.11/site-packages"]}


def fake_json_python(path, version, pretty):
    """Fake interpreter that answers `--version` with a banner and anything
    else with a JSON blob describing itself (no pyvenv.cfg is created)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(_meta(version), indent=2 if pretty else None)
    script = ("#!/bin/sh\n"
              "if [ \"$1\" = \"--version\" ] || [ \"$1\" = \"-V\" ]; then\n"
              "  echo 'Python %s'\n  exit 0\nfi\n"
              "cat <<'EOF'\n%s\nEOF\n") % (version, blob)
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.mark.parametrize("pretty", [False, True])
def test_env_info_uses_interpreter_reported_prefix(tmp_path, pretty):
    tmp = tmp_path.resolve()
    exe = fake_json_python(tmp / "venv" / "bin" / "python", "3.11.6", pretty)
    info = env_obj(ok(run(["env", "info", str(exe)], tmp)))
    assert info["executable"] == str(exe)
    assert info["version"] == "3.11.6"
    assert info["prefix"] == PREFIX
    assert info["is_virtualenv"] is True
    assert info["sys_path"] == [PREFIX + "/lib/python3.11/site-packages"]


@pytest.mark.parametrize("pretty", [False, True])
def test_env_find_virtualenvs_with_path_json_reporting_fakes(tmp_path, pretty):
    tmp = tmp_path.resolve()
    envs = tmp / "envs"
    exe1 = fake_json_python(envs / "one" / "bin" / "python", "3.11.6", pretty)
    exe2 = fake_json_python(envs / "two" / "bin" / "python", "3.10.2", pretty)
    home = tmp / "home"
    home.mkdir()
    work = tmp / "work"
    work.mkdir()
    items = env_items(ok(run(["env", "find-virtualenvs", "--path", str(envs)], work,
                             {"HOME": str(home)})))
    exes = [e["executable"] for e in items]
    assert str(exe1) in exes, exes
    assert str(exe2) in exes, exes
    assert all(e["is_virtualenv"] is True for e in items)


@pytest.mark.parametrize("pretty", [False, True])
def test_env_find_virtualenvs_default_locations_json_reporting_fakes(tmp_path, pretty):
    tmp = tmp_path.resolve()
    home = tmp / "home"
    wrapper = fake_json_python(home / ".virtualenvs" / "wrapped" / "bin" / "python",
                               "3.11.6", pretty)
    work = tmp / "work"
    dot = fake_json_python(work / ".venv" / "bin" / "python", "3.12.1", pretty)
    plain = fake_json_python(work / "venv" / "bin" / "python", "3.10.2", pretty)
    items = env_items(ok(run(["env", "find-virtualenvs"], work, {"HOME": str(home)})))
    exes = [e["executable"] for e in items]
    for exe in (wrapper, dot, plain):
        assert str(exe) in exes, (exe, exes)


# ------------------------------------------------- runtime attribute completion

def test_runtime_attribute_completion_carries_namespace_type(tmp_path):
    ns = [{"df": {"type": "DataFrame", "module": "pandas",
                  "attributes": ["groupby", "head"]}}]
    nsf = tmp_path / "ns.json"
    nsf.write_text(json.dumps(ns), encoding="utf-8")
    src = "df.gr"
    f = tmp_path / "main.py"
    f.write_text(src, encoding="utf-8")
    data = ok(run(["complete", str(f), "1", str(len(src)),
                   "--interpreter", "--namespaces", str(nsf)], tmp_path))
    comps = {c["name"]: c for c in data["completions"]}
    assert "groupby" in comps, data
    assert comps["groupby"]["type"] == "DataFrame"
    assert comps["groupby"]["description"] == "DataFrame (runtime)"


# -------------------------------------------------------------- smart_sys_path

def test_smart_sys_path_adds_package_directories(tmp_path):
    proj = tmp_path / "proj"
    pkg = proj / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "consts.py").write_text("VALUE = 1\n", encoding="utf-8")
    src = "from consts import VAL"
    (proj / "main.py").write_text(src, encoding="utf-8")
    args = ["complete", str(proj / "main.py"), "1", str(len(src)), "--project", str(proj)]
    names = lambda d: [c["name"] for c in d["completions"]]
    assert "VALUE" in names(ok(run(args, ROOT)))
    assert "VALUE" in names(ok(run(args + ["--setting", "smart_sys_path=true"], ROOT)))
    assert "VALUE" not in names(ok(run(args + ["--setting", "smart_sys_path=false"], ROOT)))
