import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


@pytest.fixture
def run():
    def _run(*args, cwd=None):
        proc = subprocess.run(
            [sys.executable, str(MIGRATE), *[str(a) for a in args]],
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=60,
        )
        return Result(proc)

    return _run


@pytest.fixture
def workspace(tmp_path):
    """Returns (rules_path, configs_dir, write_rules, write_file)."""
    configs = tmp_path / "configs"
    configs.mkdir()
    rules_path = tmp_path / "rules.json"

    def write_rules(rules):
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        return rules_path

    def write_file(rel, content):
        p = configs / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    class W:
        pass

    w = W()
    w.root = tmp_path
    w.rules = rules_path
    w.configs = configs
    w.write_rules = write_rules
    w.write_file = write_file
    return w
