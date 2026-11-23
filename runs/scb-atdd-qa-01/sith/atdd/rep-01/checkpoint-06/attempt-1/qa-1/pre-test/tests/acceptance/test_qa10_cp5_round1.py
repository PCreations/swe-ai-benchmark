"""QA round 1 (checkpoint 5).

1. ``extract variable inserts assignment and replaces expression`` and
   ``extract variable diff output is unified diff`` -- QA got
   ``error: selection is not a complete expression`` for a valid selection.
   Reproduced: when ``--until`` names the *last character* of the expression
   (inclusive end column) and that last token is a single character preceded
   by a space (``a * b``, ``1 + 2``), the selection is rejected. The
   implementation strips trailing whitespace before retrying with the
   inclusive end, so the retry never covers the final token. Both the
   exclusive and the inclusive end column must be accepted.

2. ``infer is not none narrowing excludes none: assert []`` and
   ``circular import hides name not yet defined`` (earlier checkpoint
   regressions) -- no new failing scenario with an empty result could be
   found (see test_qa1..test_qa6 for the guarded scenarios). One more
   ``is not None`` form that does not narrow today is added: the walrus
   condition ``if (y := g()) is not None``.
"""
import json
import subprocess
import sys

from _cp4_helpers import make, run, locate


def _extract(tmp_path, src, line, col, until, extra=()):
    make(tmp_path, {"m.py": src})
    m = tmp_path / "m.py"
    return run(["extract-variable", m, line, col, "--until", until,
                "--name", "v"] + list(extra), tmp_path), m


def test_extract_variable_inclusive_end_single_char_token(tmp_path):
    src = "def f(a, b, c):\n    return a * b + c\n"
    start = 11  # "a" in "    return a * b + c"
    proc, _ = _extract(tmp_path, src, 2, start, "2:%d" % (start + 4))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {"m.py": (
        "def f(a, b, c):\n    v = a * b\n    return v + c\n")}


def test_extract_variable_inclusive_end_module_level(tmp_path):
    proc, _ = _extract(tmp_path, "x = 1 + 2\n", 1, 4, "1:8")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {"m.py": "v = 1 + 2\nx = v\n"}


def test_extract_variable_inclusive_end_diff(tmp_path):
    proc, _ = _extract(tmp_path, "x = 1 + 2\n", 1, 4, "1:8", ["--diff"])
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    lines = proc.stdout.splitlines()
    assert any(l.startswith("---") for l in lines), proc.stdout
    assert any(l.startswith("+++") for l in lines), proc.stdout
    assert any(l.startswith("@@") for l in lines), proc.stdout
    assert "-x = 1 + 2" in lines, proc.stdout
    assert "+v = 1 + 2" in lines, proc.stdout
    assert "+x = v" in lines, proc.stdout


def test_extract_variable_exclusive_end_still_works(tmp_path):
    proc, _ = _extract(tmp_path, "x = 1 + 2\n", 1, 4, "1:9")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["changed_files"] == {
        "m.py": "v = 1 + 2\nx = v\n"}


def test_is_not_none_walrus_condition(tmp_path):
    src = ("def g(flag):\n"
           "    if flag:\n"
           "        return None\n"
           "    return 1\n"
           "if (y := g(0)) is not None:\n"
           "    y\n")
    make(tmp_path, {"m.py": src})
    proc = run(["infer", tmp_path / "m.py", 6, 4], tmp_path)
    assert proc.returncode == 0, proc.stderr
    names = [d["full_name"] for d in json.loads(proc.stdout)["definitions"]]
    assert names == ["builtins.int"]
