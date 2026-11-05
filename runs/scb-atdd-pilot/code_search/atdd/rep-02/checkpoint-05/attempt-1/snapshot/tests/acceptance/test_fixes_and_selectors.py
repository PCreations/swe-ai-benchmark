"""Acceptance tests for checkpoint 4: `selector` rules and auto-fixes
(`fix` objects, `--dry-run`, `--apply-fixes`).

Note: the spec example shows `"end":{"line":2,"col":18}` for `print("hello")`
starting at col 5. That is inconsistent with the exclusive end columns used
everywhere else (including `return 42` -> col 14 in the same example, and the
checkpoint-3 tests), so these tests use the consistent value col 19.
"""
from conftest import parse_jsonl


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def ok(proc):
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


def match(rule_id, file, language, sl, sc, el, ec, text, captures=None):
    d = {
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
    }
    if captures is not None:
        d["captures"] = captures
    return d


def fix(rule_id, file, language, sl, sc, el, ec, replacement, applied=False,
        skipped_reason=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped_reason,
    }


def read(root, rel):
    return (root / rel).read_bytes().decode("utf-8")


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

SPEC_RULES = [
    {"id": "remove-returns", "kind": "selector", "languages": ["python"],
     "selector": "return_statement", "fix": {"kind": "replace", "template": "pass"}},
    {"id": "py-print-to-logger", "kind": "pattern", "languages": ["python"],
     "pattern": "print($ARG)", "fix": {"kind": "replace", "template": "logger.info($ARG)"}},
]
SPEC_MAIN = 'def run():\n    print("hello")\n    return 42\n'


def spec_expected(applied):
    return [
        match("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
              {"$ARG": {"text": '"hello"', "ranges": [rng(2, 11, 2, 18)]}}),
        fix("py-print-to-logger", "main.py", "python", 2, 5, 2, 19,
            'logger.info("hello")', applied),
        match("remove-returns", "main.py", "python", 3, 5, 3, 14, "return 42"),
        fix("remove-returns", "main.py", "python", 3, 5, 3, 14, "pass", applied),
    ]


def test_spec_example_dry_run(runner):
    root = runner.make_tree({"main.py": SPEC_MAIN})
    proc = runner.run(root, runner.write_rules(SPEC_RULES), ["--dry-run"])
    assert ok(proc) == spec_expected(False)
    assert read(root, "main.py") == SPEC_MAIN


