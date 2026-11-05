"""Additional checks for the refactoring commands beyond the acceptance suite."""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def run(*args):
    return subprocess.run([sys.executable, SITH, *[str(a) for a in args]],
                          capture_output=True, cwd=ROOT, timeout=60)


def write(root, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def changed(proc):
    assert proc.returncode == 0, proc.stderr.decode()
    return json.loads(proc.stdout)


def test_rename_submodule_from_dotted_import(tmp_path):
    write(tmp_path, {"pkg/__init__.py": "", "pkg/mod.py": "X = 1\n",
                     "a.py": "from pkg.mod import X\nimport pkg.mod\nprint(X, pkg.mod.X)\n"})
    data = changed(run("rename", tmp_path / "a.py", 1, 10, "--new-name", "core",
                       "--project", tmp_path))
    assert data["renames"] == {"pkg/mod.py": "pkg/core.py"}
    assert data["changed_files"] == {
        "a.py": "from pkg.core import X\nimport pkg.core\nprint(X, pkg.core.X)\n"}


def test_rename_method_and_attribute_calls(tmp_path):
    write(tmp_path, {"m.py": "class A:\n    def meth(self):\n        return 1\n\nA().meth()\n"})
    data = changed(run("rename", tmp_path / "m.py", 2, 9, "--new-name", "run",
                       "--project", tmp_path))
    assert data["changed_files"] == {
        "m.py": "class A:\n    def run(self):\n        return 1\n\nA().run()\n"}


def test_inline_keeps_unary_and_subscript_semantics(tmp_path):
    write(tmp_path, {"m.py": "x = 1 + 2\nprint(-x, x)\n"})
    data = changed(run("inline", tmp_path / "m.py", 1, 0, "--project", tmp_path))
    assert data["changed_files"] == {"m.py": "print(-(1 + 2), 1 + 2)\n"}


def test_inline_last_statement_in_block_becomes_pass(tmp_path):
    write(tmp_path, {"m.py": "def f():\n    x = 1\n\nx = 2\nprint(x)\n"})
    data = changed(run("inline", tmp_path / "m.py", 4, 0, "--project", tmp_path))
    assert data["changed_files"] == {"m.py": "def f():\n    x = 1\n\nprint(2)\n"}


def test_extract_function_from_method_goes_before_class(tmp_path):
    src = "class A:\n    def meth(self):\n        return 1\n\nprint(A().meth())\n"
    write(tmp_path, {"m.py": src})
    data = changed(run("extract-function", tmp_path / "m.py", 3, 8, "--until", "3:16",
                       "--name", "one", "--project", tmp_path))
    out = data["changed_files"]["m.py"]
    assert out.startswith("def one():\n    return 1\n\nclass A:\n")
    assert "        return one()\n" in out
    proc = subprocess.run([sys.executable, "-c", out], capture_output=True)
    assert proc.stdout == b"1\n"


def test_extract_function_rejects_break_outside_loop(tmp_path):
    src = "for i in range(3):\n    if i:\n        break\n"
    write(tmp_path, {"m.py": src})
    proc = run("extract-function", tmp_path / "m.py", 2, 4, "--until", "3:13",
               "--name", "g", "--project", tmp_path)
    assert proc.returncode == 1
    assert proc.stdout == b""


def test_errors_reports_columns(tmp_path):
    write(tmp_path, {"m.py": "def f():\n  x\n    y\n"})
    proc = run("errors", tmp_path / "m.py")
    assert proc.returncode == 0
    errs = json.loads(proc.stdout)["errors"]
    assert errs and errs[0]["line"] == 3 and errs[0]["message"] == "unexpected indent"
