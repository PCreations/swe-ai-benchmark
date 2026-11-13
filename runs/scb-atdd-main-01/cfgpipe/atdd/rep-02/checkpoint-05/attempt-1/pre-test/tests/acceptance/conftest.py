import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
ENV_PREFIX = "CFGPIPE_AT_"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def _base_env(extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(ENV_PREFIX)}
    env.update(extra or {})
    return env


@pytest.fixture
def run(tmp_path):
    def _run(schema=None, args=(), env=None, raw_schema=None, schema_path=None):
        if schema_path is None:
            schema_path = tmp_path / "schema.json"
            if raw_schema is not None:
                schema_path.write_text(raw_schema)
            elif schema is not None:
                schema_path.write_text(json.dumps(schema))
        cmd = [sys.executable, str(PROGRAM), str(schema_path), *args]
        proc = subprocess.run(
            cmd,
            cwd=str(tmp_path),
            env=_base_env(env),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return Result(proc)

    return _run


@pytest.fixture
def run_raw(tmp_path):
    def _run(argv, env=None):
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *argv],
            cwd=str(tmp_path),
            env=_base_env(env),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return Result(proc)

    return _run


def assert_failure(res):
    assert res.returncode != 0, f"expected failure, stdout={res.stdout!r}"
    assert res.stdout.strip() == "", f"no output expected on failure, got {res.stdout!r}"
    assert res.stderr.strip() != "", "expected error message on stderr"


def assert_success(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr!r}"
    data = res.json()
    assert isinstance(data, dict)
    # Resolved *leaf* values are strings; groups are nested JSON objects.
    def _check_leaves(node):
        for v in node.values():
            if isinstance(v, dict):
                _check_leaves(v)
            else:
                assert isinstance(v, str), f"leaf value {v!r} is not a string"

    _check_leaves(data)
    return data
