import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RIG = REPO_ROOT / "rig.py"
TIMEOUT = 30


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def out_json(self):
        return json.loads(self.stdout)

    def err_json(self):
        return json.loads(self.stderr)


def run_rig(args, home, cwd=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(RIG)] + [str(a) for a in args],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        env=env,
        cwd=str(cwd) if cwd else str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
    )
    return Result(proc)


def write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, (dict, list)):
        content = json.dumps(content)
    path.write_text(content)
    return path


@pytest.fixture
def env(tmp_path):
    root = (tmp_path / "root").resolve()
    home = (tmp_path / "home").resolve()
    root.mkdir()
    home.mkdir()
    return root, home
