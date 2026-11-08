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


def _run(rules, target, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(MIGRATE), str(rules), str(target)],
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
def setup(tmp_path):
    """Create rules.json and a configs dir with given files. Returns (rules_path, configs_dir)."""

    def _setup(rules, files):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        configs = tmp_path / "configs"
        configs.mkdir()
        for rel, content in files.items():
            p = configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return rules_path, configs

    return _setup


def load_yaml(text):
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        pass
    try:
        from ruamel.yaml import YAML  # type: ignore

        return YAML(typ="safe").load(text)
    except ImportError:
        pytest.skip("no YAML library available")