def test_spec_example_apply_fixes(runner):
    root = runner.make_tree({"main.py": SPEC_MAIN})
    proc = runner.run(root, runner.write_rules(SPEC_RULES), ["--apply-fixes"])
    assert ok(proc) == spec_expected(True)
    assert read(root, "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_no_flag_prints_only_matches_and_does_not_write(runner):
    root = runner.make_tree({"main.py": SPEC_MAIN})
    proc = runner.run(root, runner.write_rules(SPEC_RULES))
    assert ok(proc) == [e for e in spec_expected(False) if "event" not in e]
    assert read(root, "main.py") == SPEC_MAIN


def test_dry_run_and_apply_fixes_are_mutually_exclusive(runner):
    root = runner.make_tree({"main.py": SPEC_MAIN})
    proc = runner.run(root, runner.write_rules(SPEC_RULES), ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert read(root, "main.py") == SPEC_MAIN


# --------------------------------------------------------------------------
# Selector rules
# --------------------------------------------------------------------------

def test_selector_python_return_statements_without_captures(runner):
    files = {"a.py": "def f(x):\n    if x:\n        return 1\n    return 2\n"}
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    assert ok(runner.search(files, rules)) == [
        match("ret", "a.py", "python", 3, 9, 3, 17, "return 1"),
        match("ret", "a.py", "python", 4, 5, 4, 13, "return 2"),
    ]


def test_selector_does_not_match_text_in_comments_or_strings(runner):
    files = {"a.py": '# return 1\ns = "return 2"\n'}
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    assert ok(runner.search(files, rules)) == []


def test_selector_function_declaration_python(runner):
    files = {"a.py": "x = 1\ndef g():\n    pass\n"}
    rules = [{"id": "fn", "kind": "selector", "selector": "function_declaration"}]
    assert ok(runner.search(files, rules)) == [
        match("fn", "a.py", "python", 2, 1, 3, 9, "def g():\n    pass"),
    ]


def test_selector_class_declaration_python(runner):
    files = {"a.py": "class A:\n    pass\n"}
    rules = [{"id": "cls", "kind": "selector", "selector": "class_declaration"}]
    assert ok(runner.search(files, rules)) == [
        match("cls", "a.py", "python", 1, 1, 2, 9, "class A:\n    pass"),
    ]


def test_selector_call_expression_nested_javascript(runner):
    files = {"a.js": "f(g(1));\n"}
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression"}]
    assert ok(runner.search(files, rules)) == [
        match("call", "a.js", "javascript", 1, 1, 1, 8, "f(g(1))"),
        match("call", "a.js", "javascript", 1, 3, 1, 7, "g(1)"),
    ]


def test_selector_comment_cpp(runner):
    files = {"a.cpp": "int x = 1; // note\n"}
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    assert ok(runner.search(files, rules)) == [
        match("c", "a.cpp", "cpp", 1, 12, 1, 19, "// note"),
    ]


def test_selector_respects_languages(runner):
    files = {"a.py": "# py\n", "b.js": "// js\n"}
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["javascript"]}]
    assert ok(runner.search(files, rules)) == [
        match("c", "b.js", "javascript", 1, 1, 1, 6, "// js"),
    ]


def test_selector_unknown_node_type_rejected(runner):
    proc = runner.search({"a.py": "x\n"},
                         [{"id": "s", "kind": "selector", "selector": "banana"}])
    assert proc.returncode != 0
    assert proc.stdout == ""


def test_selector_missing_selector_field_rejected(runner):
    proc = runner.search({"a.py": "x\n"}, [{"id": "s", "kind": "selector"}])
    assert proc.returncode != 0
    assert proc.stdout == ""


# --------------------------------------------------------------------------
# Fix validation
# --------------------------------------------------------------------------

def _rejected(runner, fix_obj):
    root = runner.make_tree({"a.py": "TOKEN\n"})
    rules = [{"id": "t", "kind": "exact", "pattern": "TOKEN", "fix": fix_obj}]
    proc = runner.run(root, runner.write_rules(rules), ["--apply-fixes"])
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert read(root, "a.py") == "TOKEN\n"


def test_fix_kind_must_be_replace(runner):
    _rejected(runner, {"kind": "delete", "template": "x"})


def test_fix_template_must_be_string(runner):
    _rejected(runner, {"kind": "replace", "template": 5})


def test_fix_template_required(runner):
    _rejected(runner, {"kind": "replace"})


def test_fix_must_be_object(runner):
    _rejected(runner, "replace")


# --------------------------------------------------------------------------
# Template expansion
# --------------------------------------------------------------------------

def _dry_fix_replacements(runner, files, rules):
    out = ok(runner.search(files, rules, ["--dry-run"]))
    return [e["replacement"] for e in out if e.get("event") == "fix"]


def test_template_match_placeholder_and_dollar_escape(runner):
    files = {"a.js": "let p = price;\n"}
    rules = [{"id": "r", "kind": "exact", "pattern": "price",
              "fix": {"kind": "replace", "template": "$$($MATCH) costs $$5"}}]
    assert _dry_fix_replacements(runner, files, rules) == ["$(price) costs $5"]


def test_empty_template_deletes_match(runner):
    root = runner.make_tree({"a.py": "x = 1  # TODO\n"})
    rules = [{"id": "r", "kind": "exact", "pattern": "  # TODO",
              "fix": {"kind": "replace", "template": ""}}]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("r", "a.py", "python", 1, 6, 1, 14, "  # TODO"),
        fix("r", "a.py", "python", 1, 6, 1, 14, "", True),
    ]
    assert read(root, "a.py") == "x = 1\n"


