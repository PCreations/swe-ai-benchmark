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


def run_migrate(*args, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(MIGRATE), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    return Result(proc)


def write_tree(base: Path, files: dict):
    for rel, content in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def write_rules(path: Path, rules: dict):
    path.write_text(json.dumps(rules), encoding="utf-8")
    return path


def load_yaml(path: Path):
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        pass
    try:
        from ruamel.yaml import YAML  # type: ignore

        def plain(o):
            if isinstance(o, dict):
                return {str(k): plain(v) for k, v in o.items()}
            if isinstance(o, list):
                return [plain(v) for v in o]
            return o

        return plain(YAML(typ="safe").load(text))
    except ImportError:
        pytest.skip("no YAML library available")


def load_toml(path: Path):
    import tomllib

    with open(path, "rb") as f:
        return tomllib.load(f)


def load_ini(path: Path):
    import configparser

    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    return {s: dict(cp.items(s, raw=True)) for s in cp.sections()}


@pytest.fixture
def workspace(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    return tmp_path, configs
