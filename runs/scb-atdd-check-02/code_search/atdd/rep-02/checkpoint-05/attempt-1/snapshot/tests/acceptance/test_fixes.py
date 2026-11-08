"""Acceptance tests for selector rules and auto-fixes (checkpoint 4)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"


def setup(tmp_path, files, rules):
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8"))
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return repo, rules_file


def invoke(repo, rules_file, *extra):
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_file), *extra],
        capture_output=True,
        cwd=str(repo.parent),
        timeout=60,
    )


def run(tmp_path, files, rules, *extra):
    repo, rules_file = setup(tmp_path, files, rules)
    return repo, invoke(repo, rules_file, *extra)


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def read(repo, rel):
    return (repo / rel).read_bytes().decode("utf-8")


def pos(line, col):
    return {"line": line, "col": col}


def match(rule_id, file, lang, s, e, text, captures=None):
    d = {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(*s),
        "end": pos(*e),
        "match": text,
    }
    if captures is not None:
        d["captures"] = captures
    return d


def fix(rule_id, file, lang, s, e, replacement, applied, skipped=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(*s),
        "end": pos(*e),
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
SPEC_FILE = 'def run():\n    print("hello")\n    return 42\n'
SPEC_CAPS = {
    "$ARG": {"text": '"hello"', "ranges": [{"start": pos(2, 11), "end": pos(2, 18)}]}
}


def spec_expected(applied):
    # The spec example lists end col 18 for `print("hello")`, which is inconsistent with
    # its own exclusive-end convention (`"hello"` 11->18, `return 42` 5->14): a 14-char
    # match starting at col 5 ends at col 19. We follow the consistent semantics.
    return [
        match("py-print-to-logger", "main.py", "python", (2, 5), (2, 19), 'print("hello")', SPEC_CAPS),
        fix("py-print-to-logger", "main.py", "python", (2, 5), (2, 19), 'logger.info("hello")', applied),
        match("remove-returns", "main.py", "python", (3, 5), (3, 14), "return 42"),
        fix("remove-returns", "main.py", "python", (3, 5), (3, 14), "pass", applied),
    ]


# ---------------------------------------------------------------- spec examples


def test_spec_example_dry_run(tmp_path):
    repo, proc = run(tmp_path, {"main.py": SPEC_FILE}, SPEC_RULES, "--dry-run")
    assert parse(proc) == spec_expected(False)
    assert read(repo, "main.py") == SPEC_FILE


def test_spec_example_apply_fixes(tmp_path):
    repo, proc = run(tmp_path, {"main.py": SPEC_FILE}, SPEC_RULES, "--apply-fixes")
    assert parse(proc) == spec_expected(True)
    assert read(repo, "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_no_flag_prints_only_matches_and_does_not_write(tmp_path):
    repo, proc = run(tmp_path, {"main.py": SPEC_FILE}, SPEC_RULES)
    got = parse(proc)
    assert got == [spec_expected(False)[0], spec_expected(False)[2]]
    assert read(repo, "main.py") == SPEC_FILE


def test_flags_mutually_exclusive(tmp_path):
    repo, proc = run(tmp_path, {"main.py": SPEC_FILE}, SPEC_RULES, "--dry-run", "--apply-fixes")
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert read(repo, "main.py") == SPEC_FILE


def test_apply_twice_second_run_reflects_new_content(tmp_path):
    repo, rules_file = setup(tmp_path, {"main.py": SPEC_FILE}, SPEC_RULES)
    parse(invoke(repo, rules_file, "--apply-fixes"))
    # After the first run, print(...) is gone; only the new 'pass' remains (no return).
    assert parse(invoke(repo, rules_file, "--apply-fixes")) == []
    assert read(repo, "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


# ---------------------------------------------------------------- templates


def test_match_placeholder_and_literal_dollar(tmp_path):
    rules = [
        {
            "id": "wrap",
            "kind": "exact",
            "pattern": "foo",
            "fix": {"kind": "replace", "template": "$$($MATCH)$$"},
        }
    ]
    repo, proc = run(tmp_path, {"a.js": "x = foo;\n"}, rules, "--apply-fixes")
    assert parse(proc) == [
        match("wrap", "a.js", "javascript", (1, 5), (1, 8), "foo"),
        fix("wrap", "a.js", "javascript", (1, 5), (1, 8), "$(foo)$", True),
    ]
    assert read(repo, "a.js") == "x = $(foo)$;\n"


def test_empty_template_deletes_match(tmp_path):
    rules = [
        {
            "id": "del",
            "kind": "regex",
            "pattern": "\\s*# TODO.*",
            "languages": ["python"],
            "fix": {"kind": "replace", "template": ""},
        }
    ]
    src = "x = 1  # TODO remove\ny = 2\n"
    repo, proc = run(tmp_path, {"a.py": src}, rules, "--apply-fixes")
    got = parse(proc)
    assert got == [
        match("del", "a.py", "python", (1, 6), (1, 21), "  # TODO remove"),
        fix("del", "a.py", "python", (1, 6), (1, 21), "", True),
    ]
    assert read(repo, "a.py") == "x = 1\ny = 2\n"


def test_multiple_captures_swapped(tmp_path):
    rules = [
        {
            "id": "swap",
            "kind": "pattern",
            "languages": ["javascript"],
            "pattern": "f($A, $B)",
            "fix": {"kind": "replace", "template": "g($B, $A)"},
        }
    ]
    repo, proc = run(tmp_path, {"a.js": "f(1, x + 2);\n"}, rules, "--dry-run")
    got = parse(proc)
    assert got[1] == fix("swap", "a.js", "javascript", (1, 1), (1, 12), "g(x + 2, 1)", False)
    assert read(repo, "a.js") == "f(1, x + 2);\n"


def test_placeholder_uses_first_occurrence_text(tmp_path):
    rules = [
        {
            "id": "dup",
            "kind": "pattern",
            "languages": ["python"],
            "pattern": "eq($X, $X)",
            "fix": {"kind": "replace", "template": "True or $X"},
        }
    ]
    repo, proc = run(tmp_path, {"a.py": "eq(a, a)\n"}, rules, "--apply-fixes")
    got = parse(proc)
    assert got[1]["replacement"] == "True or a"
    assert read(repo, "a.py") == "True or a\n"


def test_placeholders_case_sensitive(tmp_path):
    rules = [
        {
            "id": "cs",
            "kind": "pattern",
            "languages": ["python"],
            "pattern": "h($X)",
            "fix": {"kind": "replace", "template": "k($X, $$x)"},
        }
    ]
    repo, proc = run(tmp_path, {"a.py": "h(1)\n"}, rules, "--dry-run")
    assert parse(proc)[1]["replacement"] == "k(1, $x)"


# ---------------------------------------------------------------- apply semantics


def test_multiple_fixes_on_same_line_applied_correctly(tmp_path):
    rules = [
        {
            "id": "rename",
            "kind": "exact",
            "pattern": "ab",
            "fix": {"kind": "replace", "template": "longer_name"},
        }
    ]
    repo, proc = run(tmp_path, {"a.py": "ab + ab + ab\nab\n"}, rules, "--apply-fixes")
    got = parse(proc)
    fixes = [r for r in got if r.get("event") == "fix"]
    assert [(f["start"], f["end"]) for f in fixes] == [
        (pos(1, 1), pos(1, 3)),
        (pos(1, 6), pos(1, 8)),
        (pos(1, 11), pos(1, 13)),
        (pos(2, 1), pos(2, 3)),
    ]
    assert all(f["applied"] is True and f["skipped_reason"] is None for f in fixes)
    # match line immediately precedes its fix line
    assert [("event" in r) for r in got] == [False, True] * 4
    assert read(repo, "a.py") == (
        "longer_name + longer_name + longer_name\nlonger_name\n"
    )


def test_multiline_replacement(tmp_path):
    rules = [
        {
            "id": "split",
            "kind": "exact",
            "pattern": "a = 1; b = 2",
            "languages": ["python"],
            "fix": {"kind": "replace", "template": "a = 1\nb = 2"},
        }
    ]
    repo, proc = run(tmp_path, {"a.py": "a = 1; b = 2\nc = 3\n"}, rules, "--apply-fixes")
    got = parse(proc)
    assert got[1]["replacement"] == "a = 1\nb = 2"
    assert read(repo, "a.py") == "a = 1\nb = 2\nc = 3\n"


def test_overlap_skipped_in_apply_mode(tmp_path):
    rules = [
        {
            "id": "b-inner",
            "kind": "exact",
            "pattern": "bar",
            "fix": {"kind": "replace", "template": "BAR"},
        },
        {
            "id": "a-outer",
            "kind": "exact",
            "pattern": "foobar",
            "fix": {"kind": "replace", "template": "X"},
        },
    ]
    repo, proc = run(tmp_path, {"a.py": "foobar\n"}, rules, "--apply-fixes")
    assert parse(proc) == [
        match("a-outer", "a.py", "python", (1, 1), (1, 7), "foobar"),
        fix("a-outer", "a.py", "python", (1, 1), (1, 7), "X", True),
        match("b-inner", "a.py", "python", (1, 4), (1, 7), "bar"),
        fix("b-inner", "a.py", "python", (1, 4), (1, 7), "BAR", False, "overlap"),
    ]
    assert read(repo, "a.py") == "X\n"


def test_overlap_same_start_resolved_by_rule_id(tmp_path):
    rules = [
        {
            "id": "z-rule",
            "kind": "exact",
            "pattern": "abc",
            "fix": {"kind": "replace", "template": "Z"},
        },
        {
            "id": "m-rule",
            "kind": "exact",
            "pattern": "ab",
            "fix": {"kind": "replace", "template": "M"},
        },
    ]
    repo, proc = run(tmp_path, {"a.py": "abc\n"}, rules, "--apply-fixes")
    got = parse(proc)
    fixes = [r for r in got if r.get("event") == "fix"]
    assert [(f["rule_id"], f["applied"], f["skipped_reason"]) for f in fixes] == [
        ("m-rule", True, None),
        ("z-rule", False, "overlap"),
    ]
    assert read(repo, "a.py") == "Mc\n"


def test_adjacent_fixes_do_not_overlap(tmp_path):
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab", "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "cd", "fix": {"kind": "replace", "template": "2"}},
    ]
    repo, proc = run(tmp_path, {"a.py": "abcd\n"}, rules, "--apply-fixes")
    fixes = [r for r in parse(proc) if r.get("event") == "fix"]
    assert [(f["rule_id"], f["applied"]) for f in fixes] == [("r1", True), ("r2", True)]
    assert read(repo, "a.py") == "12\n"


def test_rule_without_fix_emits_no_fix_line(tmp_path):
    rules = [
        {"id": "nofix", "kind": "exact", "pattern": "foo"},
        {"id": "withfix", "kind": "exact", "pattern": "bar", "fix": {"kind": "replace", "template": "baz"}},
    ]
    repo, proc = run(tmp_path, {"a.py": "foo bar\n"}, rules, "--apply-fixes")
    assert parse(proc) == [
        match("nofix", "a.py", "python", (1, 1), (1, 4), "foo"),
        match("withfix", "a.py", "python", (1, 5), (1, 8), "bar"),
        fix("withfix", "a.py", "python", (1, 5), (1, 8), "baz", True),
    ]
    assert read(repo, "a.py") == "foo baz\n"


def test_fixes_across_multiple_files_sorted(tmp_path):
    rules = [
        {"id": "r", "kind": "exact", "pattern": "old", "fix": {"kind": "replace", "template": "new"}},
    ]
    files = {"b.js": "old\n", "a.py": "old\n", "sub/c.cpp": "int old;\n", "untouched.py": "x\n"}
    repo, proc = run(tmp_path, files, rules, "--apply-fixes")
    got = parse(proc)
    assert [(r["file"], "event" in r) for r in got] == [
        ("a.py", False),
        ("a.py", True),
        ("b.js", False),
        ("b.js", True),
        ("sub/c.cpp", False),
        ("sub/c.cpp", True),
    ]
    assert got[5]["language"] == "cpp"
    assert read(repo, "a.py") == "new\n"
    assert read(repo, "b.js") == "new\n"
    assert read(repo, "sub/c.cpp") == "int new;\n"
    assert read(repo, "untouched.py") == "x\n"


def test_unicode_preserved_and_columns_in_characters(tmp_path):
    rules = [
        {"id": "r", "kind": "exact", "pattern": "old", "fix": {"kind": "replace", "template": "nëw"}},
    ]
    repo, proc = run(tmp_path, {"a.py": 's = "héllo"; old\n'}, rules, "--apply-fixes")
    got = parse(proc)
    assert got[1] == fix("r", "a.py", "python", (1, 14), (1, 17), "nëw", True)
    assert read(repo, "a.py") == 's = "héllo"; nëw\n'


def test_dry_run_never_writes_with_many_fixes(tmp_path):
    rules = [
        {"id": "r", "kind": "exact", "pattern": "x", "fix": {"kind": "replace", "template": "yy"}},
    ]
    src = "x = x\nx\n"
    repo, proc = run(tmp_path, {"a.py": src, "b.js": src}, rules, "--dry-run")
    got = parse(proc)
    fixes = [r for r in got if r.get("event") == "fix"]
    assert len(fixes) == 6
    assert all(f["applied"] is False and f["skipped_reason"] is None for f in fixes)
    assert read(repo, "a.py") == src
    assert read(repo, "b.js") == src


# ---------------------------------------------------------------- rule validation


def test_invalid_fix_kind_rejected(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "x", "fix": {"kind": "delete", "template": ""}}]
    repo, proc = run(tmp_path, {"a.py": "x\n"}, rules, "--apply-fixes")
    assert proc.returncode != 0
    assert read(repo, "a.py") == "x\n"


def test_non_string_template_rejected(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "x", "fix": {"kind": "replace", "template": 3}}]
    repo, proc = run(tmp_path, {"a.py": "x\n"}, rules, "--apply-fixes")
    assert proc.returncode != 0
    assert read(repo, "a.py") == "x\n"


def test_unknown_selector_rejected(tmp_path):
    rules = [{"id": "s", "kind": "selector", "selector": "not_a_node_type"}]
    _, proc = run(tmp_path, {"a.py": "x\n"}, rules)
    assert proc.returncode != 0


# ---------------------------------------------------------------- selector rules


def test_selector_python_return_no_captures(tmp_path):
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    src = "def f():\n    return 1\n\ndef g():\n    return\n"
    _, proc = run(tmp_path, {"a.py": src}, rules)
    assert parse(proc) == [
        match("ret", "a.py", "python", (2, 5), (2, 13), "return 1"),
        match("ret", "a.py", "python", (5, 5), (5, 11), "return"),
    ]


def test_selector_javascript_return(tmp_path):
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["javascript"]}]
    src = "function f() {\n  return 1;\n}\n"
    _, proc = run(tmp_path, {"a.js": src, "b.py": "def f():\n    return 2\n"}, rules)
    assert parse(proc) == [
        match("ret", "a.js", "javascript", (2, 3), (2, 12), "return 1;"),
    ]


def test_selector_cpp_return(tmp_path):
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["cpp"]}]
    src = "int f() {\n  return 0;\n}\n"
    _, proc = run(tmp_path, {"a.cpp": src}, rules)
    assert parse(proc) == [
        match("ret", "a.cpp", "cpp", (2, 3), (2, 12), "return 0;"),
    ]


def test_selector_comment_all_languages(tmp_path):
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    files = {"a.py": "x = 1  # note\n", "b.js": "// hi\nlet y;\n", "c.cpp": "int z; /* c */\n"}
    _, proc = run(tmp_path, files, rules)
    assert parse(proc) == [
        match("c", "a.py", "python", (1, 8), (1, 14), "# note"),
        match("c", "b.js", "javascript", (1, 1), (1, 6), "// hi"),
        match("c", "c.cpp", "cpp", (1, 8), (1, 15), "/* c */"),
    ]


def test_selector_if_statement_python(tmp_path):
    rules = [{"id": "if", "kind": "selector", "selector": "if_statement", "languages": ["python"]}]
    src = "if a:\n    b()\n"
    _, proc = run(tmp_path, {"a.py": src}, rules)
    assert parse(proc) == [match("if", "a.py", "python", (1, 1), (2, 8), "if a:\n    b()")]


def test_selector_with_match_template_fix(tmp_path):
    rules = [
        {
            "id": "cm",
            "kind": "selector",
            "selector": "comment",
            "languages": ["javascript"],
            "fix": {"kind": "replace", "template": "/* $MATCH */"},
        }
    ]
    repo, proc = run(tmp_path, {"a.js": "let a; // x\n"}, rules, "--apply-fixes")
    assert parse(proc) == [
        match("cm", "a.js", "javascript", (1, 8), (1, 12), "// x"),
        fix("cm", "a.js", "javascript", (1, 8), (1, 12), "/* // x */", True),
    ]
    assert read(repo, "a.js") == "let a; /* // x */\n"


def test_previous_rule_kinds_unaffected_by_dry_run(tmp_path):
    rules = [
        {"id": "e", "kind": "exact", "pattern": "TODO"},
        {"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]},
    ]
    src = "print(1)  # TODO\n"
    repo, proc = run(tmp_path, {"a.py": src}, rules, "--dry-run")
    got = parse(proc)
    assert [r["rule_id"] for r in got] == ["p", "e"]
    assert all("event" not in r for r in got)
    assert read(repo, "a.py") == src
