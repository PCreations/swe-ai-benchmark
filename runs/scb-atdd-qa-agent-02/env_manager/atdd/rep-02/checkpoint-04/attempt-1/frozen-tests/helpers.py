import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RIG = ROOT / "rig.py"
FAKE_HOME = "/home/tester"


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def out_json(self):
        return json.loads(self.stdout)

    def err_json(self):
        return json.loads(self.stderr)


def run_rig(*args, home=FAKE_HOME):
    env = dict(os.environ)
    env["HOME"] = home
    proc = subprocess.run(
        [sys.executable, str(RIG), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        cwd=str(ROOT),
    )
    return Result(proc)


class Tree:
    """Helper to build a rig config directory tree."""

    def __init__(self, root: Path):
        self.root = root

    def write(self, rel, content=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        p.write_text(content)
        return p

    def mod(self, rel, **fields):
        data = {"version": "1", "schema": "module"}
        data.update(fields)
        return self.write(rel, data)

    def abs(self, rel):
        return str(self.root / rel)


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in files: {payload}")


def errors_text(entry):
    errs = entry.get("errors")
    assert errs, entry
    if isinstance(errs, list):
        return "\n".join(e if isinstance(e, str) else json.dumps(e) for e in errs)
    return json.dumps(errs)
