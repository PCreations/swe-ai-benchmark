"""QA round 3 (checkpoint 3) regressions.

``infer is not none narrowing excludes none: assert []`` -- the non-None
possibility comes from the return type of a builtin method that returns
``Optional[V]`` (``dict.get``). Narrowing with ``is not None`` must drop None
and keep the value type; currently the result is empty (even before narrowing
``dict.get`` is not inferred at all).

The other QA failure (``circular import hides name not yet defined``) could not
be reproduced with any new scenario: all two- and three-module cycles, package
relative cycles, star-import cycles and import-site inference already return
the expected empty result (see test_qa4_round1 / test_qa5_round2). One more
cycle scenario is still added below as a regression guard.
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


def test_is_not_none_dict_get_on_literal_dict(tmp_path):
    src = ("d = {'a': 1}\n"
           "x = d.get('a')\n"
           "if x is not None:\n"
           "    x\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 4, 4)) == ["builtins.int"]


def test_is_not_none_dict_get_on_annotated_dict(tmp_path):
    src = ("d: dict[str, int] = {}\n"
           "x = d.get('a')\n"
           "if x is not None:\n"
           "    x\n")
    assert _names(_infer(tmp_path, {"m.py": src}, "m.py", 4, 4)) == ["builtins.int"]


def test_circular_hidden_name_reassigned_after_cycle(tmp_path):
    # Only the binding made before the circular import is visible from b.
    files = {
        "a.py": "x = 'early'\nfrom b import y\nx = 1\n",
        "b.py": "from a import x\ny = 2\nx\n",
    }
    assert _names(_infer(tmp_path, files, "b.py", 3, 0)) == ["builtins.str"]


# ---------------------------------------------------------------------------
# Circular imports found during the fix phase: names leaked as builtins.int
# ---------------------------------------------------------------------------

PKG_CYCLE = {
    "pkg/__init__.py": "from pkg.a import z\nx = 1\n",
    "pkg/a.py": "from pkg import x\nz = x\n",
}


def test_circular_hidden_via_package_init_absolute(tmp_path):
    # `from pkg.a import z` first runs pkg/__init__, which imports pkg.a while
    # x is not yet defined in pkg.
    files = dict(PKG_CYCLE, **{"main.py": "from pkg.a import z\nz\n"})
    assert _infer(tmp_path, files, "main.py", 2, 0) == []


def test_circular_hidden_via_package_init_relative(tmp_path):
    files = {
        "pkg/__init__.py": "from .a import z\nx = 1\n",
        "pkg/a.py": "from . import x\nz = x\n",
        "main.py": "from pkg.a import z\nz\n",
    }
    assert _infer(tmp_path, files, "main.py", 2, 0) == []


def test_circular_star_import_hidden_when_partner_loaded_first(tmp_path):
    # main imports a first: a -> b -> `from a import *` sees an empty a.
    files = {
        "a.py": "from b import *\nx = 1\n",
        "b.py": "from a import *\n",
        "main.py": "import a\nfrom b import *\nx\n",
    }
    assert _infer(tmp_path, files, "main.py", 3, 0) == []


def test_circular_star_import_visible_when_entered_from_other_side(tmp_path):
    # main imports b first: b -> a (defines x) -> b re-exports x.
    files = {
        "a.py": "from b import *\nx = 1\n",
        "b.py": "from a import *\n",
        "main.py": "from b import *\nx\n",
    }
    assert _names(_infer(tmp_path, files, "main.py", 2, 0)) == ["builtins.int"]
