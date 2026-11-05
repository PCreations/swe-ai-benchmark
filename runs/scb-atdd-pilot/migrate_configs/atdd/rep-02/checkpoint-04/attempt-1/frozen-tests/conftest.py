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


def _run(args, cwd):
    proc = subprocess.run(
        [sys.executable, str(MIGRATE), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=60,
    )
    return Result(proc)


@pytest.fixture
def run(tmp_path):
    """Write rules + files into tmp_path and run migrate.py on them."""

    def _go(rules, files):
        configs = tmp_path / "configs"
        configs.mkdir(exist_ok=True)
        for rel, content in files.items():
            p = configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        return _run([rules_path, configs], tmp_path), configs

    return _go


@pytest.fixture
def run_raw(tmp_path):
    def _go(*args):
        return _run(args, tmp_path)

    return _go


def load_yaml(text):
    try:
        import yaml

        return yaml.safe_load(text)
    except ImportError:  # pragma: no cover
        from ruamel.yaml import YAML

        return YAML(typ="safe").load(text)


def load_toml(text):
    try:
        import tomllib  # type: ignore
    except ImportError:  # pragma: no cover
        try:
            import tomli as tomllib  # type: ignore
        except ImportError:
            import toml

            return toml.loads(text)
    return tomllib.loads(text)
