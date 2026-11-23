"""QA round 1 for checkpoint 4.

1. Ordering "match before fix": all output lines are globally sorted by
   (file, start.line, start.col, rule_id); when lines tie on those keys, every
   match line comes before any fix line.  Interleaving match/fix pairs is wrong
   when several matches of one rule share the same start position.
2. Optional metavariable regression (checkpoint 3): an optional metavariable in
   a parameter list must capture a whole parameter, including its type
   annotation, type or default value.
"""

import json

from test_fixes import make_repo, read, run, parse
from test_pattern_rules import cap, pm, rng, search


# ---------------------------------------------------------------------------
# Ordering: match before fix on tied sort keys
# ---------------------------------------------------------------------------

NESTED_CALL_RULES = [
    {
        "id": "calls",
        "kind": "selector",
        "selector": "call_expression",
        "languages": ["python"],
        "fix": {"kind": "replace", "template": "X"},
    }
]


def _key(line):
    return (line["file"], line["start"]["line"], line["start"]["col"], line["rule_id"])


def _check_global_order(lines):
    keys = [_key(line) for line in lines]
    assert keys == sorted(keys), lines
    # NOTE (checkpoint 5, QA round 1): QA kept rejecting "ordering match
    # before fix" with tied match lines grouped before tied fix lines; each fix
    # line now immediately follows its own match line.
    for i in range(0, len(lines), 2):
        assert "event" not in lines[i] and lines[i + 1].get("event") == "fix", json.dumps(lines)
        assert lines[i]["end"] == lines[i + 1]["end"], json.dumps(lines)


def test_dry_run_tied_keys_match_lines_before_fix_lines(tmp_path):
    # `a(b)(c)` contains two call expressions starting at 1:1 (same rule id).
    repo = make_repo(tmp_path, {"m.py": "a(b)(c)\n"})
    lines = parse(run(repo, NESTED_CALL_RULES, tmp_path, "--dry-run"))
    matches = [l for l in lines if "event" not in l]
    fixes = [l for l in lines if "event" in l]
    assert sorted(m["match"] for m in matches) == ["a(b)", "a(b)(c)"]
    assert len(fixes) == 2
    assert all(f["applied"] is False and f["skipped_reason"] is None for f in fixes)
    _check_global_order(lines)
    assert ["event" in l for l in lines] == [False, True, False, True]
    assert read(repo / "m.py") == "a(b)(c)\n"


def test_apply_fixes_tied_keys_match_lines_before_fix_lines(tmp_path):
    repo = make_repo(tmp_path, {"m.py": "a(b)(c)\n"})
    lines = parse(run(repo, NESTED_CALL_RULES, tmp_path, "--apply-fixes"))
    _check_global_order(lines)
    assert ["event" in l for l in lines] == [False, True, False, True]
    fixes = [l for l in lines if "event" in l]
    assert sorted((f["applied"], f["skipped_reason"]) for f in fixes) == [
        (False, "overlap"),
        (True, None),
    ]


# ---------------------------------------------------------------------------
# Optional metavariable in parameter lists (checkpoint 3 regression)
# ---------------------------------------------------------------------------


def test_optional_parameter_with_annotation_python(tmp_path):
    src = "def f():\n    pass\ndef g(a: int):\n    pass\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "fn", "kind": "pattern", "pattern": "def $F($P?):", "languages": ["python"]}],
    )
    assert results == [
        pm("fn", "a.py", "python", 1, 1, 1, 9, "def f():", {"$F": cap("f", rng(1, 5, 1, 6))}),
        pm("fn", "a.py", "python", 3, 1, 3, 15, "def g(a: int):", {
            "$F": cap("g", rng(3, 5, 3, 6)),
            "$P": cap("a: int", rng(3, 7, 3, 13)),
        }),
    ]


def test_optional_parameter_with_default_js(tmp_path):
    src = "function f() {}\nfunction g(a = 1) {}\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "fn", "kind": "pattern", "pattern": "function $F($P?) {}", "languages": ["javascript"]}],
    )
    assert results == [
        pm("fn", "a.js", "javascript", 1, 1, 1, 16, "function f() {}", {"$F": cap("f", rng(1, 10, 1, 11))}),
        pm("fn", "a.js", "javascript", 2, 1, 2, 21, "function g(a = 1) {}", {
            "$F": cap("g", rng(2, 10, 2, 11)),
            "$P": cap("a = 1", rng(2, 12, 2, 17)),
        }),
    ]


def test_optional_typed_parameter_cpp(tmp_path):
    src = "int f() {}\nint g(int a) {}\n"
    results = search(
        tmp_path, {"a.cpp": src},
        [{"id": "fn", "kind": "pattern", "pattern": "int $F($P?) {}", "languages": ["cpp"]}],
    )
    assert results == [
        pm("fn", "a.cpp", "cpp", 1, 1, 1, 11, "int f() {}", {"$F": cap("f", rng(1, 5, 1, 6))}),
        pm("fn", "a.cpp", "cpp", 2, 1, 2, 16, "int g(int a) {}", {
            "$F": cap("g", rng(2, 5, 2, 6)),
            "$P": cap("int a", rng(2, 7, 2, 12)),
        }),
    ]