def test_template_uses_multiple_captures(runner):
    files = {"a.py": "foo(a, b)\n"}
    rules = [{"id": "swap", "kind": "pattern", "pattern": "foo($X, $Y)", "languages": ["python"],
              "fix": {"kind": "replace", "template": "foo($Y, $X)"}}]
    assert _dry_fix_replacements(runner, files, rules) == ["foo(b, a)"]


def test_template_repeated_capture_uses_first_occurrence_text(runner):
    files = {"a.js": "console.log(x, x);\n"}
    rules = [{"id": "dup", "kind": "pattern", "pattern": "console.log($T, $T)",
              "languages": ["javascript"],
              "fix": {"kind": "replace", "template": "log($T)"}}]
    assert _dry_fix_replacements(runner, files, rules) == ["log(x)"]


def test_template_regex_rule_match(runner):
    files = {"a.cpp": "int v = 0x1F;\n"}
    rules = [{"id": "hex", "kind": "regex", "pattern": "0x[0-9A-F]+",
              "fix": {"kind": "replace", "template": "HEX($MATCH)"}}]
    out = ok(runner.search(files, rules, ["--dry-run"]))
    assert out == [
        match("hex", "a.cpp", "cpp", 1, 9, 1, 13, "0x1F"),
        fix("hex", "a.cpp", "cpp", 1, 9, 1, 13, "HEX(0x1F)"),
    ]


# --------------------------------------------------------------------------
# Applying fixes
# --------------------------------------------------------------------------

def test_apply_multiple_fixes_same_file_and_line(runner):
    root = runner.make_tree({"a.py": "a = foo + foo\nb = foo\n"})
    rules = [{"id": "r", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "longer_name"}}]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("r", "a.py", "python", 1, 5, 1, 8, "foo"),
        fix("r", "a.py", "python", 1, 5, 1, 8, "longer_name", True),
        match("r", "a.py", "python", 1, 11, 1, 14, "foo"),
        fix("r", "a.py", "python", 1, 11, 1, 14, "longer_name", True),
        match("r", "a.py", "python", 2, 5, 2, 8, "foo"),
        fix("r", "a.py", "python", 2, 5, 2, 8, "longer_name", True),
    ]
    assert read(root, "a.py") == "a = longer_name + longer_name\nb = longer_name\n"


def test_apply_multiline_replacement_and_multiple_files(runner):
    root = runner.make_tree({
        "src/a.js": "old();\nkeep();\n",
        "b.cpp": "void f() { old(); }\n",
        "c.py": "nothing here\n",
    })
    rules = [{"id": "r", "kind": "exact", "pattern": "old();",
              "fix": {"kind": "replace", "template": "first();\nsecond();"}}]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("r", "b.cpp", "cpp", 1, 12, 1, 18, "old();"),
        fix("r", "b.cpp", "cpp", 1, 12, 1, 18, "first();\nsecond();", True),
        match("r", "src/a.js", "javascript", 1, 1, 1, 7, "old();"),
        fix("r", "src/a.js", "javascript", 1, 1, 1, 7, "first();\nsecond();", True),
    ]
    assert read(root, "src/a.js") == "first();\nsecond();\nkeep();\n"
    assert read(root, "b.cpp") == "void f() { first();\nsecond(); }\n"
    assert read(root, "c.py") == "nothing here\n"


def test_apply_preserves_non_ascii_content(runner):
    root = runner.make_tree({"a.py": "# café ☕\nx = OLD\n"})
    rules = [{"id": "r", "kind": "exact", "pattern": "OLD",
              "fix": {"kind": "replace", "template": "NEW"}}]
    ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert read(root, "a.py") == "# café ☕\nx = NEW\n"


