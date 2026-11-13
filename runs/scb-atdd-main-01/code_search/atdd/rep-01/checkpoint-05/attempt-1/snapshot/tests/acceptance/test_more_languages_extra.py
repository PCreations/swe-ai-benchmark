"""Extra checks for the Rust/Java/Go/Haskell support (pattern wrappers and selectors)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"


def run(tmp_path, files, rules):
    repo = tmp_path / "repo"
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    rf = tmp_path / "rules.json"
    rf.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(SCRIPT), str(repo), "--rules", str(rf)],
                          capture_output=True, timeout=50)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(l) for l in proc.stdout.decode().splitlines()]


def test_go_statement_pattern(tmp_path):
    src = "package main\nfunc f() error {\n\tif err != nil {\n\t\treturn err\n\t}\n\treturn nil\n}\n"
    out = run(tmp_path, {"a.go": src},
              [{"id": "e", "kind": "pattern", "languages": ["go"], "pattern": "if err != nil { return err }"}])
    assert [(r["start"]["line"], r["end"]["line"]) for r in out] == [(3, 5)]


def test_old_language_arity_unchanged_new_language_list_capture(tmp_path):
    files = {"a.js": "foo(1, 2);\n", "b.go": "package main\nfunc f() { foo(1, 2) }\n"}
    out = run(tmp_path, files, [{"id": "f", "kind": "pattern", "pattern": "foo($A)"}])
    assert [(r["file"], r["captures"]["$A"]["text"]) for r in out] == [("b.go", "1, 2")]


def test_rust_let_statement_and_macro_list(tmp_path):
    src = "fn f() { let v = vec![1, 2]; }\n"
    out = run(tmp_path, {"a.rs": src},
              [{"id": "l", "kind": "pattern", "languages": ["rust"], "pattern": "let $V = vec![$X];"}])
    assert len(out) == 1
    assert out[0]["captures"]["$X"]["text"] == "1, 2"
    assert out[0]["match"] == "let v = vec![1, 2];"


def test_selectors_new_languages(tmp_path):
    files = {
        "A.java": "class A { void f() { if (x == null) { throw new E(); } } }\n",
        "b.rs": "impl S { fn m(&self) {} }\n",
        "c.hs": "f x = if x then 1 else 0\n",
    }
    out = run(tmp_path, files, [
        {"id": "m", "kind": "selector", "selector": "method_declaration"},
        {"id": "t", "kind": "selector", "selector": "throw_statement"},
        {"id": "i", "kind": "selector", "selector": "if_statement", "languages": ["haskell"]},
    ])
    assert [(r["rule_id"], r["file"], r["match"]) for r in out] == [
        ("m", "A.java", "void f() { if (x == null) { throw new E(); } }"),
        ("t", "A.java", "throw new E();"),
        ("m", "b.rs", "fn m(&self) {}"),
        ("i", "c.hs", "if x then 1 else 0"),
    ]
