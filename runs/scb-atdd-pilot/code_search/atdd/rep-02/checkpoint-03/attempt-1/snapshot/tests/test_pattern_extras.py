"""Extra checks for pattern rules beyond the acceptance suite."""
import json
import subprocess
import sys
from pathlib import Path

PROGRAM = Path(__file__).resolve().parents[1] / "code_search.py"


def run(tmp_path, files, rules):
    root = tmp_path / "r"
    for rel, content in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content, encoding="utf-8")
    rp = tmp_path / "rules.json"
    rp.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run([sys.executable, str(PROGRAM), str(root), "--rules", str(rp)],
                          capture_output=True, text=True)


def test_optional_metavariable_with_separator(tmp_path):
    proc = run(tmp_path, {"a.py": "foo(1, 2)\nfoo(2)\n"},
               [{"id": "o", "kind": "pattern", "pattern": "foo($A?, $B)"}])
    got = [json.loads(l) for l in proc.stdout.splitlines()]
    assert [(o["match"], sorted(o["captures"])) for o in got] == [
        ("foo(1, 2)", ["$A", "$B"]), ("foo(2)", ["$B"])]


def test_multi_statement_pattern(tmp_path):
    proc = run(tmp_path, {"a.py": "x = 1\n# c\ny = x\n"},
               [{"id": "s", "kind": "pattern", "pattern": "$V = 1\n$W = $V"}])
    got = [json.loads(l) for l in proc.stdout.splitlines()]
    assert [o["match"] for o in got] == ["x = 1\n# c\ny = x"]


def test_unparseable_pattern_is_rejected(tmp_path):
    proc = run(tmp_path, {"a.py": "x\n"},
               [{"id": "b", "kind": "pattern", "pattern": "(((", "languages": ["python"]}])
    assert proc.returncode != 0
    assert proc.stdout == ""
