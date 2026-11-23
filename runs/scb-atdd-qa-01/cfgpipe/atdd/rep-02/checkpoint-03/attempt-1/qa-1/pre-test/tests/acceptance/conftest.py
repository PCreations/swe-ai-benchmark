import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"

ENV_PREFIX = "CFGPIPE_T_"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run(tmp_path):
    def _run(schema, *args, env=None, raw_schema=None, schema_path=None):
        if schema_path is None:
            schema_path = tmp_path / "schema.json"
            if raw_schema is not None:
                schema_path.write_text(raw_schema)
            else:
                schema_path.write_text(json.dumps(schema))
        full_env = {k: v for k, v in os.environ.items() if not k.startswith(ENV_PREFIX)}
        if env:
            full_env.update(env)
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), str(schema_path), *args],
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(tmp_path),
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run
