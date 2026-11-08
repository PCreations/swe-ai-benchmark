import json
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


def _run(rules_path, target_dir, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(MIGRATE), str(rules_path), str(target_dir)],
        capture_output=True,
        text=True,
        cwd=cwd or ROOT,
        timeout=60,
    )
    return Result(proc)


@pytest.fixture
def run():
    return _run


@pytest.fixture
def workspace(tmp_path):
    """Returns (rules_path, configs_dir, write) helpers."""
    configs = tmp_path / "configs"
    configs.mkdir()
    rules_path = tmp_path / "rules.json"

    def write(rel, content):
        p = configs / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def write_rules(rules):
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        return rules_path

    return rules_path, configs, write, write_rules
