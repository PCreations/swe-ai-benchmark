"""QA round 2 regressions for checkpoint 3 (pattern rules)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file)],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    return [json.loads(l) for l in out.splitlines() if l]


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def pos(line, col):
    return {"line": line, "col": col}


def summary(results):
    return [(r["rule_id"], r["file"], r["language"], r["start"], r["end"], r["match"]) for r in results]


def caps(r):
    return {k: v["text"] for k, v in r["captures"].items()}


# ------------------------------------------------------------ optional metavar

def test_optional_metavariable_inside_wrapper_nodes(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "class Foo:\n    pass\nclass Bar(Base):\n    pass\nfoo(1, k=2)\nfoo(1)\n")
    write(repo / "b.js", "class K extends B {}\nclass L {}\n")
    rules = [
        {"id": "cls", "kind": "pattern", "pattern": "class $C($B?):\n    pass", "languages": ["python"]},
        {"id": "kw", "kind": "pattern", "pattern": "foo($A, k=$K?)", "languages": ["python"]},
        {"id": "jscls", "kind": "pattern", "pattern": "class $C extends $B? {}", "languages": ["javascript"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["rule_id"], r["file"], r["start"]["line"], caps(r)) for r in results] == [
        ("cls", "a.py", 1, {"$C": "Foo"}),
        ("cls", "a.py", 3, {"$B": "Base", "$C": "Bar"}),
        ("kw", "a.py", 5, {"$A": "1", "$K": "2"}),
        ("kw", "a.py", 6, {"$A": "1"}),
        ("jscls", "b.js", 1, {"$B": "B", "$C": "K"}),
        ("jscls", "b.js", 2, {"$C": "L"}),
    ]


def test_optional_metavariable_with_terminator_in_cpp(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.cpp", "void m() {\n  foo(a);\n  foo(a, b);\n}\n")
    rules = [{"id": "o", "kind": "pattern", "pattern": "foo($A, $B?);", "languages": ["cpp"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["start"], r["end"], r["match"], caps(r)) for r in results] == [
        (pos(2, 3), pos(2, 10), "foo(a);", {"$A": "a"}),
        (pos(3, 3), pos(3, 13), "foo(a, b);", {"$A": "a", "$B": "b"}),
    ]


# ------------------------------------------------------------ default languages include cpp

def test_default_languages_cpp_include_directive(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.cpp", "#include <vector>\n#include \"foo.h\"\nint x;\n")
    write(repo / "b.py", "import os\n")
    rules = [
        {"id": "inc", "kind": "pattern", "pattern": "#include $H"},
        {"id": "sys", "kind": "pattern", "pattern": "#include <$H>"},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert summary(results) == [
        ("inc", "a.cpp", "cpp", pos(1, 1), pos(1, 18), "#include <vector>"),
        ("sys", "a.cpp", "cpp", pos(1, 1), pos(1, 18), "#include <vector>"),
        ("inc", "a.cpp", "cpp", pos(2, 1), pos(2, 17), "#include \"foo.h\""),
    ]
    assert results[1]["captures"] == {
        "$H": {"text": "vector", "ranges": [{"start": pos(1, 11), "end": pos(1, 17)}]}
    }


# ------------------------------------------------------------ language filtering

def test_language_filtering_cpp_statement_pattern_includes_semicolon(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "delete(p)\n")
    write(repo / "b.js", "delete p.x;\n")
    write(repo / "c.cpp", "void m(int *p) {\n  delete p;\n  return;\n}\n")
    rules = [{"id": "del", "kind": "pattern", "pattern": "delete $P;", "languages": ["cpp"]}]
    results = parse(run(repo, rules, tmp_path))
    assert summary(results) == [("del", "c.cpp", "cpp", pos(2, 3), pos(2, 12), "delete p;")]


# ------------------------------------------------------------ literal dollar sign

def test_literal_dollar_with_terminated_statement(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "b.js", "$(\"#id\").hide();\n")
    write(repo / "c.cpp", "void m() {\n  printf(\"$%d\", n);\n}\n")
    rules = [
        {"id": "jq", "kind": "pattern", "pattern": "$$($S).hide();"},
        {"id": "pf", "kind": "pattern", "pattern": "printf(\"$$%d\", $N);"},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert summary(results) == [
        ("jq", "b.js", "javascript", pos(1, 1), pos(1, 17), "$(\"#id\").hide();"),
        ("pf", "c.cpp", "cpp", pos(2, 3), pos(2, 20), "printf(\"$%d\", n);"),
    ]
