import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = REPO_ROOT / "logql.py"
DATA_DIR = Path(__file__).resolve().parent

SAMPLE_LINES = [
    {"level": "INFO", "message": "ok", "status": 200, "http": {"status": 200}},
    {"level": "ERROR", "message": "boom", "status": "500", "service": "api", "http": {"status": 500}},
    {"level": "WARN", "status": 503, "service": "worker", "http": {"status": 503}},
    {"level": "INFO", "service": "api", "http": {"status": "404"}},
    {"level": "INFO", "message": None, "service": "web", "meta": {"tags": ["a", "b"]}},
]


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def run_raw(args, timeout=30):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        capture_output=True,
        timeout=timeout,
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
    )
    return Result(proc)


@pytest.fixture
def sample_file():
    return str(DATA_DIR / "sample.ndjson")


@pytest.fixture
def write_log(tmp_path):
    def _write(content, name="logs.ndjson"):
        p = tmp_path / name
        if isinstance(content, list):
            content = "\n".join(json.dumps(r) for r in content) + "\n"
        p.write_bytes(content.encode("utf-8"))
        return str(p)

    return _write


@pytest.fixture
def run():
    def _run(log_file, query, extra=None):
        args = ["--log-file", log_file, "--query", query]
        if extra:
            args.extend(extra)
        return run_raw(args)

    return _run


def assert_ok(res):
    assert res.returncode == 0, f"exit={res.returncode} stderr={res.stderr!r}"
    return json.loads(res.stdout.decode("utf-8"))


def assert_error(res):
    assert res.returncode != 0, f"expected failure, stdout={res.stdout!r}"
    assert res.stdout.strip() == b"", f"stdout should be empty on error: {res.stdout!r}"
    err = json.loads(res.stderr.decode("utf-8"))
    assert isinstance(err, dict), f"stderr JSON should be an object: {err!r}"
    return err
