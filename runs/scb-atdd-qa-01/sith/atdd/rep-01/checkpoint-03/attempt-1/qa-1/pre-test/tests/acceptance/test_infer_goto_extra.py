"""Additional acceptance tests for infer/goto: None narrowing, defaults,
try/except unions and instance state assigned outside __init__."""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _run(tmp_path, cmd, source, line, col):
    path = tmp_path / "mod.py"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run([sys.executable, SITH, cmd, str(path), str(line), str(col)],
                          capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def _full_names(defs):
    return sorted(d["full_name"] for d in defs)


def test_is_none_narrowing_with_default(tmp_path):
    src = "def f(o=None):\n    if o is None:\n        o\n    return o\n"
    defs = _run(tmp_path, "infer", src, 3, 8)
    assert _full_names(defs) in (["builtins.None"], ["builtins.NoneType"])


def test_param_default_inferred(tmp_path):
    src = "def f(n=0):\n    return n\n"
    assert _full_names(_run(tmp_path, "infer", src, 2, 11)) == ["builtins.int"]


def test_try_except_union_and_goto(tmp_path):
    src = "try:\n    r = 1\nexcept ValueError:\n    r = 's'\nr\n"
    assert _full_names(_run(tmp_path, "infer", src, 5, 0)) == ["builtins.int", "builtins.str"]
    defs = _run(tmp_path, "goto", src, 5, 0)
    assert [(d["line"], d["column"]) for d in defs] == [(2, 4), (4, 4)]


def test_instance_attribute_assigned_in_other_method(tmp_path):
    src = ("class K:\n    def setup(self):\n        self.data = []\n\n"
           "k = K()\nk.data\n")
    assert _full_names(_run(tmp_path, "infer", src, 6, 3)) == ["builtins.list"]


def test_string_and_comment_are_not_names(tmp_path):
    path = tmp_path / "mod.py"
    path.write_text("s = 'word'  # other\n", encoding="utf-8")
    for col in (6, 15):
        proc = subprocess.run([sys.executable, SITH, "infer", str(path), "1", str(col)],
                              capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
        assert proc.returncode == 1
