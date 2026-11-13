import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "meshctl.py"


class Cli:
    def __init__(self, workdir: Path):
        self.workdir = workdir
        self._n = 0

    def run(self, *args):
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.workdir),
            "PYTHONIOENCODING": "utf-8",
        }
        import os
        for key in ("SYSTEMROOT", "VIRTUAL_ENV", "PYTHONPATH"):
            if key in os.environ:
                env[key] = os.environ[key]
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=str(self.workdir),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc

    def json(self, *args):
        proc = self.run(*args)
        assert proc.stderr == "", f"stderr not empty: {proc.stderr!r}"
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            pytest.fail(f"stdout is not JSON: {proc.stdout!r}")
        return data

    def write(self, text, name=None):
        self._n += 1
        path = self.workdir / (name or f"spec{self._n}.yaml")
        path.write_text(text, encoding="utf-8")
        return path

    def create(self, text):
        path = self.write(text)
        return self.json("mesh", "create", "-f", str(path))


@pytest.fixture
def cli(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return Cli(work)


def errors_of(data):
    assert isinstance(data, dict) and "errors" in data, data
    assert isinstance(data["errors"], list) and data["errors"], data
    for e in data["errors"]:
        assert set(("field", "message", "type")) <= set(e), e
        assert isinstance(e["message"], str)
    return data["errors"]


def has_error(data, field, type_):
    errs = errors_of(data)
    return any(e["field"] == field and e["type"] == type_ for e in errs)
