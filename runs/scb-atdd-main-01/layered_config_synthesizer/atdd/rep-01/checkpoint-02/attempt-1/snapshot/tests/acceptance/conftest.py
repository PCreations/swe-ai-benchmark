import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "synth_configs.py"
TIMEOUT = 30


class Result:
    def __init__(self, proc, out_dir):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.out_dir = Path(out_dir)

    def spec(self):
        return json.loads((self.out_dir / "final_spec.json").read_text(encoding="utf-8"))

    def spec_text(self):
        return (self.out_dir / "final_spec.json").read_bytes().decode("utf-8")

    def warnings_text(self):
        return (self.out_dir / "warnings.txt").read_bytes().decode("utf-8")

    def warning_lines(self):
        return [l for l in self.warnings_text().split("\n") if l.strip()]

    def error(self):
        lines = [l for l in self.stderr.splitlines() if l.strip()]
        assert len(lines) == 1, f"expected single-line stderr envelope, got: {self.stderr!r}"
        env = json.loads(lines[0])
        assert isinstance(env, dict) and "error" in env, env
        err = env["error"]
        assert isinstance(err.get("code"), str)
        assert isinstance(err.get("message"), str) and err["message"].strip()
        return err

    def out_files(self):
        return sorted(p.name for p in self.out_dir.iterdir())


class Case:
    """Builds an input tree in a tmp dir and runs the CLI."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.base = tmp_path / "base.yaml"
        self.overrides = tmp_path / "overrides"
        self.overrides.mkdir()
        self.fragments = tmp_path / "fragments"
        self.fragments.mkdir()
        self.flags = tmp_path / "flags.json"
        self.env = tmp_path / "env.list"
        self.env.write_text("", encoding="utf-8")
        self.out = tmp_path / "out"
        self.out.mkdir()

    def write(self, rel, text):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def set_base(self, text):
        return self.write("base.yaml", text)

    def set_defaults(self, text):
        return self.write("overrides/defaults.yaml", text)

    def set_run(self, text):
        return self.write("overrides/run.yaml", text)

    def set_flags(self, text):
        return self.write("flags.json", text)

    def set_fragment(self, name, text):
        return self.write(f"fragments/{name}.yaml", text)

    def set_meta(self, text):
        return self.write("fragments/meta.yaml", text)

    def set_env(self, text):
        return self.write("env.list", text)

    def default_args(self):
        return [
            "--base", str(self.base),
            "--overrides", str(self.overrides),
            "--fragments", str(self.fragments),
            "--flags", str(self.flags),
            "--env", str(self.env),
            "--out", str(self.out),
        ]

    def run(self, args=None):
        if args is None:
            args = self.default_args()
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *args],
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return Result(proc, self.out)


@pytest.fixture
def case(tmp_path):
    return Case(tmp_path)


MIN_BASE = """\
experiment_name: exp
training:
  lr: 0.1
resources:
  profile: standard
"""
