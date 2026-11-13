import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


def run_migrate(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(MIGRATE), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
    )


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


@pytest.fixture
def setup(tmp_path):
    """Create rules file and config tree. Returns (rules_path, target_dir)."""

    def _setup(rules, files):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        target = tmp_path / "configs"
        target.mkdir()
        for rel, content in files.items():
            p = target / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return rules_path, target

    return _setup
