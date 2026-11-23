"""QA round 2 (checkpoint 3) regressions.

1. ``circular import hides name not yet defined`` -- QA observed
   ``[builtins.int] == []``. The direct two-module cycle (covered by
   test_qa4_round1) now works, but a hidden name still leaks when the cycle is
   entered from a third module: ``main`` imports ``a``; ``a`` (mid-import)
   imports ``b``; ``b`` reads ``x`` from the partially-initialised ``a`` before
   ``a`` defines it. ``b.y = x`` therefore has no visible value, and anything
   ``main`` obtains through it must be empty (spec, Error Handling: "Names not
   yet defined at the point of circular import are simply not visible").

2. ``infer is not none narrowing excludes none: assert []`` -- a function whose
   return annotation is ``Optional[X]`` but whose body is a stub (``pass`` /
   ``...``) currently infers only the implicit ``None`` and ignores the
   annotation, so ``is not None`` narrowing returns an empty list. The declared
   ``X`` must survive narrowing. The same happens for the element type of
   ``List[Optional[X]]``.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _infer(tmp_path, files, target, line, col):
    for name, src in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, SITH, "infer", str(tmp_path / target), str(line), str(col)],
        capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def _names(defs):
    return [d["full_name"] for d in defs]


# ---------------------------------------------------------------------------
# Circular imports entered through a third module
# ---------------------------------------------------------------------------

CYCLE = {
    "a.py": "from b import y\nx = 1\n",
    "b.py": "from a import x\ny = x\n",
}


def test_circular_hidden_name_via_from_import_in_entry_module(tmp_path):
    files = dict(CYCLE, **{"main.py": "from a import y\ny\n"})
    assert _infer(tmp_path, files, "main.py", 2, 0) == []


def test_circular_hidden_name_via_module_attribute_in_entry_module(tmp_path):
    files = dict(CYCLE, **{"main.py": "import a\na.y\n"})
    assert _infer(tmp_path, files, "main.py", 2, 2) == []


def test_circular_visible_when_cycle_entered_from_other_side(tmp_path):
    # main imports b first: b -> a -> b(partial); a defines x before b reads it.
    files = dict(CYCLE, **{"main.py": "from b import y\ny\n"})
    assert _names(_infer(tmp_path, files, "main.py", 2, 0)) == ["builtins.int"]


# ---------------------------------------------------------------------------
# `is not None` narrowing with Optional return annotations on stub bodies
# ---------------------------------------------------------------------------


def test_is_not_none_optional_return_pass_body(tmp_path):
    src = ("from typing import Optional\n"
           "def g() -> Optional[int]:\n"
           "    pass\n"
           "r = g()\n"
           "if r is not None:\n"
           "    r\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 6, 4)) == ["builtins.int"]


def test_is_not_none_optional_return_ellipsis_body(tmp_path):
    src = ("from typing import Optional\n"
           "def g() -> Optional[int]:\n"
           "    ...\n"
           "r = g()\n"
           "if r is not None:\n"
           "    r\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 6, 4)) == ["builtins.int"]


def test_is_not_none_optional_return_class_pass_body(tmp_path):
    src = ("from typing import Optional\n"
           "class Item:\n"
           "    pass\n"
           "def g() -> Optional[Item]:\n"
           "    pass\n"
           "r = g()\n"
           "if r is not None:\n"
           "    r\n")
    defs = _infer(tmp_path, {"m.py": src}, "m.py", 8, 4)
    assert _names(defs) == ["m.Item"]
    assert defs[0]["type"] == "instance"


def test_is_not_none_optional_return_cross_file_pass_body(tmp_path):
    files = {
        "n.py": "from typing import Optional\ndef g() -> Optional[int]:\n    pass\n",
        "m.py": "from n import g\nr = g()\nif r is not None:\n    r\n",
    }
    assert _names(_infer(tmp_path, files, "m.py", 4, 4)) == ["builtins.int"]


def test_is_not_none_list_of_optional_param_loop(tmp_path):
    src = ("from typing import List, Optional\n"
           "def f(xs: List[Optional[int]]):\n"
           "    for x in xs:\n"
           "        if x is not None:\n"
           "            x\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 5, 12)) == ["builtins.int"]
