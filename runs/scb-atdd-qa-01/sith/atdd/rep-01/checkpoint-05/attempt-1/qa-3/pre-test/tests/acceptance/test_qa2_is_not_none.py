"""QA round 2: `is not None` narrowing must exclude None but keep the other
resolvable possibilities (QA failure: ``infer is not none narrowing excludes
none: assert []`` -- the narrowed result came back empty).

Each scenario below has a non-None type reachable through static propagation
(annotations, call sites, constructor arguments, attribute assignments), so
narrowing with ``is not None`` must leave exactly that type.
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


def _full_names(defs):
    return [d["full_name"] for d in defs]


def test_module_level_optional_annotation(tmp_path):
    src = ("from typing import Optional\n"
           "x: Optional[int] = None\n"
           "if x is not None:\n"
           "    x\n")
    assert _full_names(_infer(tmp_path, src, 4, 4)) == ["builtins.int"]


def test_param_default_none_with_call_site(tmp_path):
    src = ("def f(x=None):\n"
           "    if x is not None:\n"
           "        x\n"
           "\n"
           "f(5)\n")
    assert _full_names(_infer(tmp_path, src, 3, 8)) == ["builtins.int"]


def test_attribute_from_constructor_argument(tmp_path):
    src = ("class C:\n"
           "    def __init__(self, v=None):\n"
           "        self.v = v\n"
           "\n"
           "c = C(3)\n"
           "if c.v is not None:\n"
           "    c.v\n")
    assert _full_names(_infer(tmp_path, src, 7, 6)) == ["builtins.int"]


def test_attribute_assigned_outside_class(tmp_path):
    src = ("class Node:\n"
           "    def __init__(self):\n"
           "        self.next = None\n"
           "\n"
           "n = Node()\n"
           "n.next = Node()\n"
           "if n.next is not None:\n"
           "    n.next\n")
    defs = _infer(tmp_path, src, 8, 6)
    assert _full_names(defs) == ["mod.Node"]
    assert defs[0]["type"] == "instance"


def test_reversed_none_is_not_comparison(tmp_path):
    src = ("def f(x: int | None):\n"
           "    if None is not x:\n"
           "        x\n")
    assert _full_names(_infer(tmp_path, src, 3, 8)) == ["builtins.int"]
