import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def _clean_env(extra):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CFGT_") and not k.lower().endswith("_proxy")
    }
    # The mock primary store runs on loopback; never route it via a proxy.
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    env.update(extra or {})
    return env


@pytest.fixture
def run(tmp_path):
    def _run(schema, *args, env=None, raw_schema=None, schema_path=None, flags=()):
        if schema_path is None:
            schema_path = tmp_path / "schema.json"
            if raw_schema is not None:
                schema_path.write_text(raw_schema)
            else:
                schema_path.write_text(json.dumps(schema))
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *flags, str(schema_path), *args],
            capture_output=True,
            text=True,
            env=_clean_env(env),
            cwd=str(tmp_path),
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT,
        )
        return Result(proc)

    return _run


def assert_failure(res):
    assert res.returncode != 0, f"expected failure, got stdout={res.stdout!r}"
    assert res.stderr.strip() != "", "expected an error on stderr"
    out = res.stdout.strip()
    if out:
        try:
            json.loads(out)
        except ValueError:
            return
        raise AssertionError(f"JSON written to stdout on failure: {out!r}")
