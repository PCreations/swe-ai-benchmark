import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCH = ROOT / "launch.py"


class Result:
    def __init__(self, proc, out_dir, ws_dir):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.out_dir = out_dir
        self.ws = ws_dir

    @property
    def events(self):
        evs = []
        for line in self.stdout.splitlines():
            if line.strip():
                evs.append(json.loads(line))
        return evs

    @property
    def jobs(self):
        path = self.out_dir / "jobs.jsonl"
        assert path.exists(), f"jobs.jsonl missing; stdout={self.stdout!r} stderr={self.stderr!r}"
        return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]

    def job(self, job_id):
        for j in self.jobs:
            if j["job_id"] == job_id:
                return j
        raise AssertionError(f"job {job_id} not found in {self.jobs}")


@pytest.fixture
def run_pipe(tmp_path):
    def _run(pipe_text, config_text=None, timeout=50):
        ws = tmp_path / "ws"
        out = tmp_path / "out"
        ws.mkdir(exist_ok=True)
        out.mkdir(exist_ok=True)
        pipe = tmp_path / "pipeline.pipe"
        pipe.write_text(pipe_text)
        cmd = [sys.executable, str(LAUNCH), str(pipe), "--workspace", str(ws), "--output", str(out)]
        if config_text is not None:
            cfg = tmp_path / "config.toml"
            cfg.write_text(config_text)
            cmd += ["--config", str(cfg)]
        proc = subprocess.run(
            cmd, cwd=str(tmp_path), capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, env=dict(os.environ),
        )
        return Result(proc, out, ws)

    return _run
