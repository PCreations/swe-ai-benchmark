"""QA round 1 regressions for checkpoint 3 (pattern rules)."""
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


# ------------------------------------------------------------ optional metavar

def test_optional_metavariable_js_return_statement(tmp_path):
    # `return $X?` is valid JS; it must match `return;` and `return a;`.
    repo = tmp_path / "repo"
    write(repo / "a.js", "function f() { return; }\nfunction g(a) { return a; }\n")
    rules = [{"id": "ret", "kind": "pattern", "pattern": "return $X?", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["start"], r["captures"]) for r in results] == [
        (pos(1, 16), {}),
        (pos(2, 17), {"$X": {"text": "a", "ranges": [{"start": pos(2, 24), "end": pos(2, 25)}]}}),
    ]


def test_optional_metavariable_cpp_initializer(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.cpp", "void f() {\n  int q = 1;\n  int r;\n}\n")
    rules = [{"id": "decl", "kind": "pattern", "pattern": "int $A = $B?;", "languages": ["cpp"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["start"], sorted(r["captures"])) for r in results] == [
        (pos(2, 3), ["$A", "$B"]),
        (pos(3, 3), ["$A"]),
    ]
    assert results[1]["captures"]["$A"]["text"] == "r"


# ------------------------------------------------------------ default languages include cpp

def test_default_languages_multi_statement_pattern_includes_cpp(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "a = 1;\nb = 2;\n")
    write(repo / "b.js", "a = 1;\nb = 2;\n")
    write(repo / "c.cpp", "void f() {\n  a = 1;\n  b = 2;\n}\n")
    rules = [{"id": "two", "kind": "pattern", "pattern": "a = $X;\nb = $Y;"}]
    results = parse(run(repo, rules, tmp_path))
    langs = [(r["file"], r["language"]) for r in results]
    assert ("c.cpp", "cpp") in langs
    assert langs == [("a.py", "python"), ("b.js", "javascript"), ("c.cpp", "cpp")]
    cpp = results[2]
    assert cpp["start"] == pos(2, 3)
    assert cpp["captures"]["$X"]["text"] == "1"
    assert cpp["captures"]["$Y"]["text"] == "2"


# ------------------------------------------------------------ language filtering

def test_language_filtering_js_and_cpp_only(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "def f(a):\n    return a\n")
    write(repo / "b.js", "function f(a) { return a; }\n")
    write(repo / "c.cpp", "int f(int a) { return a; }\n")
    rules = [{"id": "ret", "kind": "pattern", "pattern": "return $X", "languages": ["javascript", "cpp"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["file"], r["language"], r["start"]) for r in results] == [
        ("b.js", "javascript", pos(1, 17)),
        ("c.cpp", "cpp", pos(1, 16)),
    ]


# ------------------------------------------------------------ literal dollar sign

def test_literal_dollar_rule_for_python_does_not_fail(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", 'price = "$5"\n')
    write(repo / "b.js", '$("div");\n')
    rules = [
        {"id": "jq-py", "kind": "pattern", "pattern": "$$($SEL)", "languages": ["python"]},
        {"id": "jq-js", "kind": "pattern", "pattern": "$$($SEL)", "languages": ["javascript"]},
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    results = parse(proc)
    assert [(r["rule_id"], r["file"], r["match"]) for r in results] == [("jq-js", "b.js", '$("div")')]


def test_literal_dollar_in_js_identifier_declaration(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "let $el = 1;\nlet el = 2;\n")
    rules = [{"id": "d", "kind": "pattern", "pattern": "let $$el = $V", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert len(results) == 1
    assert results[0]["start"] == pos(1, 1)
    assert results[0]["captures"]["$V"]["text"] == "1"


# ------------------------------------------------------------ same start ordering

def test_same_start_ordering_with_multi_statement_patterns(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "a = 1\nb = 2\nc = 3\n")
    rules = [
        {"id": "b_long", "kind": "pattern", "pattern": "a = $P\nb = $Q", "languages": ["python"]},
        {"id": "short", "kind": "pattern", "pattern": "a = $X", "languages": ["python"]},
        {"id": "a_long", "kind": "pattern", "pattern": "a = $X\nb = $Y", "languages": ["python"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    # Checkpoint 4 normalization: file, start.line, start.col, rule_id (end is
    # not a sort key). Previously expected ["short", "a_long", "b_long"].
    assert [r["rule_id"] for r in results] == ["a_long", "b_long", "short"]
    assert [(r["start"], r["end"]) for r in results] == [
        (pos(1, 1), pos(2, 6)),
        (pos(1, 1), pos(2, 6)),
        (pos(1, 1), pos(1, 6)),
    ]
    assert results[0]["match"] == "a = 1\nb = 2"
    assert results[0]["captures"] == {
        "$X": {"text": "1", "ranges": [{"start": pos(1, 5), "end": pos(1, 6)}]},
        "$Y": {"text": "2", "ranges": [{"start": pos(2, 5), "end": pos(2, 6)}]},
    }
