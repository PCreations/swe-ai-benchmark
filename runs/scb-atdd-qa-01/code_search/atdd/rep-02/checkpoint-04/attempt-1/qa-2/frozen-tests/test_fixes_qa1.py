"""QA round 1 regressions for checkpoint 4 (fixes, selectors, output normalization).

The checkpoint 4 normalization orders every emitted line by
(file, start.line, start.col, rule_id) and, on a tie, the match line before
the fix line. The end position is NOT a sort key: two lines starting at the
same position are ordered by rule_id even if the alphabetically-first rule
produced the longer match.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path, *flags):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file), *flags],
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


def key(o):
    return ("fix" if o.get("event") == "fix" else "match", o["rule_id"], o["file"], o["start"], o["end"])


# ------------------------------------------------------------ output ordering raw

def test_output_ordering_rule_id_before_end(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo()\n")
    rules = [
        {"id": "zzz", "kind": "exact", "pattern": "foo", "languages": ["python"]},
        {
            "id": "aaa",
            "kind": "pattern",
            "pattern": "foo()",
            "languages": ["python"],
            "fix": {"kind": "replace", "template": "bar()"},
        },
    ]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    assert [key(o) for o in results] == [
        ("match", "aaa", "a.py", pos(1, 1), pos(1, 6)),
        ("fix", "aaa", "a.py", pos(1, 1), pos(1, 6)),
        ("match", "zzz", "a.py", pos(1, 1), pos(1, 4)),
    ]
    assert results[1]["replacement"] == "bar()"


def test_output_ordering_rule_id_before_end_apply(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo()\n")
    rules = [
        {
            "id": "zzz",
            "kind": "exact",
            "pattern": "foo",
            "languages": ["python"],
            "fix": {"kind": "replace", "template": "baz"},
        },
        {
            "id": "aaa",
            "kind": "pattern",
            "pattern": "foo()",
            "languages": ["python"],
            "fix": {"kind": "replace", "template": "bar()"},
        },
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert [(key(o), o.get("applied"), o.get("skipped_reason")) for o in results] == [
        (("match", "aaa", "a.py", pos(1, 1), pos(1, 6)), None, None),
        (("fix", "aaa", "a.py", pos(1, 1), pos(1, 6)), True, None),
        (("match", "zzz", "a.py", pos(1, 1), pos(1, 4)), None, None),
        (("fix", "zzz", "a.py", pos(1, 1), pos(1, 4)), False, "overlap"),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "bar()\n"


# ------------------------------------------------------------ fix literal dollar

def test_fix_literal_dollar_ordering_longer_match_first_rule(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", '$("div").hide();\n')
    rules = [
        {
            "id": "b-call",
            "kind": "pattern",
            "pattern": "$$($S)",
            "languages": ["javascript"],
            "fix": {"kind": "replace", "template": "jQuery($S)"},
        },
        {
            "id": "a-hide",
            "kind": "pattern",
            "pattern": "$$($S).hide()",
            "languages": ["javascript"],
            "fix": {"kind": "replace", "template": "$$($S).css(\"display\", \"none\")"},
        },
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert [(key(o), o.get("applied"), o.get("skipped_reason")) for o in results] == [
        (("match", "a-hide", "a.js", pos(1, 1), pos(1, 16)), None, None),
        (("fix", "a-hide", "a.js", pos(1, 1), pos(1, 16)), True, None),
        (("match", "b-call", "a.js", pos(1, 1), pos(1, 9)), None, None),
        (("fix", "b-call", "a.js", pos(1, 1), pos(1, 9)), False, "overlap"),
    ]
    assert results[1]["replacement"] == '$("div").css("display", "none")'
    assert (repo / "a.js").read_text(encoding="utf-8") == '$("div").css("display", "none");\n'


# ------------------------------------------------------------ checkpoint 3: language filtering

def test_cp3_language_filtering_same_start_ordered_by_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(1)\n")
    write(repo / "b.js", "foo(1);\n")
    write(repo / "c.cpp", "void f() {\n  foo(1);\n}\n")
    rules = [
        {"id": "b-name", "kind": "exact", "pattern": "foo", "languages": ["javascript", "cpp"]},
        {"id": "a-call", "kind": "pattern", "pattern": "foo($X)", "languages": ["javascript", "cpp"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["rule_id"], r["file"], r["language"], r["start"], r["end"]) for r in results] == [
        ("a-call", "b.js", "javascript", pos(1, 1), pos(1, 7)),
        ("b-name", "b.js", "javascript", pos(1, 1), pos(1, 4)),
        ("a-call", "c.cpp", "cpp", pos(2, 3), pos(2, 9)),
        ("b-name", "c.cpp", "cpp", pos(2, 3), pos(2, 6)),
    ]


# ------------------------------------------------------------ checkpoint 3: literal dollar sign

def test_cp3_literal_dollar_same_start_ordered_by_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", '$("div").hide();\n')
    rules = [
        {"id": "jq-z", "kind": "pattern", "pattern": "$$($S)", "languages": ["javascript"]},
        {"id": "jq-a", "kind": "pattern", "pattern": "$$($S).hide()", "languages": ["javascript"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["rule_id"], r["start"], r["end"], r["match"]) for r in results] == [
        ("jq-a", pos(1, 1), pos(1, 16), '$("div").hide()'),
        ("jq-z", pos(1, 1), pos(1, 9), '$("div")'),
    ]


# ------------------------------------------------------------ checkpoint 3: optional metavar

def test_cp3_optional_metavar_same_start_ordered_by_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "function f() { return; }\nfunction g(a) { return a; }\n")
    rules = [
        {"id": "z-kw", "kind": "exact", "pattern": "return", "languages": ["javascript"]},
        {"id": "a-ret", "kind": "pattern", "pattern": "return $X?", "languages": ["javascript"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["rule_id"], r["start"], r["end"]) for r in results] == [
        ("a-ret", pos(1, 16), pos(1, 23)),
        ("z-kw", pos(1, 16), pos(1, 22)),
        ("a-ret", pos(2, 17), pos(2, 26)),
        ("z-kw", pos(2, 17), pos(2, 23)),
    ]
    assert results[0]["captures"] == {}
    assert results[2]["captures"]["$X"]["text"] == "a"
