"""QA round 3 (checkpoint 5).

1. ``extract variable inserts assignment and replaces expression`` and
   ``extract variable diff output is unified diff`` -- still
   ``error: selection is not a complete expression`` for a valid selection.
   Remaining reproductions:
   * the selection is the trailing operands of a flat operator chain
     (``price + qty + tax`` selecting ``qty + tax``, ``a and b and c``
     selecting ``b and c``). Python's AST nests these as ``(a + b) + c``, so
     no single AST node matches, but they are complete expressions at token
     level (parso/Jedi model them as one flat node and extract them);
   * ``--until`` is the end-of-file position (line after the last line,
     column 0), which editors produce when selecting up to the end of the
     last line. It is rejected with ``line out of range``.
   Selections that cut an expression in half are still rejected
   (test_cp5_refactor.test_extract_variable_partial_expression).

2. ``infer is not none narrowing excludes none: assert []`` (checkpoint 2
   regression) -- reproduced: a module-level ``x: int | None = None`` read
   inside a function under ``if x is not None`` infers only ``None`` (the
   annotation is ignored), so narrowing excludes None and leaves nothing
   of the declared type. Same root cause with ``Optional[int]``. A closure
   over an ``int | None`` parameter does not narrow at all.

3. ``circular import hides name not yet defined`` (checkpoint 3 regression)
   -- no failing variant found locally (Python 3.9; QA uses 3.12). Probed
   additionally: try/if-wrapped imports, aliases, class bodies, function
   bodies, package ``__init__`` cycles, cursor on the import statement.
   All hide the name. No new test is added.
"""
import json

from _cp4_helpers import make, run


def _extract(tmp_path, src, line, col, until, name="v", extra=()):
    make(tmp_path, {"m.py": src})
    return run(["extract-variable", tmp_path / "m.py", line, col, "--until",
                until, "--name", name] + list(extra), tmp_path)


SUM_SRC = ("def f(price, qty, tax):\n"
           "    total = price + qty + tax\n"
           "    return total\n")
# "    total = price + qty + tax": qty = cols 20..22, tax = cols 26..28.


def test_extract_variable_trailing_operands_of_flat_chain(tmp_path):
    proc = _extract(tmp_path, SUM_SRC, 2, 20, "2:29", name="extra")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {"m.py": (
        "def f(price, qty, tax):\n"
        "    extra = qty + tax\n"
        "    total = price + extra\n"
        "    return total\n")}


def test_extract_variable_trailing_operands_of_flat_chain_diff(tmp_path):
    proc = _extract(tmp_path, SUM_SRC, 2, 20, "2:29", name="extra",
                    extra=["--diff"])
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    lines = proc.stdout.splitlines()
    assert any(l.startswith("---") for l in lines), proc.stdout
    assert any(l.startswith("+++") for l in lines), proc.stdout
    assert any(l.startswith("@@") for l in lines), proc.stdout
    assert "-    total = price + qty + tax" in lines, proc.stdout
    assert "+    extra = qty + tax" in lines, proc.stdout
    assert "+    total = price + extra" in lines, proc.stdout


def test_extract_variable_trailing_operands_of_bool_chain(tmp_path):
    proc = _extract(tmp_path, "x = a and b and c\n", 1, 10, "1:17")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {
        "m.py": "v = b and c\nx = a and v\n"}


def test_extract_variable_until_end_of_file_position(tmp_path):
    proc = _extract(tmp_path, "a = 1\nb = a + 2\n", 2, 4, "3:0")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {
        "m.py": "a = 1\nv = a + 2\nb = v\n"}


def _infer_names(tmp_path, src, line, col):
    make(tmp_path, {"m.py": src})
    proc = run(["infer", tmp_path / "m.py", line, col], tmp_path)
    assert proc.returncode == 0, proc.stderr
    return [d["full_name"] for d in json.loads(proc.stdout)["definitions"]]


def test_is_not_none_annotated_global_read_in_function(tmp_path):
    src = ("x: int | None = None\n"
           "def f():\n"
           "    if x is not None:\n"
           "        x\n")
    assert _infer_names(tmp_path, src, 4, 8) == ["builtins.int"]


def test_is_not_none_optional_annotated_global_read_in_function(tmp_path):
    src = ("from typing import Optional\n"
           "x: Optional[int] = None\n"
           "def f():\n"
           "    if x is not None:\n"
           "        x\n")
    assert _infer_names(tmp_path, src, 5, 8) == ["builtins.int"]


def test_is_not_none_closure_over_optional_param(tmp_path):
    src = ("def f(x: int | None = None):\n"
           "    def g():\n"
           "        if x is not None:\n"
           "            x\n")
    assert _infer_names(tmp_path, src, 4, 12) == ["builtins.int"]
