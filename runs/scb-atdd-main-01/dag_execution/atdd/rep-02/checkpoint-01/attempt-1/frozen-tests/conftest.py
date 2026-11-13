import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LAUNCH = REPO_ROOT / "launch.py"

VALID_EVENTS = {"TASK_STARTED", "TASK_RUNNING", "TASK_COMPLETED", "TASK_FAILED"}


class Result:
    def __init__(self, proc, workspace, output):
        self.proc = proc
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.workspace = workspace
        self.output = output

    @property
    def events(self):
        out = []
        for line in self.stdout.splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            out.append(obj)
        return out

    @property
    def jobs(self):
        path = self.output / "jobs.jsonl"
        assert path.exists(), f"jobs.jsonl missing; stderr={self.stderr!r}"
        return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]

    def job(self, job_id):
        for j in self.jobs:
            if j["job_id"] == job_id:
                return j
        raise AssertionError(f"job {job_id} not found in {self.jobs}")


@pytest.fixture
def run_pipe(tmp_path):
    def _run(pipe_text, config_text=None, timeout=50, extra_args=None):
        workspace = tmp_path / "ws"
        output = tmp_path / "out"
        workspace.mkdir(exist_ok=True)
        output.mkdir(exist_ok=True)
        pipe = tmp_path / "pipeline.pipe"
        pipe.write_text(pipe_text)
        args = [sys.executable, str(LAUNCH), str(pipe),
                "--workspace", str(workspace), "--output", str(output)]
        if config_text is not None:
            cfg = tmp_path / "config.toml"
            cfg.write_text(config_text)
            args += ["--config", str(cfg)]
        if extra_args:
            args += extra_args
        proc = subprocess.run(args, cwd=str(workspace), capture_output=True,
                              text=True, timeout=timeout)
        return Result(proc, workspace, output)
    return _run
