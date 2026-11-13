import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MESHCTL = PROJECT_ROOT / "meshctl.py"
TIMEOUT = 30


class Runner:
    """Runs meshctl.py in an isolated working directory / HOME."""

    def __init__(self, workdir: Path, kind: str = "mesh"):
        self.kind = kind
        self.workdir = workdir
        self.home = workdir / "home"
        self.home.mkdir(exist_ok=True)
        self.env = dict(os.environ)
        self.env["HOME"] = str(self.home)
        self.env["USERPROFILE"] = str(self.home)
        self.env["XDG_DATA_HOME"] = str(self.home / ".local" / "share")
        self.env["XDG_CONFIG_HOME"] = str(self.home / ".config")
        self.env["XDG_STATE_HOME"] = str(self.home / ".local" / "state")
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        self._counter = 0

    def run(self, *args):
        proc = subprocess.run(
            [sys.executable, str(MESHCTL), self.kind, *args],
            cwd=str(self.workdir),
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
        assert proc.stderr == "", f"unexpected stderr: {proc.stderr!r}"
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:  # pragma: no cover - diagnostic
            raise AssertionError(f"stdout is not JSON: {proc.stdout!r}") from exc
        return proc.returncode, data

    def write(self, content: str, name: str = None) -> Path:
        if name is None:
            self._counter += 1
            name = f"spec{self._counter}.yaml"
        path = self.workdir / name
        path.write_text(content)
        return path

    def create(self, content: str):
        path = self.write(content)
        return self.run("create", "-f", str(path))


@pytest.fixture
def mesh(tmp_path):
    return Runner(tmp_path)


@pytest.fixture
def vault(tmp_path, mesh):
    """Vault runner sharing the same isolated environment as ``mesh``."""
    runner = Runner(tmp_path, kind="vault")
    runner._counter = 1000  # avoid spec file name clashes with the mesh runner
    return runner


def error_pairs(data):
    assert isinstance(data, dict), data
    assert "errors" in data, data
    errors = data["errors"]
    assert isinstance(errors, list) and errors, data
    for e in errors:
        assert isinstance(e.get("message"), str) and e["message"], e
    return {(e["field"], e["type"]) for e in errors}
