"""QA round 1 for checkpoint 5.

1. Ordering "match before fix" (checkpoint 4 regression): every fix event line
   is printed immediately after the match line it belongs to (match, fix,
   match, fix, ...), also when several matches share the same sort keys
   (file, start.line, start.col, rule_id).  Grouping all tied match lines
   before all tied fix lines (match, match, fix, fix) is wrong.
2. Optional metavariable (checkpoint 3 regression): each optional occurrence
   may be absent independently; with `foo($A?, $A?)` the call `foo(1)` matches
   (one occurrence present, the other absent).
"""

from test_fixes import make_repo, read, run, parse
from test_pattern_rules import cap, pm, rng, search


CALL_RULES = [
    {
        "id": "calls",
        "kind": "selector",
        "selector": "call_expression",
        "languages": ["python"],
        "fix": {"kind": "replace", "template": "X"},
    }
]


def _assert_each_fix_follows_its_match(lines):
    assert len(lines) % 2 == 0, lines
    for i in range(0, len(lines), 2):
        m, f = lines[i], lines[i + 1]
        assert "event" not in m, lines
        assert f.get("event") == "fix", lines
        for k in ("rule_id", "file", "language", "start", "end"):
            assert m[k] == f[k], lines


def test_dry_run_fix_line_directly_follows_its_match_on_tied_keys(tmp_path):
    repo = make_repo(tmp_path, {"m.py": "a(b)(c)\n"})
    lines = parse(run(repo, CALL_RULES, tmp_path, "--dry-run"))
    assert sorted(l["match"] for l in lines if "event" not in l) == ["a(b)", "a(b)(c)"]
    assert len(lines) == 4
    _assert_each_fix_follows_its_match(lines)
    assert read(repo / "m.py") == "a(b)(c)\n"


def test_apply_fix_line_directly_follows_its_match_on_tied_keys(tmp_path):
    repo = make_repo(tmp_path, {"m.py": "a(b)(c)\n"})
    lines = parse(run(repo, CALL_RULES, tmp_path, "--apply-fixes"))
    assert len(lines) == 4
    _assert_each_fix_follows_its_match(lines)
    fixes = [l for l in lines if "event" in l]
    assert sorted((f["applied"], f["skipped_reason"]) for f in fixes) == [
        (False, "overlap"),
        (True, None),
    ]


def test_dry_run_interleaving_with_several_rules_and_files(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "f(g(x))\n", "b.py": "h(1)(2)\n"})
    rules = CALL_RULES + [
        {"id": "exact-f", "kind": "exact", "pattern": "f(", "fix": {"kind": "replace", "template": "F("}},
    ]
    plain = parse(run(repo, rules, tmp_path))
    lines = parse(run(repo, rules, tmp_path, "--dry-run"))
    _assert_each_fix_follows_its_match(lines)
    # NOTE (checkpoint 5, QA round 2): match lines follow the plain-search
    # order (file, start, end, rule id), see test_qa5_round2.py.
    assert [l for l in lines if "event" not in l] == plain
    keys = [(l["file"], l["start"]["line"], l["start"]["col"]) for l in lines]
    assert keys == sorted(keys)
    assert len(lines) == 2 * 5


def test_optional_metavar_repeated_optional_occurrences(tmp_path):
    src = "foo()\nfoo(1)\nfoo(1, 1)\nfoo(1, 2)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "rep", "kind": "pattern", "pattern": "foo($A?, $A?)", "languages": ["python"]}],
    )
    assert results == [
        pm("rep", "a.py", "python", 1, 1, 1, 6, "foo()", {}),
        pm("rep", "a.py", "python", 2, 1, 2, 7, "foo(1)", {"$A": cap("1", rng(2, 5, 2, 6))}),
        pm("rep", "a.py", "python", 3, 1, 3, 10, "foo(1, 1)", {
            "$A": cap("1", rng(3, 5, 3, 6), rng(3, 8, 3, 9)),
        }),
    ]


def test_optional_metavar_repeated_optional_occurrences_js(tmp_path):
    src = "foo();\nfoo(a);\nfoo(a, a);\nfoo(a, b);\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "rep", "kind": "pattern", "pattern": "foo($A?, $A?)", "languages": ["javascript"]}],
    )
    assert [r["match"] for r in results] == ["foo()", "foo(a)", "foo(a, a)"]
    assert results[1]["captures"] == {"$A": cap("a", rng(2, 5, 2, 6))}
