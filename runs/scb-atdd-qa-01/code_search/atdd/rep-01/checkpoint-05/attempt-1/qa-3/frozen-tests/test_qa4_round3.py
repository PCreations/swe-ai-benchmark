"""QA round 3 for checkpoint 4.

1. Ordering "match before fix": lines are sorted by (file, start.line,
   start.col, rule_id) and on ties match lines precede fix lines.  Among
   same-rule matches sharing a start position, the order of match lines is the
   one established in earlier checkpoints (end position ascending: the inner,
   shorter match first), so --dry-run / --apply-fixes print match lines in the
   same relative order as a plain search.
   (Checkpoint 5, QA round 1: each fix line now directly follows its own
   match line, since grouping tied match lines before tied fix lines was
   still rejected by QA.)  Fixes are processed in that same
   order: the inner fix is applied, the enclosing one is skipped as overlapping.
2. Optional metavariable (checkpoint 3 regression): a trailing comma in the
   argument list, and a JS `catch` clause whose binding is absent.
"""

from test_fixes import make_repo, read, run, parse, mt, fx
from test_pattern_rules import cap, pm, rng, search


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------

CALL_RULES = [
    {
        "id": "calls",
        "kind": "selector",
        "selector": "call_expression",
        "languages": ["python"],
        "fix": {"kind": "replace", "template": "X"},
    }
]


def test_dry_run_tied_matches_keep_plain_search_order(tmp_path):
    repo = make_repo(tmp_path, {"m.py": "a(b)(c)\n"})
    plain = parse(run(repo, CALL_RULES, tmp_path))
    lines = parse(run(repo, CALL_RULES, tmp_path, "--dry-run"))
    assert [l for l in lines if "event" not in l] == plain
    assert lines == [
        mt("calls", "m.py", "python", 1, 1, 1, 5, "a(b)"),
        fx("calls", "m.py", "python", 1, 1, 1, 5, "X", False),
        mt("calls", "m.py", "python", 1, 1, 1, 8, "a(b)(c)"),
        fx("calls", "m.py", "python", 1, 1, 1, 8, "X", False),
    ]
    assert read(repo / "m.py") == "a(b)(c)\n"


def test_apply_tied_inner_fix_applied_outer_skipped(tmp_path):
    repo = make_repo(tmp_path, {"m.py": "a(b)(c)\n"})
    lines = parse(run(repo, CALL_RULES, tmp_path, "--apply-fixes"))
    assert lines == [
        mt("calls", "m.py", "python", 1, 1, 1, 5, "a(b)"),
        fx("calls", "m.py", "python", 1, 1, 1, 5, "X", True),
        mt("calls", "m.py", "python", 1, 1, 1, 8, "a(b)(c)"),
        fx("calls", "m.py", "python", 1, 1, 1, 8, "X", False, "overlap"),
    ]
    assert read(repo / "m.py") == "X(c)\n"


# ---------------------------------------------------------------------------
# Optional metavariables (checkpoint 3 regression)
# ---------------------------------------------------------------------------


def test_optional_argument_multiline_trailing_comma_python(tmp_path):
    src = "foo(\n    1,\n)\nfoo(\n    1,\n    2,\n)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "opt", "kind": "pattern", "pattern": "foo($A, $B?)", "languages": ["python"]}],
    )
    assert results == [
        pm("opt", "a.py", "python", 1, 1, 3, 2, "foo(\n    1,\n)", {"$A": cap("1", rng(2, 5, 2, 6))}),
        pm("opt", "a.py", "python", 4, 1, 7, 2, "foo(\n    1,\n    2,\n)", {
            "$A": cap("1", rng(5, 5, 5, 6)),
            "$B": cap("2", rng(6, 5, 6, 6)),
        }),
    ]


def test_optional_argument_trailing_comma_js(tmp_path):
    src = "foo(1,);\nfoo(1, 2,);\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "opt", "kind": "pattern", "pattern": "foo($A, $B?)", "languages": ["javascript"]}],
    )
    assert results == [
        pm("opt", "a.js", "javascript", 1, 1, 1, 8, "foo(1,)", {"$A": cap("1", rng(1, 5, 1, 6))}),
        pm("opt", "a.js", "javascript", 2, 1, 2, 11, "foo(1, 2,)", {
            "$A": cap("1", rng(2, 5, 2, 6)),
            "$B": cap("2", rng(2, 8, 2, 9)),
        }),
    ]


def test_optional_catch_binding_js(tmp_path):
    src = "try {} catch {}\ntry {} catch (e) {}\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "c", "kind": "pattern", "pattern": "catch ($E?) {}", "languages": ["javascript"]}],
    )
    assert results == [
        pm("c", "a.js", "javascript", 1, 8, 1, 16, "catch {}", {}),
        pm("c", "a.js", "javascript", 2, 8, 2, 20, "catch (e) {}", {"$E": cap("e", rng(2, 15, 2, 16))}),
    ]
