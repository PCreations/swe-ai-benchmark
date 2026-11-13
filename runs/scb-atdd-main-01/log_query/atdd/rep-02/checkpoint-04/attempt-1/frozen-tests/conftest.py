import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "logql.py"

SAMPLE_LINES = [
    '{"level":"INFO","message":"ok","status":200,"http":{"status":200}}',
    '{"level":"ERROR","message":"boom","status":"500","service":"api","http":{"status":500}}',
    '{"level":"WARN","status":503,"service":"worker","http":{"status":503}}',
    '{"level":"INFO","service":"api","http":{"status":"404"}}',
    '{"level":"INFO","message":null,"service":"web","meta":{"tags":["a","b"]}}',
]


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)

    def error_json(self):
        return json.loads(self.stderr)


def run_cli(args, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        cwd=cwd or str(ROOT),
        stdin=subprocess.DEVNULL,
    )
    return Result(proc)


@pytest.fixture
def sample_file(tmp_path):
    p = tmp_path / "logs.ndjson"
    p.write_text("\n".join(SAMPLE_LINES) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def make_file(tmp_path):
    counter = {"n": 0}

    def _make(content):
        counter["n"] += 1
        p = tmp_path / f"data{counter['n']}.ndjson"
        if isinstance(content, list):
            content = "\n".join(
                c if isinstance(c, str) else json.dumps(c) for c in content
            ) + "\n"
        p.write_text(content, encoding="utf-8")
        return p

    return _make


@pytest.fixture
def query(sample_file):
    def _q(sql, log_file=None):
        return run_cli(["--log-file", str(log_file or sample_file), "--query", sql])

    return _q


def assert_ok(res):
    assert res.returncode == 0, f"stderr: {res.stderr}"
    return res.json()


def assert_error(res):
    assert res.returncode != 0
    assert res.stdout.strip() == ""
    err = json.loads(res.stderr)
    assert isinstance(err, (dict, list))
    return err
