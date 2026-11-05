import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
import os
PROGRAM = Path(os.environ.get("CODE_SEARCH_PROGRAM", PROJECT_ROOT / "code_search.py"))


class Runner:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def make_tree(self, files, name="repo"):
        root = self.tmp_path / name
        root.mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                p.write_bytes(content)
            else:
                p.write_bytes(content.encode("utf-8"))
        return root

    def write_rules(self, rules, name="rules.json"):
        p = self.tmp_path / name
        p.write_text(json.dumps(rules), encoding="utf-8")
        return p

    def run(self, root, rules_path, extra=()):
        cmd = [sys.executable, str(PROGRAM), str(root), "--rules", str(rules_path), *extra]
        return subprocess.run(cmd, capture_output=True, text=True, cwd=str(self.tmp_path), timeout=60)

    def search(self, files, rules, extra=()):
        root = self.make_tree(files)
        rules_path = self.write_rules(rules)
        proc = self.run(root, rules_path, extra)
        return proc


def parse_jsonl(stdout):
    assert stdout == "" or stdout.endswith("\n"), "output must end with newline"
    return [json.loads(line) for line in stdout.splitlines()]


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)
