"""QA round 1: None inference naming and `is not None` narrowing.

The spec says builtin types use full_name ``builtins.<name>``; for None the
name reported must be ``None`` (QA: ``assert 'None' in {'NoneType'}``).
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _infer(tmp_path, source, line, col):
    path = tmp_path / "mod.py"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run([sys.executable, SITH, "infer", str(path), str(line), str(col)],
                          capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def _names(defs):
    return {d["name"] for d in defs}


def _assert_only_none(defs):
    assert len(defs) == 1, defs
    d = defs[0]
    assert d["name"] == "None"
    assert d["full_name"] == "builtins.None"
    assert d["type"] == "instance"
    assert d["module_path"] == ""
    assert (d["line"], d["column"]) == (0, 0)


def test_implicit_none_for_no_return(tmp_path):
    src = "def f():\n    pass\n\nx = f()\nx\n"
    _assert_only_none(_infer(tmp_path, src, 5, 0))


def test_bare_return_yields_none(tmp_path):
    src = "def g(a):\n    if a:\n        return\n    print(a)\n\nx = g(1)\nx\n"
    _assert_only_none(_infer(tmp_path, src, 7, 0))


def test_none_literal_assignment(tmp_path):
    _assert_only_none(_infer(tmp_path, "x = None\nx\n", 2, 0))


def test_none_narrowing_in_if_branch(tmp_path):
    src = "def f(o=None):\n    if o is None:\n        o\n"
    _assert_only_none(_infer(tmp_path, src, 3, 8))


def test_none_in_union_is_named_none(tmp_path):
    src = ("def f(flag):\n    if flag:\n        return 1\n    return None\n\n"
           "v = f(1)\nv\n")
    assert _names(_infer(tmp_path, src, 7, 0)) == {"int", "None"}


def test_is_not_none_with_optional_annotation(tmp_path):
    src = ("from typing import Optional\n\n"
           "def f(x: Optional[str] = None):\n"
           "    if x is not None:\n"
           "        x\n")
    defs = _infer(tmp_path, src, 5, 8)
    assert defs, "narrowed Optional[str] must still resolve to str"
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_is_not_none_with_pep604_annotation(tmp_path):
    src = ("def f(x: int | None = None):\n"
           "    if x is not None:\n"
           "        x\n")
    defs = _infer(tmp_path, src, 3, 8)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_is_not_none_on_instance_attribute(tmp_path):
    src = ("class A:\n"
           "    def __init__(self):\n"
           "        self.v = None\n"
           "    def set(self):\n"
           "        self.v = 3\n\n"
           "a = A()\n"
           "if a.v is not None:\n"
           "    a.v\n")
    defs = _infer(tmp_path, src, 9, 6)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_is_not_none_with_loop_reassignment(tmp_path):
    src = ("x = None\n"
           "for i in range(3):\n"
           "    x = i\n"
           "if x is not None:\n"
           "    x\n")
    defs = _infer(tmp_path, src, 5, 4)
    assert defs, "narrowing must keep the non-None possibilities"
    assert "None" not in _names(defs) and "NoneType" not in _names(defs)
    assert [d["full_name"] for d in defs] == ["builtins.int"]
