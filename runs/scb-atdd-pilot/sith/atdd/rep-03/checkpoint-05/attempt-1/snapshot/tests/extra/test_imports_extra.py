"""Extra regression tests for cross-file import resolution."""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def sith(*args):
    p = subprocess.run([sys.executable, os.path.join(ROOT, "sith.py"), *map(str, args)],
                       capture_output=True, cwd=ROOT, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def write(root, files):
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")


def test_mutual_star_imports_terminate(tmp_path):
    write(tmp_path, {"a.py": "from b import *\nAX = 1\n",
                     "b.py": "from a import *\nBX = 1\n",
                     "main.py": "from a import *\nprint(BX)\n"})
    defs = sith("infer", tmp_path / "main.py", 2, 7)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_relative_from_dot_import_completion(tmp_path):
    write(tmp_path, {"p/__init__.py": "x = 1\n", "p/q.py": "y = 1\n",
                     "p/m.py": "from . import \n"})
    comps = sith("complete", tmp_path / "p/m.py", 1, 14, "--project", tmp_path)["completions"]
    names = [c["name"] for c in comps]
    assert "q" in names and "x" in names


def test_follow_imports_on_import_statement_itself(tmp_path):
    write(tmp_path, {"p/__init__.py": "", "p/q.py": "y = 1\n",
                     "main.py": "from p import q\n"})
    defs = sith("goto", tmp_path / "main.py", 1, 14, "--follow-imports")["definitions"]
    assert [(d["type"], d["module_path"]) for d in defs] == [("module", "p/q.py")]


def test_third_party_not_resolved(tmp_path):
    # only project modules and the stdlib are resolvable
    write(tmp_path, {"main.py": "import pytest\npytest\n"})
    assert sith("infer", tmp_path / "main.py", 2, 0)["definitions"] == []
