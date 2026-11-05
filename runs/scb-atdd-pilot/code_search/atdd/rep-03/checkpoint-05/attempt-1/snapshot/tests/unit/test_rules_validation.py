import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "code_search.py"

BAD_RULES = [
    {"not": "a list"},
    [{"id": "", "kind": "exact", "pattern": "x"}],
    [{"id": "r", "kind": "fuzzy", "pattern": "x"}],
    [{"id": "r", "kind": "exact", "pattern": ""}],
    [{"id": "r", "kind": "exact", "pattern": "x", "languages": ["kotlin"]}],
    [{"id": "r", "kind": "regex", "pattern": "x", "regex_flags": ["x"]}],
    [{"id": "r", "kind": "regex", "pattern": "("}],
    [{"id": "r", "kind": "exact", "pattern": "x"}, {"id": "r", "kind": "exact", "pattern": "y"}],
]


@pytest.mark.parametrize("rules", BAD_RULES)
def test_invalid_rules_exit_nonzero_with_no_stdout(tmp_path, rules):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "a.py").write_text("x y\n")
    rf = tmp_path / "rules.json"
    rf.write_text(json.dumps(rules))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path / "repo"), "--rules", str(rf)],
        capture_output=True,
    )
    assert proc.returncode != 0
    assert proc.stdout == b""
