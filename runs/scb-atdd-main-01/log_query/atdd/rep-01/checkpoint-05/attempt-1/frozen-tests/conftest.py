import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = REPO_ROOT / "logql.py"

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


def run_logql(args, timeout=30):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
    )
    return Result(proc)


@pytest.fixture
def write_log(tmp_path):
    def _write(lines_or_text, name="logs.ndjson"):
        p = tmp_path / name
        if isinstance(lines_or_text, str):
            text = lines_or_text
        else:
            text = "\n".join(
                l if isinstance(l, str) else json.dumps(l) for l in lines_or_text
            ) + "\n"
        p.write_text(text, encoding="utf-8")
        return p

    return _write


@pytest.fixture
def sample_log(write_log):
    return write_log(SAMPLE_LINES)


@pytest.fixture
def query(sample_log):
    """Run a query against the sample log; returns Result."""

    def _q(sql, log=None):
        path = log if log is not None else sample_log
        return run_logql(["--log-file", str(path), "--query", sql])

    return _q


def assert_ok(res):
    assert res.returncode == 0, f"exit={res.returncode} stderr={res.stderr!r}"
    data = res.json()
    assert isinstance(data, list)
    return data


def assert_error(res):
    assert res.returncode != 0, f"expected failure, stdout={res.stdout!r}"
    assert res.stdout.strip() == "", f"stdout should be empty on error: {res.stdout!r}"
    err = json.loads(res.stderr)
    assert isinstance(err, (dict, list))
    return err
