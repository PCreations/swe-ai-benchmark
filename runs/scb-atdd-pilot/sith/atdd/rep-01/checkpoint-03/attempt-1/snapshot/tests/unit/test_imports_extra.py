import json
import os
import subprocess
import sys

SITH = os.path.join(os.path.dirname(__file__), "..", "..", "sith.py")


def run(tmp_path, cmd, src, line, col, *extra):
    p = tmp_path / "main.py"
    p.write_text(src, encoding="utf-8")
    proc = subprocess.run([sys.executable, SITH, cmd, str(p), str(line), str(col), *extra],
                          capture_output=True)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    return data.get("definitions", data.get("completions"))


def test_follow_stdlib_falls_back_to_import(tmp_path):
    d = run(tmp_path, "goto", "import json\njson\n", 2, 0, "--follow-imports")
    assert [(x["module_path"], x["line"], x["column"]) for x in d] == [("main.py", 1, 7)]


def test_follow_import_of_package(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    d = run(tmp_path, "goto", "import pkg\npkg\n", 2, 0, "--follow-imports")
    assert [(x["module_path"], x["type"]) for x in d] == [("pkg/__init__.py", "module")]


def test_import_dotted_stdlib_attribute_module(tmp_path):
    c = run(tmp_path, "complete", "import os.pa\n", 1, 12)
    assert [x["name"] for x in c] == ["path"]


def test_import_alias_position_completes_nothing(tmp_path):
    assert run(tmp_path, "complete", "import os as \n", 1, 13) == []


def test_third_party_modules_are_unresolvable(tmp_path):
    # pytest is installed in the venv but is not stdlib / project code
    assert run(tmp_path, "infer", "import pytest\npytest\n", 2, 0) == []


def test_follow_flag_rejected_for_infer(tmp_path):
    p = tmp_path / "main.py"
    p.write_text("x = 1\n")
    proc = subprocess.run([sys.executable, SITH, "infer", str(p), "1", "0", "--follow-imports"],
                          capture_output=True)
    assert proc.returncode == 1
