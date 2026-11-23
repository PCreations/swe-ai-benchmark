import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

from xlsx_builder import write_workbook  # noqa: E402


def lit(points, kind="literal"):
    return "rule:\n  kind: %s\n  points: %s\n" % (kind, points)


class Runner:
    def __init__(self, tmp_path):
        self.tmp = tmp_path

    def make(self, name, sheets):
        path = self.tmp / name
        write_workbook(str(path), sheets)
        return path

    def run(self, *args):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "sheeteval.py")] + [str(a) for a in args],
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            timeout=50,
            env=env,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)
