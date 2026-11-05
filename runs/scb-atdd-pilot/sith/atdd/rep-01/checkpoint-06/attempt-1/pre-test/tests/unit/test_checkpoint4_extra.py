"""Extra tests for checkpoint 4 edge cases (signatures, references, stubs)."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SITH = os.path.join(ROOT, "sith.py")


def run(*args):
    p = subprocess.run([sys.executable, SITH, *map(str, args)], capture_output=True, cwd=ROOT)
    assert p.returncode == 0, p.stderr
    (value,) = json.loads(p.stdout).values()
    return value


def test_signature_unclosed_multiline_call(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("def f(a, b, *, c=1):\n    pass\nf(1,\n  ")
    (s,) = run("signatures", f, 4, 2)
    assert s["params"] == ["a", "b", "c=1"]
    assert s["index"] == 1


def test_signature_ignores_commas_in_strings_and_nested(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("def f(a, b, c):\n    pass\nf('x,y', [1, 2], )\n")
    (s,) = run("signatures", f, 3, 17)
    assert s["index"] == 2


def test_signature_not_on_def_line(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("def f(a, b):\n    pass\n")
    assert run("signatures", f, 1, 6) == []


def test_references_self_attribute(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("class A:\n    def __init__(self):\n        self.v = 1\n"
                 "    def g(self):\n        return self.v\nprint(A().v)\n")
    refs = run("references", f, 6, 10)
    assert [(r["line"], r["column"], r["is_definition"]) for r in refs] == [
        (3, 13, True), (5, 20, False), (6, 10, False)]


def test_stub_only_module_attribute_via_module_import(tmp_path):
    (tmp_path / "mod.py").write_text("def a():\n    pass\n")
    (tmp_path / "mod.pyi").write_text("def b(x: int) -> str: ...\n")
    f = tmp_path / "main.py"
    f.write_text("import mod\nmod.b(1).upper\n")
    (d,) = run("infer", f, 2, 10, "--project", tmp_path)
    assert d["full_name"] == "builtins.str.upper"
