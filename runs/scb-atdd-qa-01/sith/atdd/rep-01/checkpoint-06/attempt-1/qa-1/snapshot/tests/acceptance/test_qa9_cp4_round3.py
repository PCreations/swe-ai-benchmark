"""QA round 3 for checkpoint 4 (regressions from checkpoints 2 and 3).

1. ``circular import hides name not yet defined`` -- QA observed
   ``[builtins.int] == []``. Every cycle shape is already handled when the
   analyzed file and the project root are spelled with the same path. The leak
   reproduces when the same project directory is reached through two different
   spellings (a symlinked directory, as e.g. macOS ``/var`` -> ``/private/var``
   temporary directories): the analyzed file is then not recognised as the
   module being imported circularly, and the name defined *after* the cycle
   becomes visible.

2. ``infer is not none narrowing excludes none: assert []`` -- narrowing still
   returns an empty list when the narrowed value is a comprehension variable
   (``[x for x in xs if x is not None]``), an element obtained by indexing an
   annotated ``List[Optional[X]]``, or the value of ``Dict[K, Optional[V]]``
   iterated through ``.items()``. The non-None type must survive narrowing.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _write(base, files):
    for name, src in files.items():
        p = base / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")


def _run_infer(args, cwd):
    proc = subprocess.run([sys.executable, SITH, "infer", *map(str, args)],
                          capture_output=True, text=True, timeout=50, cwd=str(cwd))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def _names(defs):
    return [d["full_name"] for d in defs]


# ---------------------------------------------------------------------------
# Circular imports with the project reached through a symlinked path
# ---------------------------------------------------------------------------

CYCLE = {
    "a.py": "from b import y\nx = 1\n",
    "b.py": "from a import x\ny = 2\nx\n",
}


def _symlinked_project(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    _write(real, CYCLE)
    link = tmp_path / "link"
    os.symlink(str(real), str(link), target_is_directory=True)
    return real, link


def test_circular_hidden_file_via_symlink_project_real(tmp_path):
    real, link = _symlinked_project(tmp_path)
    defs = _run_infer([link / "b.py", 3, 0, "--project", real], cwd=tmp_path)
    assert defs == []


def test_circular_hidden_file_real_project_via_symlink(tmp_path):
    real, link = _symlinked_project(tmp_path)
    defs = _run_infer([real / "b.py", 3, 0, "--project", link], cwd=tmp_path)
    assert defs == []


def test_circular_hidden_relative_file_via_symlink(tmp_path):
    real, link = _symlinked_project(tmp_path)
    defs = _run_infer(["link/b.py", 3, 0, "--project", "real"], cwd=tmp_path)
    assert defs == []


def test_circular_visible_name_still_visible_via_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    _write(real, {
        "a.py": "x = 1\nfrom b import y\n",
        "b.py": "from a import x\ny = 2\nx\n",
    })
    link = tmp_path / "link"
    os.symlink(str(real), str(link), target_is_directory=True)
    defs = _run_infer([link / "b.py", 3, 0, "--project", real], cwd=tmp_path)
    assert _names(defs) == ["builtins.int"]


# ---------------------------------------------------------------------------
# `is not None` narrowing: comprehensions, indexing, dict values
# ---------------------------------------------------------------------------


def _infer_src(tmp_path, src, line, col):
    _write(tmp_path, {"m.py": src})
    return _run_infer([tmp_path / "m.py", line, col], cwd=tmp_path)


def test_is_not_none_in_list_comprehension_over_variable(tmp_path):
    src = ("xs = [1, None]\n"
           "ys = [x for x in xs if x is not None]\n")
    assert _names(_infer_src(tmp_path, src, 2, 6)) == ["builtins.int"]


def test_is_not_none_in_list_comprehension_over_literal(tmp_path):
    src = "ys = [x for x in [1, None] if x is not None]\n"
    assert _names(_infer_src(tmp_path, src, 1, 6)) == ["builtins.int"]


def test_is_not_none_in_comprehension_over_annotated_param(tmp_path):
    src = ("from typing import List, Optional\n"
           "def f(xs: List[Optional[int]]):\n"
           "    return [x for x in xs if x is not None]\n")
    assert _names(_infer_src(tmp_path, src, 3, 12)) == ["builtins.int"]


def test_is_not_none_indexed_optional_list_element(tmp_path):
    src = ("from typing import List, Optional\n"
           "def f(xs: List[Optional[int]]):\n"
           "    x = xs[0]\n"
           "    if x is not None:\n"
           "        x\n")
    assert _names(_infer_src(tmp_path, src, 5, 8)) == ["builtins.int"]


def test_is_not_none_optional_dict_value_from_items(tmp_path):
    src = ("from typing import Dict, Optional\n"
           "def f(d: Dict[str, Optional[int]]):\n"
           "    for k, v in d.items():\n"
           "        if v is not None:\n"
           "            v\n")
    assert _names(_infer_src(tmp_path, src, 5, 12)) == ["builtins.int"]
