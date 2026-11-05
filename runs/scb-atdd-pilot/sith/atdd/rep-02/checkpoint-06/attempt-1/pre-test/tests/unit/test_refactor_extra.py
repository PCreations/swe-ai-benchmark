"""Extra checks for checkpoint 5 refactorings (not part of the acceptance suite)."""
import json
import os
import subprocess
import sys

SITH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sith.py")


def run(tmp_path, *args):
    return subprocess.run([sys.executable, SITH, *map(str, args), "--project", str(tmp_path)],
                          capture_output=True, text=True, cwd=str(tmp_path))


def test_errors_reports_errors_after_unclosed_bracket(tmp_path):
    (tmp_path / "e.py").write_text("a = (\nb = 1\nc = ]\nx = 1\ny = = 2\n")
    errs = json.loads(subprocess.run([sys.executable, SITH, "errors", tmp_path / "e.py"],
                                     capture_output=True, text=True).stdout)["errors"]
    assert [e["line"] for e in errs][-1] == 5
    assert len(errs) >= 2


def test_rename_submodule_from_import(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "mod.py").write_text("def f():\n    pass\n")
    (tmp_path / "u.py").write_text("import pkg.mod\nfrom pkg import mod\npkg.mod.f()\n")
    data = json.loads(run(tmp_path, "rename", tmp_path / "u.py", 2, 16, "--new-name", "mod2").stdout)
    assert data["renames"] == {"pkg/mod.py": "pkg/mod2.py"}
    assert data["changed_files"]["u.py"] == "import pkg.mod2\nfrom pkg import mod2\npkg.mod2.f()\n"


def test_inline_keeps_precedence_with_names(tmp_path):
    (tmp_path / "m.py").write_text("a = 2\nx = a + 1\nprint(x * 0)\n")
    data = json.loads(run(tmp_path, "inline", tmp_path / "m.py", 2, 0).stdout)
    assert data["changed_files"]["m.py"] == "a = 2\nprint((a + 1) * 0)\n"


def test_extract_function_rejects_return(tmp_path):
    (tmp_path / "m.py").write_text("def f(a):\n    b = a\n    return b\n")
    res = run(tmp_path, "extract-function", tmp_path / "m.py", 2, 4, "--until", "3:12", "--name", "g")
    assert res.returncode == 1 and res.stdout == ""
