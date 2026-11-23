"""QA round 1 (checkpoint 3) regressions.

1. ``circular import hides name not yet defined`` -- QA observed
   ``[builtins.int] == []``: a name that the circularly-imported module only
   defines *after* its own import of the current module must not be visible
   (spec, Error Handling: "Names not yet defined at the point of circular
   import are simply not visible").

2. ``infer is not none narrowing excludes none: assert []`` -- `is not None`
   narrowing returned an empty list. The scenarios already covered by
   test_qa2/test_qa3 pass; the remaining reproducible empty results are when the
   non-None possibility comes from iterating/indexing a container stored in a
   variable, or from an aliased ``Optional`` annotation.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _infer(tmp_path, files, target, line, col):
    for name, src in files.items():
        (tmp_path / name).write_text(src, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, SITH, "infer", str(tmp_path / target), str(line), str(col)],
        capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def _names(defs):
    return [d["full_name"] for d in defs]


# ---------------------------------------------------------------------------
# Circular imports
# ---------------------------------------------------------------------------


def test_circular_import_hides_name_defined_after_cycle(tmp_path):
    files = {
        "a.py": "from b import y\nx = 1\n",
        "b.py": "from a import x\ny = 2\nx\n",
    }
    # a.py is mid-import (stopped at `from b import y`) when b reads x.
    assert _infer(tmp_path, files, "b.py", 3, 0) == []


def test_circular_import_hides_name_entry_via_third_module(tmp_path):
    files = {
        "main.py": "import a\n",
        "a.py": "from b import y\nlate = 1\n",
        "b.py": "from a import late\ny = 2\nlate\n",
    }
    assert _infer(tmp_path, files, "b.py", 3, 0) == []


def test_circular_import_keeps_name_defined_before_cycle(tmp_path):
    files = {
        "a.py": "early = 1\nfrom b import y\nlate = 'x'\n",
        "b.py": "from a import early, late\ny = 2\nearly\nlate\n",
    }
    assert _names(_infer(tmp_path, files, "b.py", 3, 0)) == ["builtins.int"]
    assert _infer(tmp_path, files, "b.py", 4, 0) == []


# ---------------------------------------------------------------------------
# `is not None` narrowing
# ---------------------------------------------------------------------------


def test_is_not_none_loop_over_list_variable(tmp_path):
    src = ("items = [1, None]\n"
           "for v in items:\n"
           "    if v is not None:\n"
           "        v\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 4, 8)) == ["builtins.int"]


def test_is_not_none_loop_over_tuple_variable(tmp_path):
    src = ("items = (1, None)\n"
           "for v in items:\n"
           "    if v is not None:\n"
           "        v\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 4, 8)) == ["builtins.int"]


def test_is_not_none_list_variable_subscript(tmp_path):
    src = ("items = [1, None]\n"
           "v = items[0]\n"
           "if v is not None:\n"
           "    v\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 4, 4)) == ["builtins.int"]


def test_is_not_none_aliased_optional_annotation(tmp_path):
    src = ("from typing import Optional as Opt\n"
           "def f(x: Opt[int]):\n"
           "    if x is not None:\n"
           "        x\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 4, 8)) == ["builtins.int"]
