import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "synth_configs.py"
TIMEOUT = 30


class Case:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.base = tmp_path / "base.yaml"
        self.overrides = tmp_path / "overrides"
        self.overrides.mkdir()
        self.flags = tmp_path / "flags.json"
        self.env = tmp_path / "env.list"
        self.env.write_text("", encoding="utf-8")
        self.out = tmp_path / "out"
        self.out.mkdir()

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def default_args(self):
        return [
            "--base", str(self.base),
            "--overrides", str(self.overrides),
            "--flags", str(self.flags),
            "--env", str(self.env),
            "--out", str(self.out),
        ]

    def run(self, args=None):
        if args is None:
            args = self.default_args()
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = "0"
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        return proc

    def spec_text(self) -> str:
        return (self.out / "final_spec.json").read_text(encoding="utf-8")

    def spec(self):
        return json.loads(self.spec_text())

    def warnings_text(self) -> str:
        return (self.out / "warnings.txt").read_text(encoding="utf-8")

    def warning_lines(self):
        return [l for l in self.warnings_text().splitlines() if l.strip()]


@pytest.fixture
def case(tmp_path):
    return Case(tmp_path)


def parse_error(stderr: str):
    lines = [l for l in stderr.strip().splitlines() if l.strip()]
    assert lines, "expected JSON error envelope on stderr"
    env = json.loads(lines[-1])
    assert isinstance(env, dict) and "error" in env
    assert isinstance(env["error"].get("code"), str)
    assert isinstance(env["error"].get("message"), str)
    return env["error"]


def assert_failure(proc, code, out_dir: Path):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    err = parse_error(proc.stderr)
    assert err["code"] == code, err
    assert list(out_dir.iterdir()) == [], "no files must be written on failure"
    return err
