import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RIG = Path(os.environ.get("RIG_PATH", str(ROOT / "rig.py")))
HOME = "/home/tester"


def run(*args, home=HOME, timeout=30):
    env = dict(os.environ)
    env["HOME"] = home
    proc = subprocess.run(
        [sys.executable, str(RIG), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
    )
    return proc


def write(base, rel, content):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, (dict, list)):
        content = json.dumps(content)
    p.write_text(content)
    return p


def module(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def stdout_json(proc):
    return json.loads(proc.stdout)


def stderr_json(proc):
    return json.loads(proc.stderr)


def errors_text(entry):
    return json.dumps(entry.get("errors", []))
