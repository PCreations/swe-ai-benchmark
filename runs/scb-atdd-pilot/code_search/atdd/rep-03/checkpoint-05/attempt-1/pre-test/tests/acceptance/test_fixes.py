"""Acceptance tests for selector rules and auto-fixes (checkpoint 4)."""
import json


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def mt(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
    d = {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
    }
    if captures is not None:
        d["captures"] = captures
    return d


def fx(rule_id, file, lang, sl, sc, el, ec, replacement, applied, skipped=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped,
    }


SPEC_RULES = [
    {
        "id": "remove-returns",
        "kind": "selector",
        "languages": ["python"],
        "selector": "return_statement",
        "fix": {"kind": "replace", "template": "pass"},
    },
    {
        "id": "py-print-to-logger",
        "kind": "pattern",
        "languages": ["python"],
        "pattern": "print($ARG)",
        "fix": {"kind": "replace", "template": "logger.info($ARG)"},
    },
]

SPEC_MAIN = 'def run():\n    print("hello")\n    return 42\n'


def spec_expected(applied):
    return [
        mt("py-print-to-logger", "main.py", "python", 2, 5, 2, 18, 'print("hello")',
           {"$ARG": cap('"hello"', rng(2, 11, 2, 18))}),
        fx("py-print-to-logger", "main.py", "python", 2, 5, 2, 18,
           'logger.info("hello")', applied),
        mt("remove-returns", "main.py", "python", 3, 5, 3, 14, "return 42"),
        fx("remove-returns", "main.py", "python", 3, 5, 3, 14, "pass", applied),
    ]


# ---------------------------------------------------------------- spec examples

def test_spec_dry_run(runner):
    path = runner.write("main.py", SPEC_MAIN)
    assert runner.matches(SPEC_RULES, ["--dry-run"]) == spec_expected(False)
    assert path.read_text(encoding="utf-8") == SPEC_MAIN


def test_spec_apply_fixes(runner):
    path = runner.write("main.py", SPEC_MAIN)
    assert runner.matches(SPEC_RULES, ["--apply-fixes"]) == spec_expected(True)
    assert path.read_text(encoding="utf-8") == (
        'def run():\n    logger.info("hello")\n    pass\n'
    )


def test_spec_raw_output_line_key_order(runner):
    runner.write("main.py", SPEC_MAIN)
    proc = runner.run(SPEC_RULES, ["--dry-run"])
    assert proc.returncode == 0
    lines = proc.stdout.decode("utf-8").splitlines()
    assert [list(json.loads(l).keys()) for l in lines] == [
        ["rule_id", "file", "language", "start", "end", "match", "captures"],
        ["event", "rule_id", "file", "language", "start", "end", "replacement",
         "applied", "skipped_reason"],
        ["rule_id", "file", "language", "start", "end", "match"],
        ["event", "rule_id", "file", "language", "start", "end", "replacement",
         "applied", "skipped_reason"],
    ]


def test_no_flag_prints_only_matches_and_does_not_write(runner):
    path = runner.write("main.py", SPEC_MAIN)
    res = runner.matches(SPEC_RULES)
    assert res == [r for r in spec_expected(False) if "event" not in r]
    assert path.read_text(encoding="utf-8") == SPEC_MAIN


def test_flags_mutually_exclusive(runner):
    path = runner.write("main.py", SPEC_MAIN)
    proc = runner.run(SPEC_RULES, ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert path.read_text(encoding="utf-8") == SPEC_MAIN


def test_rules_without_fix_produce_no_fix_lines(runner):
    runner.write("main.py", SPEC_MAIN)
    rules = [{"id": "r", "kind": "exact", "pattern": "return"}]
    for flag in (["--dry-run"], ["--apply-fixes"]):
        assert runner.matches(rules, flag) == [
            mt("r", "main.py", "python", 3, 5, 3, 11, "return"),
        ]
    assert (runner.repo / "main.py").read_text(encoding="utf-8") == SPEC_MAIN


# ---------------------------------------------------------------- selector rules

def test_selector_python_return_statement(runner):
    runner.write("a.py", "def f(x):\n    if x:\n        return 1\n    return\n")
    rules = [{"id": "s", "kind": "selector", "selector": "return_statement"}]
    assert runner.matches(rules) == [
        mt("s", "a.py", "python", 3, 9, 3, 17, "return 1"),
        mt("s", "a.py", "python", 4, 5, 4, 11, "return"),
    ]


def test_selector_default_languages_all_three(runner):
    runner.write("a.py", "def f():\n    return 1\n")
    runner.write("b.js", "function f() {\n  return 2;\n}\n")
    runner.write("c.cpp", "int f() {\n  return 3;\n}\n")
    rules = [{"id": "s", "kind": "selector", "selector": "return_statement"}]
    res = runner.matches(rules)
    assert sorted((r["file"], r["language"], r["match"]) for r in res) == [
        ("a.py", "python", "return 1"),
        ("b.js", "javascript", "return 2;"),
        ("c.cpp", "cpp", "return 3;"),
    ]
    for r in res:
        assert "captures" not in r


def test_selector_languages_filter(runner):
    runner.write("a.py", "def f():\n    return 1\n")
    runner.write("b.js", "function f() {\n  return 2;\n}\n")
    rules = [{"id": "s", "kind": "selector", "selector": "return_statement",
              "languages": ["javascript"]}]
    assert runner.matches(rules) == [
        mt("s", "b.js", "javascript", 2, 3, 2, 12, "return 2;"),
    ]


def test_selector_js_function_declaration(runner):
    runner.write("a.js", "function foo(a) {\n  return a;\n}\nconst x = 1;\n")
    rules = [{"id": "s", "kind": "selector", "selector": "function_declaration",
              "languages": ["javascript"]}]
    assert runner.matches(rules) == [
        mt("s", "a.js", "javascript", 1, 1, 3, 2,
           "function foo(a) {\n  return a;\n}"),
    ]


def test_selector_comment(runner):
    runner.write("a.py", "x = 1  # note\n# other\n")
    rules = [{"id": "s", "kind": "selector", "selector": "comment",
              "languages": ["python"]}]
    assert runner.matches(rules) == [
        mt("s", "a.py", "python", 1, 8, 1, 14, "# note"),
        mt("s", "a.py", "python", 2, 1, 2, 8, "# other"),
    ]


def test_selector_unknown_node_type_rejected(runner):
    runner.write("a.py", "x = 1\n")
    proc = runner.run([{"id": "s", "kind": "selector", "selector": "banana"}])
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_selector_missing_selector_rejected(runner):
    runner.write("a.py", "x = 1\n")
    proc = runner.run([{"id": "s", "kind": "selector"}])
    assert proc.returncode != 0
    assert proc.stdout == b""


# ---------------------------------------------------------------- fix validation

def test_invalid_fix_kind_rejected(runner):
    path = runner.write("a.py", "foo\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "foo",
                        "fix": {"kind": "delete", "template": ""}}],
                      ["--apply-fixes"])
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert path.read_text(encoding="utf-8") == "foo\n"


