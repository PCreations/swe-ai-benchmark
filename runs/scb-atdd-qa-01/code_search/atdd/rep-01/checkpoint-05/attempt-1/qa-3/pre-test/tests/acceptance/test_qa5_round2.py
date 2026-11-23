"""QA round 2 for checkpoint 5.

1. Ordering "match before fix" (checkpoint 4 regression): fix mode must not
   reorder match lines.  In --dry-run / --apply-fixes the match lines appear in
   exactly the same order as in a plain search (established in earlier
   checkpoints: file, start position, then end position, then rule id), each
   immediately followed by its fix line.  Previously fix mode sorted by rule
   id *before* end position, so two rules matching at the same start with
   different lengths were printed in a different order than a plain search.
   Which overlapping fix gets applied is unchanged (decided by rule id for
   same-start fixes, see test_fixes.py).
2. Optional metavariable (checkpoint 3 regression): an optional metavariable
   in a `for` initializer must match both when the initializer is present
   (capturing it) and absent; an optional class base list must match a class
   without parentheses (the attached `(` `)` are absent with the element).
"""

from test_fixes import make_repo, read, run, parse, mt, fx
from test_pattern_rules import cap, pm, rng, search


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------

SAME_START_RULES = [
    {"id": "zeta", "kind": "exact", "pattern": "hello", "fix": {"kind": "replace", "template": "Z"}},
    {"id": "alpha", "kind": "exact", "pattern": "hello world", "fix": {"kind": "replace", "template": "A"}},
]


def test_dry_run_match_lines_keep_plain_search_order_across_rules(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "hello world\n"})
    plain = parse(run(repo, SAME_START_RULES, tmp_path))
    assert plain == [
        mt("zeta", "a.py", "python", 1, 1, 1, 6, "hello"),
        mt("alpha", "a.py", "python", 1, 1, 1, 12, "hello world"),
    ]
    lines = parse(run(repo, SAME_START_RULES, tmp_path, "--dry-run"))
    assert lines == [
        mt("zeta", "a.py", "python", 1, 1, 1, 6, "hello"),
        fx("zeta", "a.py", "python", 1, 1, 1, 6, "Z", False),
        mt("alpha", "a.py", "python", 1, 1, 1, 12, "hello world"),
        fx("alpha", "a.py", "python", 1, 1, 1, 12, "A", False),
    ]
    assert read(repo / "a.py") == "hello world\n"


def test_apply_match_lines_keep_plain_search_order_across_rules(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "hello world\n"})
    lines = parse(run(repo, SAME_START_RULES, tmp_path, "--apply-fixes"))
    assert [l for l in lines if "event" not in l] == [
        mt("zeta", "a.py", "python", 1, 1, 1, 6, "hello"),
        mt("alpha", "a.py", "python", 1, 1, 1, 12, "hello world"),
    ]
    for i in range(0, len(lines), 2):
        assert "event" not in lines[i] and lines[i + 1].get("event") == "fix", lines
        assert lines[i]["rule_id"] == lines[i + 1]["rule_id"], lines
    assert len(lines) == 4


# ---------------------------------------------------------------------------
# Optional metavariables
# ---------------------------------------------------------------------------


def test_optional_for_initializer_js(tmp_path):
    src = "for (;;) {}\nfor (i = 0;;) {}\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "fl", "kind": "pattern", "pattern": "for ($I?;;) {}", "languages": ["javascript"]}],
    )
    assert results == [
        pm("fl", "a.js", "javascript", 1, 1, 1, 12, "for (;;) {}", {}),
        pm("fl", "a.js", "javascript", 2, 1, 2, 17, "for (i = 0;;) {}", {
            "$I": cap("i = 0", rng(2, 6, 2, 11)),
        }),
    ]


def test_optional_for_initializer_cpp(tmp_path):
    src = "void m() {\n    for (;;) {}\n    for (i = 0;;) {}\n}\n"
    results = search(
        tmp_path, {"a.cpp": src},
        [{"id": "fl", "kind": "pattern", "pattern": "for ($I?;;) {}", "languages": ["cpp"]}],
    )
    assert results == [
        pm("fl", "a.cpp", "cpp", 2, 5, 2, 16, "for (;;) {}", {}),
        pm("fl", "a.cpp", "cpp", 3, 5, 3, 21, "for (i = 0;;) {}", {
            "$I": cap("i = 0", rng(3, 10, 3, 15)),
        }),
    ]


def test_optional_class_bases_python(tmp_path):
    src = "class A:\n    pass\nclass B(A):\n    pass\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "cl", "kind": "pattern", "pattern": "class $N($B?):", "languages": ["python"]}],
    )
    assert results == [
        pm("cl", "a.py", "python", 1, 1, 1, 9, "class A:", {"$N": cap("A", rng(1, 7, 1, 8))}),
        pm("cl", "a.py", "python", 3, 1, 3, 12, "class B(A):", {
            "$B": cap("A", rng(3, 9, 3, 10)),
            "$N": cap("B", rng(3, 7, 3, 8)),
        }),
    ]
