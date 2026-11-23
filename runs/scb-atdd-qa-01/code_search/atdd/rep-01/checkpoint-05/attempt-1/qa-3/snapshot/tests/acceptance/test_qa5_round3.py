"""QA round 3 for checkpoint 5.

Optional metavariable: when an optional metavariable (`$B?`) is absent from a
match, it binds nothing, so a fix template placeholder referring to it must
expand to the empty string.  The program currently leaves the placeholder text
(`$B`) verbatim in the replacement, and with --apply-fixes writes it into the
source file.  When present, the placeholder expands to the captured text as
usual.

These scenarios also check the line ordering in fix mode: each match line comes
directly before its own fix line.
"""

from test_fixes import make_repo, read, run, parse, mt, fx, cap, rng

RULES = [
    {
        "id": "opt",
        "kind": "pattern",
        "pattern": "foo($A, $B?)",
        "languages": ["python"],
        "fix": {"kind": "replace", "template": "bar($A$B)"},
    }
]

SRC = "foo(1)\nfoo(1, 2)\n"


def _expected(applied):
    return [
        mt("opt", "a.py", "python", 1, 1, 1, 7, "foo(1)", {"$A": cap("1", rng(1, 5, 1, 6))}),
        fx("opt", "a.py", "python", 1, 1, 1, 7, "bar(1)", applied),
        mt("opt", "a.py", "python", 2, 1, 2, 10, "foo(1, 2)", {
            "$A": cap("1", rng(2, 5, 2, 6)),
            "$B": cap("2", rng(2, 8, 2, 9)),
        }),
        fx("opt", "a.py", "python", 2, 1, 2, 10, "bar(12)", applied),
    ]


def test_dry_run_absent_optional_metavar_expands_to_empty_in_fix(tmp_path):
    repo = make_repo(tmp_path, {"a.py": SRC})
    lines = parse(run(repo, RULES, tmp_path, "--dry-run"))
    assert lines == _expected(False)
    assert read(repo / "a.py") == SRC


def test_apply_absent_optional_metavar_expands_to_empty_in_fix(tmp_path):
    repo = make_repo(tmp_path, {"a.py": SRC})
    lines = parse(run(repo, RULES, tmp_path, "--apply-fixes"))
    assert lines == _expected(True)
    assert read(repo / "a.py") == "bar(1)\nbar(12)\n"


def test_absent_optional_metavar_in_fix_js(tmp_path):
    repo = make_repo(tmp_path, {"a.js": "log(msg);\nlog(msg, level);\n"})
    rules = [
        {
            "id": "lg",
            "kind": "pattern",
            "pattern": "log($MSG, $LEVEL?)",
            "languages": ["javascript"],
            "fix": {"kind": "replace", "template": "logger.log([$LEVEL], $MSG)"},
        }
    ]
    lines = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert [l["replacement"] for l in lines if l.get("event") == "fix"] == [
        "logger.log([], msg)",
        "logger.log([level], msg)",
    ]
    assert read(repo / "a.js") == "logger.log([], msg);\nlogger.log([level], msg);\n"