def test_non_string_template_rejected(runner):
    runner.write("a.py", "foo\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "foo",
                        "fix": {"kind": "replace", "template": 3}}], ["--dry-run"])
    assert proc.returncode != 0
    assert proc.stdout == b""


# ---------------------------------------------------------------- templates

def test_fix_on_exact_rule_with_match_placeholder(runner):
    path = runner.write("a.py", "x = foo + foo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "bar($MATCH)"}}]
    assert runner.matches(rules, ["--apply-fixes"]) == [
        mt("r", "a.py", "python", 1, 5, 1, 8, "foo"),
        fx("r", "a.py", "python", 1, 5, 1, 8, "bar(foo)", True),
        mt("r", "a.py", "python", 1, 11, 1, 14, "foo"),
        fx("r", "a.py", "python", 1, 11, 1, 14, "bar(foo)", True),
    ]
    assert path.read_text(encoding="utf-8") == "x = bar(foo) + bar(foo)\n"


def test_fix_on_regex_rule(runner):
    path = runner.write("a.js", "var a = 1;\nvar b = 2;\n")
    rules = [{"id": "r", "kind": "regex", "pattern": r"\bvar\b",
              "fix": {"kind": "replace", "template": "let"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    assert [r.get("event") for r in res] == [None, "fix", None, "fix"]
    assert all(r["applied"] for r in res if "event" in r)
    assert path.read_text(encoding="utf-8") == "let a = 1;\nlet b = 2;\n"


def test_double_dollar_renders_literal_dollar(runner):
    runner.write("a.py", "price\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "price",
              "fix": {"kind": "replace", "template": "$$$MATCH$$"}}]
    res = runner.matches(rules, ["--dry-run"])
    assert res[1]["replacement"] == "$price$"


def test_empty_template_deletes_match(runner):
    path = runner.write("a.py", "x = 1  # TODO\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "  # TODO",
              "fix": {"kind": "replace", "template": ""}}]
    res = runner.matches(rules, ["--apply-fixes"])
    assert res[1] == fx("r", "a.py", "python", 1, 6, 1, 14, "", True)
    assert path.read_text(encoding="utf-8") == "x = 1\n"


def test_repeated_capture_uses_first_occurrence_and_multiple_placeholders(runner):
    path = runner.write("a.py", "add(a, b)\n")
    rules = [{"id": "r", "kind": "pattern", "pattern": "add($X, $Y)",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "$Y + $X + $X"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    assert res[1]["replacement"] == "b + a + a"
    assert path.read_text(encoding="utf-8") == "b + a + a\n"


def test_template_with_newlines(runner):
    path = runner.write("a.py", "def f():\n    return 1\n")
    rules = [{"id": "r", "kind": "selector", "selector": "return_statement",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "y = 1\n    return y"}}]
    runner.matches(rules, ["--apply-fixes"])
    assert path.read_text(encoding="utf-8") == (
        "def f():\n    y = 1\n    return y\n"
    )


def test_multiline_match_replaced(runner):
    path = runner.write("a.js", "function foo() {\n  return 1;\n}\nfoo();\n")
    rules = [{"id": "r", "kind": "selector", "selector": "function_declaration",
              "languages": ["javascript"],
              "fix": {"kind": "replace", "template": "/* removed */"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    assert res[1] == fx("r", "a.js", "javascript", 1, 1, 3, 2, "/* removed */", True)
    assert path.read_text(encoding="utf-8") == "/* removed */\nfoo();\n"


def test_unicode_columns_and_replacement(runner):
    path = runner.write("a.py", 'é = "ü"; print(é)\n')
    rules = [{"id": "r", "kind": "pattern", "pattern": "print($A)",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "log($A, \"→\")"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    assert res[1]["start"] == pos(1, 10)
    assert res[1]["replacement"] == 'log(é, "→")'
    assert res[1]["applied"] is True
    assert path.read_text(encoding="utf-8") == 'é = "ü"; log(é, "→")\n'


# ---------------------------------------------------------------- application

def test_several_fixes_same_line_with_changing_lengths(runner):
    path = runner.write("a.py", "f(a); f(bb); f(c)\n")
    rules = [{"id": "r", "kind": "pattern", "pattern": "f($X)",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "gggg($X)"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    fixes = [r for r in res if "event" in r]
    assert [(f["start"], f["applied"]) for f in fixes] == [
        (pos(1, 1), True),
        (pos(1, 7), True),
        (pos(1, 14), True),
    ]
    assert path.read_text(encoding="utf-8") == "gggg(a); gggg(bb); gggg(c)\n"


def test_fixes_across_multiple_files(runner):
    a = runner.write("a.py", "old\n")
    b = runner.write("b.py", "x = old\n")
    c = runner.write("c.js", "old;\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "old",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "new"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    assert [(r["file"], r.get("event")) for r in res] == [
        ("a.py", None), ("a.py", "fix"), ("b.py", None), ("b.py", "fix"),
    ]
    assert a.read_text(encoding="utf-8") == "new\n"
    assert b.read_text(encoding="utf-8") == "x = new\n"
    assert c.read_text(encoding="utf-8") == "old;\n"


def test_unmatched_files_untouched(runner):
    other = runner.write("other.py", "nothing here\n")
    runner.write("a.py", "old\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "old",
              "fix": {"kind": "replace", "template": "new"}}]
    runner.matches(rules, ["--apply-fixes"])
    assert other.read_text(encoding="utf-8") == "nothing here\n"


def test_dry_run_on_multiple_files_writes_nothing(runner):
    a = runner.write("a.py", "old\n")
    b = runner.write("b.cpp", "int old;\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "old",
              "fix": {"kind": "replace", "template": "new"}}]
    res = runner.matches(rules, ["--dry-run"])
    fixes = [r for r in res if "event" in r]
    assert len(fixes) == 2
    assert all(f["applied"] is False and f["skipped_reason"] is None for f in fixes)
    assert a.read_text(encoding="utf-8") == "old\n"
    assert b.read_text(encoding="utf-8") == "int old;\n"


def test_mixed_fix_and_non_fix_rules_ordering(runner):
    runner.write("a.py", "foo(1)\nbar\n")
    rules = [
        {"id": "b-plain", "kind": "exact", "pattern": "foo"},
        {"id": "a-fix", "kind": "exact", "pattern": "foo",
         "fix": {"kind": "replace", "template": "baz"}},
        {"id": "c-bar", "kind": "exact", "pattern": "bar"},
    ]
    res = runner.matches(rules, ["--dry-run"])
    assert [(r["rule_id"], r.get("event")) for r in res] == [
        ("a-fix", None), ("a-fix", "fix"), ("b-plain", None), ("c-bar", None),
    ]


# ---------------------------------------------------------------- overlap

def test_overlap_nested_pattern_matches(runner):
    path = runner.write("a.py", "print(print(1))\n")
    rules = [{"id": "r", "kind": "pattern", "pattern": "print($A)",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "log($A)"}}]
    res = runner.matches(rules, ["--apply-fixes"])
    fixes = [r for r in res if "event" in r]
    assert [(f["start"], f["replacement"], f["applied"], f["skipped_reason"])
            for f in fixes] == [
        (pos(1, 1), "log(print(1))", True, None),
        (pos(1, 7), "log(1)", False, "overlap"),
    ]
    assert path.read_text(encoding="utf-8") == "log(print(1))\n"


def test_overlap_between_rules_same_start_resolved_by_rule_id(runner):
    path = runner.write("a.py", "abcdef\n")
    rules = [
        {"id": "z-rule", "kind": "exact", "pattern": "abc",
         "fix": {"kind": "replace", "template": "Z"}},
        {"id": "a-rule", "kind": "exact", "pattern": "abcd",
         "fix": {"kind": "replace", "template": "A"}},
    ]
    res = runner.matches(rules, ["--apply-fixes"])
    assert res == [
        mt("a-rule", "a.py", "python", 1, 1, 1, 5, "abcd"),
        fx("a-rule", "a.py", "python", 1, 1, 1, 5, "A", True),
        mt("z-rule", "a.py", "python", 1, 1, 1, 4, "abc"),
        fx("z-rule", "a.py", "python", 1, 1, 1, 4, "Z", False, "overlap"),
    ]
    assert path.read_text(encoding="utf-8") == "Aef\n"


def test_overlap_partial_later_start(runner):
    path = runner.write("a.py", "abcdef\n")
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abcd",
         "fix": {"kind": "replace", "template": "X"}},
        {"id": "r2", "kind": "exact", "pattern": "cdef",
         "fix": {"kind": "replace", "template": "Y"}},
    ]
    res = runner.matches(rules, ["--apply-fixes"])
    fixes = [r for r in res if "event" in r]
    assert [(f["rule_id"], f["applied"], f["skipped_reason"]) for f in fixes] == [
        ("r1", True, None), ("r2", False, "overlap"),
    ]
    assert path.read_text(encoding="utf-8") == "Xef\n"


def test_selector_and_pattern_overlap(runner):
    path = runner.write("a.py", "def f():\n    return foo(1)\n")
    rules = [
        {"id": "ret", "kind": "selector", "selector": "return_statement",
         "languages": ["python"], "fix": {"kind": "replace", "template": "pass"}},
        {"id": "call", "kind": "pattern", "pattern": "foo($A)",
         "languages": ["python"], "fix": {"kind": "replace", "template": "bar($A)"}},
    ]
    res = runner.matches(rules, ["--apply-fixes"])
    fixes = [r for r in res if "event" in r]
    assert fixes[0] == fx("ret", "a.py", "python", 2, 5, 2, 18, "pass", True)
    assert [(f["rule_id"], f["start"], f["replacement"], f["applied"],
             f["skipped_reason"]) for f in fixes[1:]] == [
        ("call", pos(2, 12), "bar(1)", False, "overlap"),
    ]
    assert path.read_text(encoding="utf-8") == "def f():\n    pass\n"


def test_adjacent_fixes_do_not_overlap(runner):
    path = runner.write("a.py", "abcd\n")
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab",
         "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "cd",
         "fix": {"kind": "replace", "template": "2"}},
    ]
    res = runner.matches(rules, ["--apply-fixes"])
    assert all(r["applied"] for r in res if "event" in r)
    assert path.read_text(encoding="utf-8") == "12\n"


def test_overlap_reported_in_dry_run_too(runner):
    path = runner.write("a.py", "print(print(1))\n")
    rules = [{"id": "r", "kind": "pattern", "pattern": "print($A)",
              "languages": ["python"],
              "fix": {"kind": "replace", "template": "log($A)"}}]
    res = runner.matches(rules, ["--dry-run"])
    fixes = [r for r in res if "event" in r]
    assert len(fixes) == 2
    assert all(f["applied"] is False for f in fixes)
    assert path.read_text(encoding="utf-8") == "print(print(1))\n"
