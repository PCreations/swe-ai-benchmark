"""QA round 3 for checkpoint 6: env discovery with fake interpreters.

QA's fakes are not available.  The observations were:

* `env find-virtualenvs` (with `--path` and default locations) did not list
  the fake virtualenvs at all;
* `env info <fake>` reported the directory above `bin/` as prefix instead of
  the prefix the interpreter itself reports (`/tmp/fakevenv`).

Both point to fakes the tool cannot query with its single JSON probe.  The
tests below cover the variants identified:

1. Virtualenv layouts found in the searched locations (`<dir>/bin/python`)
   are virtualenvs even without a `pyvenv.cfg` marker and with an
   interpreter that only prints a `Python X.Y.Z` banner.
2. An interpreter that prints its metadata as a Python literal dict (repr,
   single quotes) instead of JSON.
3. An interpreter that cannot run the JSON probe (no `json` module) but
   answers simple one-value queries (`print(sys.prefix)` etc.) in plain text.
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
PREFIX = "/tmp/fakevenv"
SITE = PREFIX + "/lib/python3.11/site-packages"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX fake executables")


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


def _write_exe(path, script):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def banner_python(path, version):
    """Prints `Python <version>` whatever it is asked; no pyvenv.cfg."""
    return _write_exe(path, "#!/bin/sh\necho 'Python %s'\n" % version)


def repr_python(path, version):
    """Answers `--version` with a banner, anything else with a Python-literal
    dict (single quotes, True) describing itself."""
    blob = repr({"version": version, "prefix": PREFIX, "base_prefix": "/usr",
                 "is_virtualenv": True, "sys_path": [SITE]})
    return _write_exe(path, (
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--version\" ] || [ \"$1\" = \"-V\" ]; then\n"
        "  echo 'Python %s'\n  exit 0\nfi\n"
        "cat <<'EOF'\n%s\nEOF\n") % (version, blob))


def plain_query_python(path, version):
    """A minimal interpreter without `json`: code importing json fails; simple
    one-value queries are answered in plain text."""
    return _write_exe(path, (
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--version\" ] || [ \"$1\" = \"-V\" ]; then\n"
        "  echo 'Python %(v)s'\n  exit 0\nfi\n"
        "code=\"$*\"\n"
        "case \"$code\" in\n"
        "  *json*)\n"
        "    echo \"ModuleNotFoundError: No module named 'json'\" >&2; exit 1;;\n"
        "  *base_prefix*) echo '/usr';;\n"
        "  *real_prefix*) echo 'None';;\n"
        "  *prefix*) echo '%(p)s';;\n"
        "  *path*) echo '%(s)s';;\n"
        "  *version*) echo '%(v)s';;\n"
        "  *) echo \"SyntaxError: unsupported\" >&2; exit 1;;\n"
        "esac\n") % {"v": version, "p": PREFIX, "s": SITE})


# ------------------------------------------------- find-virtualenvs locations

def test_find_virtualenvs_path_subdirs_without_pyvenv_cfg(tmp_path):
    tmp = tmp_path.resolve()
    envs = tmp / "envs"
    exe1 = banner_python(envs / "one" / "bin" / "python", "3.11.6")
    exe2 = banner_python(envs / "two" / "bin" / "python", "3.10.2")
    banner_python(envs / "nested" / "deep" / "bin" / "python", "3.9.1")
    home = tmp / "home"
    home.mkdir()
    work = tmp / "work"
    work.mkdir()
    items = env_items(ok(run(["env", "find-virtualenvs", "--path", str(envs)], work,
                             {"HOME": str(home)})))
    exes = [e["executable"] for e in items]
    assert str(exe1) in exes, exes
    assert str(exe2) in exes, exes
    assert not any("deep" in e for e in exes), exes
    assert all(e["is_virtualenv"] is True for e in items), items
    mine = [e for e in items if e["executable"] in (str(exe1), str(exe2))]
    assert [e["version"] for e in mine] == ["3.11.6", "3.10.2"]


def test_find_virtualenvs_default_locations_without_pyvenv_cfg(tmp_path):
    tmp = tmp_path.resolve()
    home = tmp / "home"
    wrapper = banner_python(home / ".virtualenvs" / "wrapped" / "bin" / "python", "3.11.6")
    work = tmp / "work"
    dot = banner_python(work / ".venv" / "bin" / "python", "3.12.1")
    plain = banner_python(work / "venv" / "bin" / "python", "3.10.2")
    items = env_items(ok(run(["env", "find-virtualenvs"], work, {"HOME": str(home)})))
    exes = [e["executable"] for e in items]
    for exe in (wrapper, dot, plain):
        assert str(exe) in exes, (exe, exes)
    assert all(e["is_virtualenv"] is True for e in items), items


# -------------------------------------------------------- env info metadata

def test_env_info_python_literal_metadata(tmp_path):
    tmp = tmp_path.resolve()
    exe = repr_python(tmp / "venv" / "bin" / "python", "3.11.6")
    info = env_obj(ok(run(["env", "info", str(exe)], tmp)))
    assert info["executable"] == str(exe)
    assert info["version"] == "3.11.6"
    assert info["prefix"] == PREFIX
    assert info["is_virtualenv"] is True
    assert info["sys_path"] == [SITE]


def test_env_info_plain_text_queries(tmp_path):
    tmp = tmp_path.resolve()
    exe = plain_query_python(tmp / "venv" / "bin" / "python", "3.11.6")
    info = env_obj(ok(run(["env", "info", str(exe)], tmp)))
    assert info["executable"] == str(exe)
    assert info["version"] == "3.11.6"
    assert info["prefix"] == PREFIX
    assert info["is_virtualenv"] is True
    assert info["sys_path"] == [SITE]


def test_find_virtualenvs_python_literal_metadata(tmp_path):
    tmp = tmp_path.resolve()
    envs = tmp / "envs"
    exe = repr_python(envs / "lit" / "bin" / "python", "3.11.6")
    home = tmp / "home"
    home.mkdir()
    work = tmp / "work"
    work.mkdir()
    items = env_items(ok(run(["env", "find-virtualenvs", "--path", str(envs)], work,
                             {"HOME": str(home)})))
    mine = [e for e in items if e["executable"] == str(exe)]
    assert mine == [{"executable": str(exe), "version": "3.11.6",
                     "is_virtualenv": True}], items
