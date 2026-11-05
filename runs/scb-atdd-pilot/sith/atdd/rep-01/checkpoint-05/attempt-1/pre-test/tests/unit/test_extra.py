import json
import os
import subprocess
import sys

SITH = os.path.join(os.path.dirname(__file__), "..", "..", "sith.py")


def run(tmp_path, src, line, col):
    p = tmp_path / "m.py"
    p.write_text(src, encoding="utf-8")
    out = subprocess.run([sys.executable, SITH, "complete", str(p), str(line), str(col)],
                         capture_output=True, check=True).stdout
    return [c["name"] for c in json.loads(out)["completions"]]


def test_self_attribute_in_method(tmp_path):
    src = "class A:\n    def __init__(self):\n        self.xx = 1\n    def m(self):\n        self.x\n"
    assert run(tmp_path, src, 5, 14) == ["xx"]


def test_for_loop_target_visible_in_blank_indented_line(tmp_path):
    src = "for item in range(3):\n    \n"
    assert "item" in run(tmp_path, src, 2, 4)


def test_bad_arguments_exit_1(tmp_path):
    proc = subprocess.run([sys.executable, SITH, "complete"], capture_output=True)
    assert proc.returncode == 1 and proc.stderr
