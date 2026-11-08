import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = PROJECT_ROOT / "code_search.py"


def write_tree(root: Path, files: dict) -> None:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_bytes(content.encode("utf-8"))


@pytest.fixture
def run_search(tmp_path):
    def _run(files, rules, extra_args=None):
        repo = tmp_path / "repo"
        repo.mkdir(exist_ok=True)
        write_tree(repo, files)
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        cmd = [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_path)]
        if extra_args:
            cmd.extend(extra_args)
        proc = subprocess.run(
            cmd, capture_output=True, cwd=str(tmp_path), timeout=60
        )
        return proc

    return _run


def parse_jsonl(stdout: bytes):
    text = stdout.decode("utf-8")
    if text == "":
        return []
    assert text.endswith("\n"), "output must end with a trailing newline"
    lines = text.split("\n")[:-1]
    return [json.loads(line) for line in lines]
