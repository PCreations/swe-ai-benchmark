"""Shared helpers for meshctl acceptance tests.

Each test runs the CLI from an isolated copy of the project in a temporary
directory (with HOME also pointed at a temporary directory), so any state the
program persists cannot leak between tests or runs.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 30

_IGNORE = shutil.ignore_patterns(
    "tests", ".venv", "venv", ".git", ".claude", "__pycache__",
    ".pytest_cache", "*.pyc", "node_modules",
)


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
        except ValueError:
            self.json = None

    def __repr__(self):
        return (f"Result(rc={self.returncode}, stdout={self.stdout!r}, "
                f"stderr={self.stderr!r})")


class Mesh:
    def __init__(self, tmp_path):
        self.app = tmp_path / "app"
        shutil.copytree(PROJECT_ROOT, self.app, ignore=_IGNORE)
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.inputs = tmp_path / "inputs"
        self.inputs.mkdir()
        self._n = 0
        self.env = dict(os.environ)
        self.env["HOME"] = str(self.home)
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def run(self, *args):
        proc = subprocess.run(
            [sys.executable, str(self.app / "meshctl.py"), *args],
            cwd=str(self.app),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    def write(self, text):
        self._n += 1
        path = self.inputs / f"mesh-{self._n}.yaml"
        path.write_text(text)
        return path

    def create(self, text):
        return self.run("mesh", "create", "-f", str(self.write(text)))

    def update(self, text):
        return self.run("mesh", "update", "-f", str(self.write(text)))

    def list(self):
        return self.run("mesh", "list")

    def describe(self, name):
        return self.run("mesh", "describe", name)

    def delete(self, name):
        return self.run("mesh", "delete", name)


@pytest.fixture
def mesh(tmp_path):
    return Mesh(tmp_path)


def assert_ok(res):
    assert res.stderr == "", res
    assert res.json is not None, res
    assert not (isinstance(res.json, dict) and "errors" in res.json), res
    return res.json


def get_errors(res):
    assert res.stderr == "", res
    assert isinstance(res.json, dict), res
    errors = res.json.get("errors")
    assert isinstance(errors, list) and errors, res
    for err in errors:
        assert isinstance(err, dict), res
        assert isinstance(err.get("field"), str), res
        assert isinstance(err.get("message"), str) and err["message"], res
        assert isinstance(err.get("type"), str), res
    return errors


def has_error(errors, field, type_):
    return any(e["field"] == field and e["type"] == type_ for e in errors)
