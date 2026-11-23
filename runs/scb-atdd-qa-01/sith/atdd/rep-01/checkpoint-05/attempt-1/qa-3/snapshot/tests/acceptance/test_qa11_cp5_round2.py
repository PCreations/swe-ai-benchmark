"""QA round 2 (checkpoint 5).

1. ``extract variable inserts assignment and replaces expression`` and
   ``extract variable diff output is unified diff`` -- still
   ``error: selection is not a complete expression`` for a valid selection.
   Round 1 made both the exclusive and the inclusive end column work. Any
   other position is still rejected: ``--until`` on the first or a middle
   character of the last token, or a start column inside the first token.
   Jedi-style refactoring treats selection boundaries at token granularity:
   the token under the start position and the token under the ``--until``
   position are both part of the selection. Selections that really cut an
   expression in half must still be rejected (see
   test_cp5_refactor.test_extract_variable_partial_expression).

2. ``infer is not none narrowing excludes none: assert []`` (checkpoint 2
   regression) -- the only remaining reproduction found is narrowing the
   result of a standard-library function that returns ``str | None``
   (``os.getenv``, ``shutil.which``). These infer nothing today, so
   ``is not None`` narrowing returns an empty list.

3. ``circular import hides name not yet defined`` (checkpoint 3 regression)
   -- no failing variant could be found with the current code. Direct cycles,
   cycles entered through a third module, packages, relative imports, star
   imports, attribute access, Python 3.12 and different working directories
   all hide the name correctly (see test_qa4_round1, test_qa5_round2,
   test_qa9_cp4_round3). No new test is added for it.
"""
import json

from _cp4_helpers import make, run

SRC = ("def f(price, qty, tax):\n"
       "    total = price * qty + tax\n"
       "    return total\n")
EXPECTED = ("def f(price, qty, tax):\n"
            "    subtotal = price * qty\n"
            "    total = subtotal + tax\n"
            "    return total\n")
# "    total = price * qty + tax": price = cols 12..16, qty = cols 20..22.


def _extract(tmp_path, line, col, until, extra=()):
    make(tmp_path, {"m.py": SRC})
    return run(["extract-variable", tmp_path / "m.py", line, col, "--until",
                until, "--name", "subtotal"] + list(extra), tmp_path)


def test_extract_variable_until_on_first_char_of_last_token(tmp_path):
    proc = _extract(tmp_path, 2, 12, "2:20")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {"m.py": EXPECTED}


def test_extract_variable_until_inside_last_token(tmp_path):
    proc = _extract(tmp_path, 2, 12, "2:21")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {"m.py": EXPECTED}


def test_extract_variable_start_inside_first_token(tmp_path):
    proc = _extract(tmp_path, 2, 14, "2:23")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {"m.py": EXPECTED}


def test_extract_variable_until_on_first_char_of_last_token_diff(tmp_path):
    proc = _extract(tmp_path, 2, 12, "2:20", ["--diff"])
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    lines = proc.stdout.splitlines()
    assert any(l.startswith("---") for l in lines), proc.stdout
    assert any(l.startswith("+++") for l in lines), proc.stdout
    assert any(l.startswith("@@") for l in lines), proc.stdout
    assert "-    total = price * qty + tax" in lines, proc.stdout
    assert "+    subtotal = price * qty" in lines, proc.stdout
    assert "+    total = subtotal + tax" in lines, proc.stdout


def _infer_names(tmp_path, src, line, col):
    make(tmp_path, {"m.py": src})
    proc = run(["infer", tmp_path / "m.py", line, col], tmp_path)
    assert proc.returncode == 0, proc.stderr
    return [d["full_name"] for d in json.loads(proc.stdout)["definitions"]]


def test_is_not_none_narrowing_os_getenv(tmp_path):
    src = ("import os\n"
           "v = os.getenv('HOME')\n"
           "if v is not None:\n"
           "    v\n")
    assert _infer_names(tmp_path, src, 4, 4) == ["builtins.str"]


def test_is_not_none_narrowing_shutil_which(tmp_path):
    src = ("import shutil\n"
           "p = shutil.which('ls')\n"
           "if p is not None:\n"
           "    p\n")
    assert _infer_names(tmp_path, src, 4, 4) == ["builtins.str"]