def test_rules_without_fix_produce_no_fix_lines(runner):
    root = runner.make_tree({"a.py": "TOKEN other\n"})
    rules = [
        {"id": "a", "kind": "exact", "pattern": "TOKEN"},
        {"id": "b", "kind": "exact", "pattern": "other",
         "fix": {"kind": "replace", "template": "OTHER"}},
    ]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("a", "a.py", "python", 1, 1, 1, 6, "TOKEN"),
        match("b", "a.py", "python", 1, 7, 1, 12, "other"),
        fix("b", "a.py", "python", 1, 7, 1, 12, "OTHER", True),
    ]
    assert read(root, "a.py") == "TOKEN OTHER\n"


def test_selector_fix_applied_javascript(runner):
    root = runner.make_tree({"a.js": "const s = 'hi';\n"})
    rules = [{"id": "str", "kind": "selector", "selector": "string_literal",
              "fix": {"kind": "replace", "template": "\"$MATCH\""}}]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("str", "a.js", "javascript", 1, 11, 1, 15, "'hi'"),
        fix("str", "a.js", "javascript", 1, 11, 1, 15, "\"'hi'\"", True),
    ]
    assert read(root, "a.js") == "const s = \"'hi'\";\n"


# --------------------------------------------------------------------------
# Conflict resolution
# --------------------------------------------------------------------------

def test_nested_overlap_skipped_on_apply(runner):
    root = runner.make_tree({"a.js": "f(g(1));\n"})
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression",
              "languages": ["javascript"], "fix": {"kind": "replace", "template": "X"}}]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("call", "a.js", "javascript", 1, 1, 1, 8, "f(g(1))"),
        fix("call", "a.js", "javascript", 1, 1, 1, 8, "X", True),
        match("call", "a.js", "javascript", 1, 3, 1, 7, "g(1)"),
        fix("call", "a.js", "javascript", 1, 3, 1, 7, "X", False, "overlap"),
    ]
    assert read(root, "a.js") == "X;\n"


def test_same_range_overlap_resolved_by_rule_id(runner):
    root = runner.make_tree({"a.py": "x = VALUE\n"})
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "VALUE",
         "fix": {"kind": "replace", "template": "Z"}},
        {"id": "alpha", "kind": "regex", "pattern": "VAL\\w+",
         "fix": {"kind": "replace", "template": "A"}},
    ]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("alpha", "a.py", "python", 1, 5, 1, 10, "VALUE"),
        fix("alpha", "a.py", "python", 1, 5, 1, 10, "A", True),
        match("zeta", "a.py", "python", 1, 5, 1, 10, "VALUE"),
        fix("zeta", "a.py", "python", 1, 5, 1, 10, "Z", False, "overlap"),
    ]
    assert read(root, "a.py") == "x = A\n"


def test_partial_overlap_skipped(runner):
    root = runner.make_tree({"a.py": "abcdef\n"})
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abcd",
         "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "cdef",
         "fix": {"kind": "replace", "template": "2"}},
    ]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert out == [
        match("r1", "a.py", "python", 1, 1, 1, 5, "abcd"),
        fix("r1", "a.py", "python", 1, 1, 1, 5, "1", True),
        match("r2", "a.py", "python", 1, 3, 1, 7, "cdef"),
        fix("r2", "a.py", "python", 1, 3, 1, 7, "2", False, "overlap"),
    ]
    assert read(root, "a.py") == "1ef\n"


def test_adjacent_fixes_do_not_overlap(runner):
    root = runner.make_tree({"a.py": "abcd\n"})
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab",
         "fix": {"kind": "replace", "template": "X"}},
        {"id": "r2", "kind": "exact", "pattern": "cd",
         "fix": {"kind": "replace", "template": "Y"}},
    ]
    out = ok(runner.run(root, runner.write_rules(rules), ["--apply-fixes"]))
    assert [e for e in out if e.get("event") == "fix"] == [
        fix("r1", "a.py", "python", 1, 1, 1, 3, "X", True),
        fix("r2", "a.py", "python", 1, 3, 1, 5, "Y", True),
    ]
    assert read(root, "a.py") == "XY\n"

