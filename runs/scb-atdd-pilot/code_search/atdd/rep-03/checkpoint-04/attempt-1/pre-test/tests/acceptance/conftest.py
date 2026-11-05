import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
import os

SCRIPT = Path(os.environ.get("CODE_SEARCH_SCRIPT", str(PROJECT_ROOT / "code_search.py")))


class Runner:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.repo = tmp_path / "repo"
        self.repo.mkdir()

    def write(self, rel: str, content, encoding: str = "utf-8") -> Path:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_bytes(content.encode(encoding))
        return path

    def run(self, rules, extra_args=None):
        rules_file = self.tmp_path / "rules.json"
        rules_file.write_text(json.dumps(rules), encoding="utf-8")
        cmd = [sys.executable, str(SCRIPT), str(self.repo), "--rules", str(rules_file)]
        if extra_args:
            cmd += list(extra_args)
        proc = subprocess.run(
            cmd, capture_output=True, cwd=str(self.tmp_path), timeout=60
        )
        return proc

    def matches(self, rules, extra_args=None):
        proc = self.run(rules, extra_args)
        assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
        out = proc.stdout.decode("utf-8")
        assert out == "" or out.endswith("\n"), "each JSON line must end with newline"
        return [json.loads(line) for line in out.splitlines()]


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }
