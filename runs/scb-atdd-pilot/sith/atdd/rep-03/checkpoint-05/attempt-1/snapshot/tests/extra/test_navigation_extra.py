"""Additional checks for infer/goto beyond the acceptance suite."""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
CUR = "<|>"


def run(tmp_path, cmd, source):
    idx = source.index(CUR)
    before = source[:idx]
    line, col = before.count("\n") + 1, len(before.split("\n")[-1])
    p = tmp_path / "mod.py"
    p.write_text(source.replace(CUR, ""), encoding="utf-8")
    proc = subprocess.run([sys.executable, SITH, cmd, str(p), str(line), str(col)],
                          capture_output=True, cwd=ROOT, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions" if cmd != "complete" else "completions"]


def full_names(defs):
    return [d["full_name"] for d in defs]


def test_same_line_statements(tmp_path):
    assert full_names(run(tmp_path, "infer", "x = 1; x += 2.0\nprint(" + CUR + "x)\n")) \
        == ["builtins.float"]


def test_later_reassignment_hides_earlier(tmp_path):
    assert full_names(run(tmp_path, "infer", "x = 1\nx = 'a'\n" + CUR + "x\n")) \
        == ["builtins.str"]


def test_else_branch_negative_narrowing(tmp_path):
    src = ("class A:\n    pass\n\nimport sys\nv = None\nif sys.argv:\n    v = A()\n"
           "if v is None:\n    pass\nelse:\n    print(" + CUR + "v)\n")
    assert full_names(run(tmp_path, "infer", src)) == ["mod.A"]


def test_annotated_param_and_property(tmp_path):
    src = ("class A:\n    @property\n    def size(self):\n        return 3\n\n"
           "def f(a: A):\n    return a.siz" + CUR + "e\n")
    assert full_names(run(tmp_path, "infer", src)) == ["builtins.int"]


def test_goto_comprehension_variable(tmp_path):
    defs = run(tmp_path, "goto", "data = [k * 2 for k in range(3) if " + CUR + "k]\n")
    assert [(d["line"], d["column"]) for d in defs] == [(1, 18)]


def test_goto_attribute_instance_variable(tmp_path):
    src = "class A:\n    def __init__(self):\n        self.total = 0\n\nA()." + CUR + "total\n"
    defs = run(tmp_path, "goto", src)
    assert [(d["full_name"], d["line"], d["column"]) for d in defs] == [("mod.A.total", 3, 13)]


def test_complete_annotated_param(tmp_path):
    src = "class A:\n    def go(self):\n        pass\n\ndef f(a: A):\n    a." + CUR + "\n"
    assert "go" in [c["name"] for c in run(tmp_path, "complete", src)]
