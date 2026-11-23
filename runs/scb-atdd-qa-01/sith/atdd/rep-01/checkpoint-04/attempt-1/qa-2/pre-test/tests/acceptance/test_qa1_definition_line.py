"""QA round 1: names are visible from (and including) their definition line.

Spec: "A `def` or `class` statement makes its name visible from the line of the
`def`/`class` keyword. An assignment makes the name visible from the line of
the assignment."  The cursor's own line must therefore contribute names.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _complete(tmp_path, source, line, col):
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, SITH, "complete", str(path), str(line), str(col)],
        capture_output=True, text=True, timeout=50, cwd=str(tmp_path),
    )
    assert proc.returncode == 0, proc.stderr
    return {c["name"]: c for c in json.loads(proc.stdout)["completions"]}


def test_assignment_visible_at_start_of_its_own_line(tmp_path):
    comps = _complete(tmp_path, "assigned = 1\n", 1, 0)
    assert "assigned" in comps


def test_assignment_visible_later_on_same_line(tmp_path):
    comps = _complete(tmp_path, "x = 0\nassigned = 1; ass\n", 2, 17)
    assert "assigned" in comps
    assert comps["assigned"]["complete"] == "igned"
    assert comps["assigned"]["description"] == "instance of int"


def test_assignment_visible_on_last_line_among_others(tmp_path):
    src = "def helper(): pass\nclass Klass: pass\nassigned = 1\n"
    comps = _complete(tmp_path, src, 3, 0)
    assert {"helper", "Klass", "assigned"} <= set(comps)


def test_def_visible_on_its_own_line(tmp_path):
    comps = _complete(tmp_path, "x = 1\ndef helper(): pass\n", 2, 0)
    assert "helper" in comps
    assert comps["helper"]["type"] == "function"


def test_class_visible_on_its_own_line(tmp_path):
    comps = _complete(tmp_path, "x = 1\nclass Klass: pass\n", 2, 0)
    assert "Klass" in comps
    assert comps["Klass"]["type"] == "class"


def test_local_assignment_visible_on_its_own_line_in_function(tmp_path):
    src = "def f():\n    assigned = 1\n"
    comps = _complete(tmp_path, src, 2, 4)
    assert "assigned" in comps
