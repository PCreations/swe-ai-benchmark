"""Acceptance tests for selector rules and auto-fixes (--dry-run / --apply-fixes)."""
import json

import pytest


def pos(line, col):
    return {"line": line, "col": col}


def match_line(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
    d = {"rule_id": rule_id, "file": file, "language": lang,
         "start": pos(sl, sc), "end": pos(el, ec), "match": text}
    if captures is not None:
        d["captures"] = captures
    return d


def fix_line(rule_id, file, lang, sl, sc, el, ec, replacement, applied,
             skipped_reason=None):
    return {"event": "fix", "rule_id": rule_id, "file": file, "language": lang,
            "start": pos(sl, sc), "end": pos(el, ec),
            "replacement": replacement, "applied": applied,
            "skipped_reason": skipped_reason}


def fix(template):
    return {"kind": "replace", "template": template}


# Note: the spec example shows end col 18 for the 14-character
# `print("hello")` starting at col 5; all other coordinates in the spec
# (e.g. `return 42` at 5..14 and the `"hello"` capture at 11..18) use
# exclusive end columns, so we expect 19 here (same convention as the
# earlier pattern-rule tests).
SPEC_MAIN = (
    'def run():\n'
    '    print("hello")\n'
    '    return 42\n'
)
SPEC_RULES = [
    {"id": "remove-returns", "kind": "selector", "languages": ["python"],
     "selector": "return_statement", "fix": fix("pass")},
    {"id": "py-print-to-logger", "kind": "pattern", "languages": ["python"],
     "pattern": "print($ARG)", "fix": fix("logger.info($ARG)")},
]
SPEC_PRINT_CAPS = {"$ARG": {"text": '"hello"', "ranges": [
    {"start": pos(2, 11), "end": pos(2, 18)}]}}


def spec_expected(applied):
    return [
        match_line("py-print-to-logger", "main.py", "python", 2, 5, 2, 19,
                   'print("hello")', SPEC_PRINT_CAPS),
        fix_line("py-print-to-logger", "main.py", "python", 2, 5, 2, 19,
                 'logger.info("hello")', applied),
        match_line("remove-returns", "main.py", "python", 3, 5, 3, 14,
                   "return 42"),
        fix_line("remove-returns", "main.py", "python", 3, 5, 3, 14,
                 "pass", applied),
    ]


# ---------------------------------------------------------------- spec examples

def test_spec_example_dry_run(runner):
    p = runner.write("main.py", SPEC_MAIN)
    assert runner.matches(SPEC_RULES, ["--dry-run"]) == spec_expected(False)
    assert p.read_text(encoding="utf-8") == SPEC_MAIN


def test_spec_example_apply_fixes(runner):
    p = runner.write("main.py", SPEC_MAIN)
    assert runner.matches(SPEC_RULES, ["--apply-fixes"]) == spec_expected(True)
    assert p.read_text(encoding="utf-8") == (
        'def run():\n'
        '    logger.info("hello")\n'
        '    pass\n'
    )


def test_spec_example_without_flags_only_matches_no_writes(runner):
    p = runner.write("main.py", SPEC_MAIN)
    out = runner.matches(SPEC_RULES)
    assert out == [line for line in spec_expected(False) if "event" not in line]
    assert p.read_text(encoding="utf-8") == SPEC_MAIN


def test_dry_run_and_apply_fixes_mutually_exclusive(runner):
    p = runner.write("main.py", SPEC_MAIN)
    proc = runner.run(SPEC_RULES, ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert p.read_text(encoding="utf-8") == SPEC_MAIN


def test_fix_line_has_exactly_required_keys(runner):
    runner.write("main.py", SPEC_MAIN)
    proc = runner.run(SPEC_RULES, ["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    fixes = [json.loads(l) for l in proc.stdout.splitlines()]
    fixes = [f for f in fixes if f.get("event") == "fix"]
    assert len(fixes) == 2
    for f in fixes:
        assert set(f) == {"event", "rule_id", "file", "language", "start",
                          "end", "replacement", "applied", "skipped_reason"}


def test_rerun_after_apply_finds_nothing(runner):
    runner.write("main.py", SPEC_MAIN)
    runner.matches(SPEC_RULES, ["--apply-fixes"])
    assert runner.matches(SPEC_RULES, ["--apply-fixes"]) == []


# ---------------------------------------------------------------- template

def test_match_placeholder(runner):
    runner.write("a.py", "x = foo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo",
              "fix": fix("bar($MATCH)")}]
    assert runner.matches(rules, ["--dry-run"]) == [
        match_line("r", "a.py", "python", 1, 5, 1, 8, "foo"),
        fix_line("r", "a.py", "python", 1, 5, 1, 8, "bar(foo)", False),
    ]


def test_double_dollar_renders_literal_dollar(runner):
    p = runner.write("a.js", "price = cost;\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "cost",
              "fix": fix("$$MATCH + $$$MATCH")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out[1]["replacement"] == "$MATCH + $cost"
    assert p.read_text(encoding="utf-8") == "price = $MATCH + $cost;\n"


def test_empty_template_deletes_match(runner):
    p = runner.write("a.py", "x = 1  # TODO remove\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "  # TODO.*",
              "fix": fix("")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("r", "a.py", "python", 1, 6, 1, 21, "  # TODO remove"),
        fix_line("r", "a.py", "python", 1, 6, 1, 21, "", True),
    ]
    assert p.read_text(encoding="utf-8") == "x = 1\n"


def test_multiple_captures_and_reordering(runner):
    p = runner.write("a.py", "y = add(a, b)\n")
    rules = [{"id": "swap", "kind": "pattern", "pattern": "add($X, $Y)",
              "fix": fix("add($Y, $X)  # was $MATCH")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out[1] == fix_line("swap", "a.py", "python", 1, 5, 1, 14,
                              "add(b, a)  # was add(a, b)", True)
    assert p.read_text(encoding="utf-8") == "y = add(b, a)  # was add(a, b)\n"


def test_repeated_capture_uses_text(runner):
    p = runner.write("a.js", "let z = n + n;\n")
    rules = [{"id": "dbl", "kind": "pattern", "pattern": "$A + $A",
              "languages": ["javascript"], "fix": fix("2 * $A")}]
    runner.matches(rules, ["--apply-fixes"])
    assert p.read_text(encoding="utf-8") == "let z = 2 * n;\n"


def test_placeholders_case_sensitive(runner):
    p = runner.write("a.py", "f(1, 2)\n")
    rules = [{"id": "r", "kind": "pattern", "pattern": "f($a, $A)",
              "fix": fix("g($A, $a)")}]
    out = runner.matches(rules, ["--dry-run"])
    assert out[1]["replacement"] == "g(2, 1)"
    assert p.read_text(encoding="utf-8") == "f(1, 2)\n"


def test_multiline_replacement(runner):
    p = runner.write("a.cpp", "int main() { TODO; }\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "TODO;",
              "fix": fix("/* a */\n  return 0;")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out[1] == fix_line("r", "a.cpp", "cpp", 1, 14, 1, 19,
                              "/* a */\n  return 0;", True)
    assert p.read_text(encoding="utf-8") == "int main() { /* a */\n  return 0; }\n"


def test_multiline_match_replaced(runner):
    p = runner.write("a.py", "a\nBEGIN\nx\nEND\nb\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "BEGIN.*?END",
              "regex_flags": ["s"], "fix": fix("BLOCK")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out[1] == fix_line("r", "a.py", "python", 2, 1, 4, 4, "BLOCK", True)
    assert p.read_text(encoding="utf-8") == "a\nBLOCK\nb\n"


def test_unicode_columns_and_write(runner):
    p = runner.write("u.js", "const s = 'héllo'; OLD();\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "OLD", "fix": fix("NEW")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("r", "u.js", "javascript", 1, 20, 1, 23, "OLD"),
        fix_line("r", "u.js", "javascript", 1, 20, 1, 23, "NEW", True),
    ]
    assert p.read_text(encoding="utf-8") == "const s = 'héllo'; NEW();\n"


def test_multiple_matches_same_file_all_applied(runner):
    p = runner.write("a.py", "foo foo\nfoo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("barbaz")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert [o.get("applied") for o in out] == [None, True, None, True, None, True]
    # coordinates refer to the original file
    assert [o["start"] for o in out if "event" in o] == [
        pos(1, 1), pos(1, 5), pos(2, 1)]
    assert p.read_text(encoding="utf-8") == "barbaz barbaz\nbarbaz\n"


# ---------------------------------------------------------------- modes / scope

def test_rules_without_fix_emit_no_fix_lines(runner):
    p = runner.write("a.py", "foo bar\n")
    rules = [{"id": "nofix", "kind": "exact", "pattern": "foo"},
             {"id": "withfix", "kind": "exact", "pattern": "bar", "fix": fix("BAR")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("nofix", "a.py", "python", 1, 1, 1, 4, "foo"),
        match_line("withfix", "a.py", "python", 1, 5, 1, 8, "bar"),
        fix_line("withfix", "a.py", "python", 1, 5, 1, 8, "BAR", True),
    ]
    assert p.read_text(encoding="utf-8") == "foo BAR\n"


def test_dry_run_does_not_modify_any_file(runner):
    files = {"a.py": "foo\n", "b.js": "foo;\n", "sub/c.cpp": "foo();\n"}
    paths = {k: runner.write(k, v) for k, v in files.items()}
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("bar")}]
    out = runner.matches(rules, ["--dry-run"])
    assert [o["file"] for o in out] == ["a.py", "a.py", "b.js", "b.js",
                                       "sub/c.cpp", "sub/c.cpp"]
    assert all(o["applied"] is False and o["skipped_reason"] is None
               for o in out if "event" in o)
    for k, v in files.items():
        assert paths[k].read_text(encoding="utf-8") == v


def test_apply_fixes_multiple_files_and_languages_filter(runner):
    a = runner.write("a.py", "foo\n")
    b = runner.write("b.js", "foo;\n")
    c = runner.write("sub/c.cpp", "foo();\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo",
              "languages": ["python", "cpp"], "fix": fix("bar")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("r", "a.py", "python", 1, 1, 1, 4, "foo"),
        fix_line("r", "a.py", "python", 1, 1, 1, 4, "bar", True),
        match_line("r", "sub/c.cpp", "cpp", 1, 1, 1, 4, "foo"),
        fix_line("r", "sub/c.cpp", "cpp", 1, 1, 1, 4, "bar", True),
    ]
    assert a.read_text(encoding="utf-8") == "bar\n"
    assert b.read_text(encoding="utf-8") == "foo;\n"
    assert c.read_text(encoding="utf-8") == "bar();\n"


def test_files_without_matches_untouched(runner):
    p = runner.write("x.py", "nothing here\n")
    q = runner.write("y.py", "foo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("bar")}]
    runner.matches(rules, ["--apply-fixes"])
    assert p.read_text(encoding="utf-8") == "nothing here\n"
    assert q.read_text(encoding="utf-8") == "bar\n"


def test_apply_preserves_crlf_and_other_bytes(runner):
    p = runner.write("a.py", "x = foo\r\ny = 2\r\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("bar")}]
    runner.matches(rules, ["--apply-fixes"])
    assert p.read_bytes() == b"x = bar\r\ny = 2\r\n"


# ---------------------------------------------------------------- ordering / overlap

def test_same_start_ordering_match_then_fix_per_rule(runner):
    runner.write("a.py", "foo\n")
    rules = [{"id": "b", "kind": "exact", "pattern": "foo", "fix": fix("B")},
             {"id": "a", "kind": "regex", "pattern": "fo", "fix": fix("A")}]
    out = runner.matches(rules, ["--dry-run"])
    assert [(o["rule_id"], "event" in o) for o in out] == [
        ("a", False), ("a", True), ("b", False), ("b", True)]


def test_overlap_same_start_later_rule_id_skipped(runner):
    p = runner.write("a.py", "foo()\n")
    rules = [{"id": "b-rule", "kind": "exact", "pattern": "foo()", "fix": fix("B")},
             {"id": "a-rule", "kind": "exact", "pattern": "foo", "fix": fix("A")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("a-rule", "a.py", "python", 1, 1, 1, 4, "foo"),
        fix_line("a-rule", "a.py", "python", 1, 1, 1, 4, "A", True),
        match_line("b-rule", "a.py", "python", 1, 1, 1, 6, "foo()"),
        fix_line("b-rule", "a.py", "python", 1, 1, 1, 6, "B", False, "overlap"),
    ]
    assert p.read_text(encoding="utf-8") == "A()\n"


def test_overlap_later_start_skipped(runner):
    p = runner.write("a.js", "alpha beta gamma;\n")
    rules = [{"id": "z", "kind": "exact", "pattern": "alpha beta", "fix": fix("AB")},
             {"id": "a", "kind": "exact", "pattern": "beta gamma", "fix": fix("BG")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("z", "a.js", "javascript", 1, 1, 1, 11, "alpha beta"),
        fix_line("z", "a.js", "javascript", 1, 1, 1, 11, "AB", True),
        match_line("a", "a.js", "javascript", 1, 7, 1, 17, "beta gamma"),
        fix_line("a", "a.js", "javascript", 1, 7, 1, 17, "BG", False, "overlap"),
    ]
    assert p.read_text(encoding="utf-8") == "AB gamma;\n"


def test_adjacent_fixes_do_not_overlap(runner):
    p = runner.write("a.py", "foobar\n")
    rules = [{"id": "r1", "kind": "exact", "pattern": "foo", "fix": fix("X")},
             {"id": "r2", "kind": "exact", "pattern": "bar", "fix": fix("Y")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert [o["applied"] for o in out if "event" in o] == [True, True]
    assert all(o["skipped_reason"] is None for o in out if "event" in o)
    assert p.read_text(encoding="utf-8") == "XY\n"


def test_nested_pattern_matches_inner_skipped(runner):
    p = runner.write("a.py", "print(print(x))\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)",
              "fix": fix("log($A)")}]
    out = runner.matches(rules, ["--apply-fixes"])
    fixes = [o for o in out if "event" in o]
    assert fixes == [
        fix_line("p", "a.py", "python", 1, 1, 1, 16, "log(print(x))", True),
        fix_line("p", "a.py", "python", 1, 7, 1, 15, "log(x)", False, "overlap"),
    ]
    assert p.read_text(encoding="utf-8") == "log(print(x))\n"


def test_skipped_fix_does_not_block_later_fix(runner):
    # 'abc' applied, 'bcd' skipped (overlaps 'abc'), 'de' applied
    # (it overlaps only the skipped fix).
    p = runner.write("a.py", "abcde\n")
    rules = [{"id": "r1", "kind": "exact", "pattern": "abc", "fix": fix("1")},
             {"id": "r2", "kind": "exact", "pattern": "bcd", "fix": fix("2")},
             {"id": "r3", "kind": "exact", "pattern": "de", "fix": fix("3")}]
    out = runner.matches(rules, ["--apply-fixes"])
    fixes = [(o["rule_id"], o["applied"], o["skipped_reason"])
             for o in out if "event" in o]
    assert fixes == [("r1", True, None), ("r2", False, "overlap"),
                     ("r3", True, None)]
    assert p.read_text(encoding="utf-8") == "13\n"


def test_overlap_is_per_file(runner):
    a = runner.write("a.py", "foo\n")
    b = runner.write("b.py", "foo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("bar")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert [o["applied"] for o in out if "event" in o] == [True, True]
    assert a.read_text(encoding="utf-8") == "bar\n"
    assert b.read_text(encoding="utf-8") == "bar\n"


# ---------------------------------------------------------------- validation

@pytest.mark.parametrize("bad_fix", [
    {"kind": "delete", "template": ""},
    {"template": "x"},
    {"kind": "replace", "template": 5},
    {"kind": "replace"},
    "replace",
])
def test_invalid_fix_rejected(runner, bad_fix):
    p = runner.write("a.py", "foo\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "foo",
                        "fix": bad_fix}], ["--apply-fixes"])
    assert proc.returncode != 0
    assert p.read_text(encoding="utf-8") == "foo\n"


def test_invalid_selector_rejected(runner):
    runner.write("a.py", "foo\n")
    proc = runner.run([{"id": "r", "kind": "selector", "selector": "nonsense_node"}])
    assert proc.returncode != 0


def test_selector_must_be_string(runner):
    runner.write("a.py", "foo\n")
    proc = runner.run([{"id": "r", "kind": "selector", "selector": 3}])
    assert proc.returncode != 0


# ---------------------------------------------------------------- selector rules

def test_selector_return_statement_no_captures(runner):
    runner.write("a.py", "def f():\n    return 1\n\ndef g():\n    return\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    assert runner.matches(rules) == [
        match_line("ret", "a.py", "python", 2, 5, 2, 13, "return 1"),
        match_line("ret", "a.py", "python", 5, 5, 5, 11, "return"),
    ]


def test_selector_default_languages_all(runner):
    runner.write("a.py", "def f():\n    return 1\n")
    runner.write("b.js", "function f() {\n  return 2;\n}\n")
    runner.write("c.cpp", "int f() {\n  return 3;\n}\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    out = runner.matches(rules)
    assert [(o["file"], o["language"], o["start"]) for o in out] == [
        ("a.py", "python", pos(2, 5)),
        ("b.js", "javascript", pos(2, 3)),
        ("c.cpp", "cpp", pos(2, 3)),
    ]
    assert out[0]["match"] == "return 1"
    assert out[1]["match"].startswith("return 2")
    assert out[2]["match"].startswith("return 3")
    assert all("captures" not in o for o in out)


def test_selector_languages_filter(runner):
    runner.write("a.py", "def f():\n    return 1\n")
    runner.write("b.js", "function f() {\n  return 2;\n}\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["javascript"]}]
    out = runner.matches(rules)
    assert [o["file"] for o in out] == ["b.js"]


def test_selector_ignores_text_in_strings_and_comments(runner):
    runner.write("a.py", "def f():\n    # return 5\n    s = 'return 6'\n    return 7\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    assert runner.matches(rules) == [
        match_line("ret", "a.py", "python", 4, 5, 4, 13, "return 7"),
    ]


def test_selector_call_expression_nested(runner):
    runner.write("a.py", "x = f(g(1))\n")
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression"}]
    assert runner.matches(rules) == [
        match_line("call", "a.py", "python", 1, 5, 1, 12, "f(g(1))"),
        match_line("call", "a.py", "python", 1, 7, 1, 11, "g(1)"),
    ]


def test_selector_comment(runner):
    runner.write("a.js", "let a = 1; // note\n/* block */\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    assert runner.matches(rules) == [
        match_line("c", "a.js", "javascript", 1, 12, 1, 19, "// note"),
        match_line("c", "a.js", "javascript", 2, 1, 2, 12, "/* block */"),
    ]


def test_selector_string_literal(runner):
    runner.write("a.cpp", 'const char* s = "hi"; // "no"\n')
    rules = [{"id": "s", "kind": "selector", "selector": "string_literal"}]
    assert runner.matches(rules) == [
        match_line("s", "a.cpp", "cpp", 1, 17, 1, 21, '"hi"'),
    ]


def test_selector_with_fix_match_placeholder(runner):
    p = runner.write("a.py", "def f():\n    return 1\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "fix": fix("pass  # $MATCH")}]
    out = runner.matches(rules, ["--apply-fixes"])
    assert out == [
        match_line("ret", "a.py", "python", 2, 5, 2, 13, "return 1"),
        fix_line("ret", "a.py", "python", 2, 5, 2, 13, "pass  # return 1", True),
    ]
    assert p.read_text(encoding="utf-8") == "def f():\n    pass  # return 1\n"


def test_selector_mixed_with_other_rule_kinds_sorted(runner):
    runner.write("a.py", "def f():\n    return foo\n")
    rules = [{"id": "z-ret", "kind": "selector", "selector": "return_statement"},
             {"id": "a-foo", "kind": "exact", "pattern": "foo"},
             {"id": "m-ret", "kind": "regex", "pattern": "return"}]
    out = runner.matches(rules)
    assert [(o["rule_id"], o["start"]) for o in out] == [
        ("m-ret", pos(2, 5)), ("z-ret", pos(2, 5)), ("a-foo", pos(2, 12))]


def test_fix_output_deterministic(runner):
    runner.write("a.py", SPEC_MAIN)
    runner.write("b/c.py", SPEC_MAIN)
    a = runner.run(SPEC_RULES, ["--dry-run"])
    b = runner.run(SPEC_RULES, ["--dry-run"])
    assert a.returncode == 0 and a.stdout == b.stdout
    assert len(a.stdout.splitlines()) == 8
