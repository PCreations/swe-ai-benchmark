import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = PROJECT_ROOT / "code_search.py"
DATA_DIR = Path(__file__).resolve().parent / "data"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def matches(self):
        lines = self.stdout.decode("utf-8").splitlines()
        return [json.loads(line) for line in lines]


def run_search(root, rules_path, encoding=None):
    cmd = [sys.executable, str(PROGRAM), str(root), "--rules", str(rules_path)]
    if encoding is not None:
        cmd += ["--encoding", encoding]
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, timeout=60)
    return Result(proc)


@pytest.fixture
def search(tmp_path):
    """Create a repo from a {relpath: str|bytes} mapping, write rules, and run."""

    def _search(files, rules, encoding=None):
        root = tmp_path / "repo"
        root.mkdir(exist_ok=True)
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                p.write_bytes(content)
            else:
                p.write_bytes(content.encode("utf-8"))
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        return run_search(root, rules_path, encoding=encoding)

    return _search


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }
