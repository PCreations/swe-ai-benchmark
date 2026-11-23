import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXCLUDE = {"tests", ".venv", "venv", ".git", ".claude", "__pycache__", ".pytest_cache"}
TIMEOUT = 30


class Mesh:
    def __init__(self, workdir: Path):
        self.workdir = workdir
        self.env = dict(os.environ)
        self.env["HOME"] = str(workdir / "home")
        self.env["XDG_DATA_HOME"] = str(workdir / "home" / ".local" / "share")
        self.env["XDG_CONFIG_HOME"] = str(workdir / "home" / ".config")
        self.env["XDG_STATE_HOME"] = str(workdir / "home" / ".local" / "state")
        (workdir / "home").mkdir(exist_ok=True)

    def write(self, name: str, content: str) -> Path:
        p = self.workdir / "inputs" / name
        p.parent.mkdir(exist_ok=True)
        p.write_text(content)
        return p

    def run(self, *args):
        proc = subprocess.run(
            [sys.executable, "meshctl.py", "mesh", *args],
            cwd=self.workdir,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        assert proc.stderr == "", f"unexpected stderr: {proc.stderr!r}"
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            pytest.fail(f"stdout is not JSON: {proc.stdout!r}")
        return proc.returncode, data

    def create(self, content: str, filename: str = "mesh.yaml"):
        path = self.write(filename, content)
        return self.run("create", "-f", str(path))


@pytest.fixture
def mesh(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    for entry in PROJECT_ROOT.iterdir():
        if entry.name in EXCLUDE:
            continue
        dest = work / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dest, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(entry, dest)
    return Mesh(work)


def error_set(data):
    assert isinstance(data, dict) and "errors" in data, data
    assert isinstance(data["errors"], list) and data["errors"], data
    for e in data["errors"]:
        assert isinstance(e.get("message"), str) and e["message"], e
    return {(e["field"], e["type"]) for e in data["errors"]}
