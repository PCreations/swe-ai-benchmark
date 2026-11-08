"""Additional checks for checkpoint 5 refactorings."""

import json

from conftest import run_sith


def write(root, files):
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")


def test_rename_submodule_updates_relative_and_attribute_imports(tmp_path):
    write(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "def f():\n    return 1\n",
        "pkg/rel.py": "from . import mod\nfrom .mod import f\n",
        "main.py": "import pkg.mod\n\npkg.mod.f()\n",
    })
    proc = run_sith("rename", tmp_path / "main.py", 1, 11, "--new-name", "core",
                    "--project", tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["renames"] == {"pkg/mod.py": "pkg/core.py"}
    assert data["changed_files"] == {
        "main.py": "import pkg.core\n\npkg.core.f()\n",
        "pkg/rel.py": "from . import core\nfrom .core import f\n",
    }


def test_inline_parenthesizes_unary_and_attribute_contexts(tmp_path):
    write(tmp_path, {"m.py": "x = a + b\nz = -x\nw = x.real\n"})
    proc = run_sith("inline", tmp_path / "m.py", 1, 0, "--project", tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["changed_files"] == {
        "m.py": "z = -(a + b)\nw = (a + b).real\n"
    }


def test_extract_function_from_method_goes_before_class(tmp_path):
    src = ("class K:\n    def m(self, a):\n        b = a * 2\n"
           "        c = b + 1\n        return c\n")
    write(tmp_path, {"k.py": src})
    proc = run_sith("extract-function", tmp_path / "k.py", 3, 0, "--until", "4:17",
                    "--name", "helper", "--project", tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["changed_files"]["k.py"] == (
        "def helper(a):\n    b = a * 2\n    c = b + 1\n    return c\n\n\n"
        "class K:\n    def m(self, a):\n        c = helper(a)\n        return c\n"
    )
