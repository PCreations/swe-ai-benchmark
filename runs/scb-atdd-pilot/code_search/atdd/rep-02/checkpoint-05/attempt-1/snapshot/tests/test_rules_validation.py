import json
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAM = Path(__file__).resolve().parents[1] / "code_search.py"


def run(tmp_path, rules):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_path)],
        capture_output=True, text=True,
    )


@pytest.mark.parametrize("rules", [
    {"id": "a", "kind": "exact", "pattern": "x"},                       # not an array
    [{"id": "", "kind": "exact", "pattern": "x"}],                       # empty id
    [{"id": "a", "kind": "fuzzy", "pattern": "x"}],                      # bad kind
    [{"id": "a", "kind": "exact", "pattern": ""}],                       # empty pattern
    [{"id": "a", "kind": "exact", "pattern": "x", "languages": ["js"]}],  # bad language
    [{"id": "a", "kind": "regex", "pattern": "(", "regex_flags": []}],   # bad regex
    [{"id": "a", "kind": "regex", "pattern": "x", "regex_flags": ["x"]}],  # bad flag
    [{"id": "a", "kind": "exact", "pattern": "x"}, {"id": "a", "kind": "exact", "pattern": "y"}],
])
def test_invalid_rules_fail_without_stdout(tmp_path, rules):
    proc = run(tmp_path, rules)
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert proc.stderr
