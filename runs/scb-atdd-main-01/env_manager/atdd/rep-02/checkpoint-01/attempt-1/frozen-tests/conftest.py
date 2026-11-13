import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RIG = ROOT / "rig.py"


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def out_json(self):
        return json.loads(self.stdout)

    def err_json(self):
        return json.loads(self.stderr)


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def run(home):
    def _run(*args):
        env = dict(os.environ)
        env["HOME"] = str(home)
        proc = subprocess.run(
            [sys.executable, str(RIG), *[str(a) for a in args]],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run


@pytest.fixture
def tree(tmp_path):
    base = tmp_path / "cfg"
    base.mkdir()

    def _write(rel, content=""):
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        p.write_text(content)
        return p

    _write.base = base
    return _write
