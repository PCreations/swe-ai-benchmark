"""QA round 1: optional metavariable (`$X?`) acceptance scenarios."""

from test_pattern_rules import cap, pm, pos, rng, search


def test_optional_metavar_matches_python_keyword_argument(tmp_path):
    # `$B?` is an argument-position element; a keyword argument is a single
    # argument, so it must be captured when present.
    src = 'print("a")\nprint("a", end="")\n'
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "opt", "kind": "pattern", "pattern": "print($A, $B?)", "languages": ["python"]}],
    )
    assert results == [
        pm("opt", "a.py", "python", 1, 1, 1, 11, 'print("a")', {"$A": cap('"a"', rng(1, 7, 1, 10))}),
        pm("opt", "a.py", "python", 2, 1, 2, 19, 'print("a", end="")', {
            "$A": cap('"a"', rng(2, 7, 2, 10)),
            "$B": cap('end=""', rng(2, 12, 2, 18)),
        }),
    ]


def test_required_metavar_keyword_argument(tmp_path):
    src = "foo(1, b=2)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "kw", "kind": "pattern", "pattern": "foo($A, $B)", "languages": ["python"]}],
    )
    assert results == [
        pm("kw", "a.py", "python", 1, 1, 1, 12, "foo(1, b=2)", {
            "$A": cap("1", rng(1, 5, 1, 6)),
            "$B": cap("b=2", rng(1, 8, 1, 11)),
        }),
    ]


def test_optional_occurrence_does_not_make_required_occurrence_optional(tmp_path):
    # `$A` is required in the first position; only the second occurrence is optional.
    src = "foo();\nfoo(a);\nfoo(a, a);\nfoo(a, b);\n"
    results = search(
        tmp_path, {"b.js": src},
        [{"id": "rep", "kind": "pattern", "pattern": "foo($A, $A?)", "languages": ["javascript"]}],
    )
    assert results == [
        pm("rep", "b.js", "javascript", 2, 1, 2, 7, "foo(a)", {"$A": cap("a", rng(2, 5, 2, 6))}),
        pm("rep", "b.js", "javascript", 3, 1, 3, 10, "foo(a, a)", {
            "$A": cap("a", rng(3, 5, 3, 6), rng(3, 8, 3, 9)),
        }),
    ]


def test_optional_metavar_absent_and_present_js(tmp_path):
    src = "log(msg);\nlog(msg, level);\nlog();\n"
    results = search(
        tmp_path, {"b.js": src},
        [{"id": "o", "kind": "pattern", "pattern": "log($MSG, $LEVEL?)", "languages": ["javascript"]}],
    )
    assert [(r["start"], r["end"], r["match"], sorted(r["captures"])) for r in results] == [
        (pos(1, 1), pos(1, 9), "log(msg)", ["$MSG"]),
        (pos(2, 1), pos(2, 16), "log(msg, level)", ["$LEVEL", "$MSG"]),
    ]
