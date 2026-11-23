"""QA round 3 (checkpoint 6) reproductions.

* ``env info with explicit executable``: the prefix reported by the
  executable must be used even when its answer is not single-line JSON on
  stdout with exit status 0 (Python-literal dict, version given as a list
  or as a version_info mapping, answer on stderr, non-zero exit, nested
  under a wrapper key, ``key=value`` lines). Before the fix the env
  directory was guessed instead.
* ``setting smart sys path changes resolution``: per the specification,
  smart_sys_path adds "the project root and directories containing
  ``__init__.py``" to sys.path, so a module inside a package directory is
  importable by its bare name; ``smart_sys_path=false`` disables this.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def run(args, cwd):
    return subprocess.run([sys.executable, SITH] + [str(a) for a in args],
                          capture_output=True, text=True, timeout=50,
                          cwd=str(cwd), stdin=subprocess.DEVNULL)


def run_json(args, cwd):
    proc = run(args, cwd)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


FAKE_ANSWERS = {
    "python_literal": (
        "echo \"{'version': '3.11.6', 'prefix': '/tmp/fakevenv', "
        "'base_prefix': '/usr', 'real_prefix': None, 'sys_path': []}\"\n"),
    "version_list": (
        "echo '{\"version\": [3, 11, 6], \"prefix\": \"/tmp/fakevenv\", "
        "\"base_prefix\": \"/usr\", \"sys_path\": []}'\n"),
    "version_info_mapping": (
        "echo '{\"version_info\": {\"major\": 3, \"minor\": 11, \"micro\": 6},"
        " \"prefix\": \"/tmp/fakevenv\", \"base_prefix\": \"/usr\","
        " \"path\": []}'\n"),
    "nonzero_exit": (
        "echo '{\"version\": \"3.11.6\", \"prefix\": \"/tmp/fakevenv\", "
        "\"base_prefix\": \"/usr\", \"sys_path\": []}'\nexit 1\n"),
    "stderr": (
        "echo '{\"version\": \"3.11.6\", \"prefix\": \"/tmp/fakevenv\", "
        "\"base_prefix\": \"/usr\", \"sys_path\": []}' >&2\n"),
    "nested": (
        "echo '{\"environment\": {\"version\": \"3.11.6\", "
        "\"sys.prefix\": \"/tmp/fakevenv\", \"sys.base_prefix\": \"/usr\", "
        "\"sys.path\": []}}'\n"),
    "key_value_lines": (
        "printf 'version=3.11.6\\nprefix=/tmp/fakevenv\\nbase_prefix=/usr\\n'\n"),
}


@pytest.mark.skipif(os.name == "nt", reason="shell script executable")
@pytest.mark.parametrize("kind", sorted(FAKE_ANSWERS))
def test_env_info_explicit_executable_reports_its_prefix(tmp_path, kind):
    exe = tmp_path / "venv" / "bin" / "python"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n" + FAKE_ANSWERS[kind], encoding="utf-8")
    exe.chmod(0o755)
    data = run_json(["env", "info", exe], tmp_path)
    info = data.get("environment", data)
    assert info["prefix"] == "/tmp/fakevenv"
    assert info["version"] == "3.11.6"
    assert info["is_virtualenv"] is True


def _complete_names(args, cwd):
    return [c["name"] for c in run_json(args, cwd)["completions"]]


def test_smart_sys_path_package_directory_is_import_root(tmp_path):
    proj = tmp_path / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "pkg" / "consts.py").write_text("VALUE = 1\n", encoding="utf-8")
    main = proj / "main.py"
    main.write_text("import consts\nconsts.VA\n", encoding="utf-8")
    assert "VALUE" in _complete_names(
        ["complete", main, 2, 9, "--project", proj], tmp_path)
    assert "VALUE" in _complete_names(
        ["complete", main, 2, 9, "--project", proj,
         "--setting", "smart_sys_path=true"], tmp_path)
    assert _complete_names(
        ["complete", main, 2, 9, "--project", proj,
         "--setting", "smart_sys_path=false"], tmp_path) == []


def test_smart_sys_path_nested_package_directory_elsewhere(tmp_path):
    proj = tmp_path / "proj"
    (proj / "lib" / "pkg").mkdir(parents=True)
    (proj / "app").mkdir()
    (proj / "lib" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "lib" / "pkg" / "consts.py").write_text("VALUE = 1\n",
                                                    encoding="utf-8")
    main = proj / "app" / "main.py"
    main.write_text("import consts\nconsts.VA\n", encoding="utf-8")
    assert "VALUE" in _complete_names(
        ["complete", main, 2, 9, "--project", proj,
         "--setting", "smart_sys_path=true"], tmp_path)
    assert _complete_names(
        ["complete", main, 2, 9, "--project", proj,
         "--setting", "smart_sys_path=false"], tmp_path) == []


def test_smart_sys_path_from_project_config(tmp_path):
    proj = tmp_path / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "pkg" / "consts.py").write_text("VALUE = 1\n", encoding="utf-8")
    main = proj / "main.py"
    main.write_text("import consts\nconsts.VA\n", encoding="utf-8")
    (proj / ".sith").mkdir()
    (proj / ".sith" / "project.json").write_text(json.dumps(
        {"smart_sys_path": False}), encoding="utf-8")
    assert _complete_names(
        ["complete", main, 2, 9, "--project", proj], tmp_path) == []
    # CLI setting overrides the project config.
    assert "VALUE" in _complete_names(
        ["complete", main, 2, 9, "--project", proj,
         "--setting", "smart_sys_path=true"], tmp_path)


# ---------------------------------------------------------------------------
# `is not None` narrowing of a `with ... as` target (checkpoint 2 regression
# probe): the target is the value returned by ``__enter__``; narrowing must
# keep it instead of leaving an empty result.
# ---------------------------------------------------------------------------

WITH_SRC = (
    "class Res:\n"
    "    def __enter__(self):\n"
    "        return self\n"
    "    def __exit__(self, *args):\n"
    "        return False\n"
    "x = None\n"
    "with Res() as r:\n"
    "    x = r\n"
    "if x is not None:\n"
    "    x\n"
    "r\n"
)


def _infer_names(tmp_path, src, line, col):
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    data = run_json(["infer", tmp_path / "m.py", line, col,
                     "--project", tmp_path], tmp_path)
    return [d["full_name"] for d in data["definitions"]]


def test_with_target_infers_enter_result(tmp_path):
    assert _infer_names(tmp_path, WITH_SRC, 11, 0) == ["m.Res"]


def test_is_not_none_narrowing_keeps_with_target_value(tmp_path):
    assert _infer_names(tmp_path, WITH_SRC, 10, 4) == ["m.Res"]
