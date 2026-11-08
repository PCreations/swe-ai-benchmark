import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = PROJECT_ROOT / "code_search.py"


class Runner:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.repo = tmp_path / "repo"
        self.repo.mkdir()

    def write(self, rel: str, content, encoding="utf-8"):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_bytes(content.encode(encoding))
        return p

    def run(self, rules, extra_args=(), root=None):
        rules_file = self.tmp_path / "rules.json"
        rules_file.write_text(json.dumps(rules), encoding="utf-8")
        cmd = [sys.executable, str(PROGRAM), str(root or self.repo),
               "--rules", str(rules_file), *extra_args]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", cwd=str(self.tmp_path), timeout=60)
        return proc

    def matches(self, rules, extra_args=(), root=None):
        proc = self.run(rules, extra_args, root)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == "" or proc.stdout.endswith("\n")
        lines = proc.stdout.splitlines()
        return [json.loads(line) for line in lines]


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)
