import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATE = REPO_ROOT / "migrate.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


def _run(args, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(MIGRATE), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=60,
    )
    return Result(proc)


@pytest.fixture
def run():
    return _run


@pytest.fixture
def workspace(tmp_path):
    """Returns (rules_path, configs_dir) with helpers to populate them."""

    class WS:
        def __init__(self):
            self.root = tmp_path
            self.rules = tmp_path / "rules.json"
            self.configs = tmp_path / "configs"
            self.configs.mkdir()

        def write_rules(self, rules):
            self.rules.write_text(json.dumps(rules), encoding="utf-8")

        def write(self, rel, content):
            p = self.configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return p

        def read(self, rel):
            return (self.configs / rel).read_text(encoding="utf-8")

        def migrate(self):
            return _run([self.rules, self.configs])

    return WS()


def load_toml(text):
    try:
        import tomllib  # type: ignore
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore
    return tomllib.loads(text)


def load_yaml(text):
    import yaml

    return yaml.safe_load(text)


def load_ini(text):
    import configparser

    cp = configparser.ConfigParser()
    cp.optionxform = str
    cp.read_string(text)
    return {s: dict(cp[s]) for s in cp.sections()}
