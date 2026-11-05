"""Extra checks for Rust/Java/Go/Haskell support beyond the acceptance suite."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(tmp_path, files, rules):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, src in files.items():
        (repo / name).write_text(src, encoding="utf-8")
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(ROOT / "code_search.py"), str(repo),
                           "--rules", str(rules_path)], capture_output=True, check=True)
    return [json.loads(l) for l in proc.stdout.decode().splitlines()]


def test_haskell_function_selector_ignores_function_types(tmp_path):
    out = run(tmp_path, {"a.hs": "f :: Int -> Int\nf x = x\n"},
              [{"id": "fn", "kind": "selector", "selector": "function_declaration"}])
    assert [o["match"] for o in out] == ["f x = x"]


def test_haskell_call_selector_reports_outermost_application(tmp_path):
    out = run(tmp_path, {"a.hs": "y = foo 1 2\n"},
              [{"id": "c", "kind": "selector", "selector": "call_expression"}])
    assert [o["match"] for o in out] == ["foo 1 2"]


def test_sole_metavariable_captures_argument_sequence_in_java(tmp_path):
    src = "class A { void f() { log(1, 2); } }\n"
    out = run(tmp_path, {"A.java": src},
              [{"id": "p", "kind": "pattern", "pattern": "log($ARGS)"}])
    assert [(o["match"], o["captures"]["$ARGS"]["text"]) for o in out] == [("log(1, 2)", "1, 2")]


def test_java_constant_declaration_requires_final(tmp_path):
    src = "class A { static final int K = 1; int j = 2; }\n"
    out = run(tmp_path, {"A.java": src},
              [{"id": "k", "kind": "selector", "selector": "constant_declaration"}])
    assert [o["match"] for o in out] == ["static final int K = 1;"]
