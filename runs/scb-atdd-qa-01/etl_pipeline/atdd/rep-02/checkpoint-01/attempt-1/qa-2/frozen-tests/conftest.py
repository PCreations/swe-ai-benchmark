import json
import os
import subprocess
import sys
from collections import OrderedDict

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT = os.path.join(ROOT, "etl_pipeline.py")


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
            self.ordered = json.loads(proc.stdout, object_pairs_hook=OrderedDict)
        except ValueError:
            self.json = None
            self.ordered = None


def run_raw(stdin_text):
    proc = subprocess.run(
        [sys.executable, SCRIPT],
        input=stdin_text,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=30,
    )
    return Result(proc)


def run(payload):
    return run_raw(json.dumps(payload))


@pytest.fixture
def etl():
    return run


@pytest.fixture
def etl_raw():
    return run_raw
