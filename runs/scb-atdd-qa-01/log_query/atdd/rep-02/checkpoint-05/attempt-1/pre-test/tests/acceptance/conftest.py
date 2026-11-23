import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "logql.py"
DATA_DIR = Path(__file__).resolve().parent
EXAMPLE_LOGS = DATA_DIR / "logs.ndjson"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout_bytes = proc.stdout
        self.stderr_bytes = proc.stderr
        self.stdout = proc.stdout.decode("utf-8")
        self.stderr = proc.stderr.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.stdout)


def run_logql(*args, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *[str(a) for a in args]],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd or ROOT),
        timeout=30,
    )
    return Result(proc)


@pytest.fixture
def example_logs():
    return EXAMPLE_LOGS


@pytest.fixture
def make_logs(tmp_path):
    def _make(content, name="logs.ndjson"):
        p = tmp_path / name
        if isinstance(content, list):
            content = "\n".join(
                line if isinstance(line, str) else json.dumps(line) for line in content
            ) + "\n"
        p.write_text(content, encoding="utf-8")
        return p

    return _make


@pytest.fixture
def query(example_logs):
    def _q(sql, log_file=None):
        return run_logql("--log-file", log_file or example_logs, "--query", sql)

    return _q


def assert_ok(res):
    assert res.returncode == 0, f"exit={res.returncode} stderr={res.stderr}"
    data = res.json()
    assert isinstance(data, list)
    return data


def assert_error(res):
    assert res.returncode != 0, f"expected failure, stdout={res.stdout}"
    assert res.stdout.strip() == "", f"stdout must be empty on error: {res.stdout!r}"
    err = json.loads(res.stderr)
    assert isinstance(err, (dict, list)), "error must be structured JSON"
    return err
