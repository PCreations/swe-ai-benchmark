"""Acceptance tests for checkpoint 4: selector rules and auto-fixes (--dry-run / --apply-fixes)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def write(base, rel, content, encoding="utf-8"):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content.encode(encoding) if isinstance(content, str) else content)
    return p


def read(base, rel, encoding="utf-8"):
    return (Path(base) / rel).read_bytes().decode(encoding)


def pos(line, col):
    return {"line": line, "col": col}


def match(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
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


def fix(rule_id, file, lang, sl, sc, el, ec, replacement, applied, skipped=None):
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

ARG_CAP = {"$ARG": {"text": '"hello"', "ranges": [{"start": pos(2, 11), "end": pos(2, 18)}]}}


def spec_expected(applied):
    return [
        match("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'print("hello")', ARG_CAP),
        fix("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'logger.info("hello")', applied),
        match("remove-returns", "main.py", "python", 3, 5, 3, 14, "return 42"),
        fix("remove-returns", "main.py", "python", 3, 5, 3, 14, "pass", applied),
    ]


# ---------------------------------------------------------------- spec examples

def test_spec_dry_run(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "main.py", SPEC_MAIN)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--dry-run"]))
    assert out == spec_expected(False)
    assert read(repo, "main.py") == SPEC_MAIN


def test_spec_apply_fixes(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "main.py", SPEC_MAIN)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--apply-fixes"]))
    assert out == spec_expected(True)
    assert read(repo, "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_no_flag_prints_only_matches_and_does_not_write(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "main.py", SPEC_MAIN)
    out = parse(run(repo, SPEC_RULES, tmp_path))
    assert out == [r for r in spec_expected(False) if "event" not in r]
    assert read(repo, "main.py") == SPEC_MAIN


def test_dry_run_and_apply_fixes_are_mutually_exclusive(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "main.py", SPEC_MAIN)
    proc = run(repo, SPEC_RULES, tmp_path, ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert read(repo, "main.py") == SPEC_MAIN


def test_fix_line_has_exactly_required_keys(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "main.py", SPEC_MAIN)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--dry-run"]))
    fixes = [r for r in out if r.get("event") == "fix"]
    assert len(fixes) == 2
    for r in fixes:
        assert set(r) == {"event", "rule_id", "file", "language", "start", "end",
                          "replacement", "applied", "skipped_reason"}
    for r in out:
        if "event" not in r:
            assert "applied" not in r and "replacement" not in r


# ---------------------------------------------------------------- selector rules

def test_selector_return_statement_python_no_captures(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "def f():\n    return 1\n\ndef g():\n    return\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["python"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("ret", "a.py", "python", 2, 5, 2, 13, "return 1"),
        match("ret", "a.py", "python", 5, 5, 5, 11, "return"),
    ]
    for r in out:
        assert "captures" not in r


def test_selector_comment_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 1  # note\n# top\ns = '# not a comment'\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("c", "a.py", "python", 1, 8, 1, 14, "# note"),
        match("c", "a.py", "python", 2, 1, 2, 6, "# top"),
    ]


def test_selector_comment_javascript_and_cpp(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.js", "let a = 1; // js\n")
    write(repo, "b.cpp", "int x = 0; // cc\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("c", "a.js", "javascript", 1, 12, 1, 17, "// js"),
        match("c", "b.cpp", "cpp", 1, 12, 1, 17, "// cc"),
    ]


def test_selector_identifier_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "foo = bar\n")
    rules = [{"id": "id", "kind": "selector", "selector": "identifier"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("id", "a.py", "python", 1, 1, 1, 4, "foo"),
        match("id", "a.py", "python", 1, 7, 1, 10, "bar"),
    ]


def test_selector_respects_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "# py\n")
    write(repo, "b.js", "// js\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["javascript"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [match("c", "b.js", "javascript", 1, 1, 1, 6, "// js")]


def test_selector_invalid_value_is_error(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 1\n")
    rules = [{"id": "bad", "kind": "selector", "selector": "not_a_node_type"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0


def test_selector_missing_is_error(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 1\n")
    rules = [{"id": "bad", "kind": "selector"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0


def test_selector_with_fix_apply(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 1  # note\ny = 2\n")
    rules = [{"id": "strip", "kind": "selector", "selector": "comment", "languages": ["python"],
              "fix": {"kind": "replace", "template": ""}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("strip", "a.py", "python", 1, 8, 1, 14, "# note"),
        fix("strip", "a.py", "python", 1, 8, 1, 14, "", True),
    ]
    assert read(repo, "a.py") == "x = 1  \ny = 2\n"


# ---------------------------------------------------------------- templates

def test_exact_rule_fix_with_match_placeholder(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "foo()\n")
    rules = [{"id": "e", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "new_$MATCH"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("e", "a.py", "python", 1, 1, 1, 4, "foo"),
        fix("e", "a.py", "python", 1, 1, 1, 4, "new_foo", True),
    ]
    assert read(repo, "a.py") == "new_foo()\n"


def test_double_dollar_renders_literal_dollar(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.js", "price\n")
    rules = [{"id": "e", "kind": "exact", "pattern": "price",
              "fix": {"kind": "replace", "template": "$$price + $$$MATCH"}}]
    out = parse(run(repo, rules, tmp_path, ["--dry-run"]))
    assert out[1] == fix("e", "a.js", "javascript", 1, 1, 1, 6, "$price + $price", False)
    assert read(repo, "a.js") == "price\n"


def test_regex_rule_fix_dry_run(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 0x1F\n")
    rules = [{"id": "hex", "kind": "regex", "pattern": "0x[0-9A-F]+",
              "fix": {"kind": "replace", "template": "int('$MATCH', 16)"}}]
    out = parse(run(repo, rules, tmp_path, ["--dry-run"]))
    assert out == [
        match("hex", "a.py", "python", 1, 5, 1, 9, "0x1F"),
        fix("hex", "a.py", "python", 1, 5, 1, 9, "int('0x1F', 16)", False),
    ]


def test_pattern_fix_multiple_captures_and_case_sensitive(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.js", "assertEqual(foo(1), bar)\n")
    rules = [{"id": "swap", "kind": "pattern", "languages": ["javascript"],
              "pattern": "assertEqual($A, $B)",
              "fix": {"kind": "replace", "template": "expect($B).toBe($A)"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out[0]["rule_id"] == "swap" and "captures" in out[0]
    assert out[1] == fix("swap", "a.js", "javascript", 1, 1, 1, 25, "expect(bar).toBe(foo(1))", True)
    assert read(repo, "a.js") == "expect(bar).toBe(foo(1))\n"


def test_pattern_fix_repeated_metavariable_uses_first_occurrence(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "y = x + x\n")
    rules = [{"id": "dbl", "kind": "pattern", "languages": ["python"], "pattern": "$X + $X",
              "fix": {"kind": "replace", "template": "2 * $X"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out[1] == fix("dbl", "a.py", "python", 1, 5, 1, 10, "2 * x", True)
    assert read(repo, "a.py") == "y = 2 * x\n"


def test_multiline_replacement_and_multiple_fixes_in_one_file(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "print(1)\nz = 0\nprint(2)\n")
    rules = [{"id": "p", "kind": "pattern", "languages": ["python"], "pattern": "print($A)",
              "fix": {"kind": "replace", "template": "if DEBUG:\n    log($A)"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    fixes = [r for r in out if r.get("event") == "fix"]
    # positions refer to the original file
    assert fixes == [
        fix("p", "a.py", "python", 1, 1, 1, 9, "if DEBUG:\n    log(1)", True),
        fix("p", "a.py", "python", 3, 1, 3, 9, "if DEBUG:\n    log(2)", True),
    ]
    assert read(repo, "a.py") == "if DEBUG:\n    log(1)\nz = 0\nif DEBUG:\n    log(2)\n"


def test_unicode_columns_and_content_in_fix(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "s = 'héllo'; foo\n")
    rules = [{"id": "e", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "bär"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("e", "a.py", "python", 1, 14, 1, 17, "foo"),
        fix("e", "a.py", "python", 1, 14, 1, 17, "bär", True),
    ]
    assert read(repo, "a.py") == "s = 'héllo'; bär\n"


# ---------------------------------------------------------------- conflicts & ordering

def test_overlapping_fix_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "abcd\n")
    rules = [
        {"id": "r2", "kind": "exact", "pattern": "bcd", "fix": {"kind": "replace", "template": "Y"}},
        {"id": "r1", "kind": "exact", "pattern": "abc", "fix": {"kind": "replace", "template": "X"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("r1", "a.py", "python", 1, 1, 1, 4, "abc"),
        fix("r1", "a.py", "python", 1, 1, 1, 4, "X", True),
        match("r2", "a.py", "python", 1, 2, 1, 5, "bcd"),
        fix("r2", "a.py", "python", 1, 2, 1, 5, "Y", False, "overlap"),
    ]
    assert read(repo, "a.py") == "Xd\n"


def test_same_start_overlap_resolved_by_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "hello\n")
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "hello", "fix": {"kind": "replace", "template": "Z"}},
        {"id": "alpha", "kind": "exact", "pattern": "hel", "fix": {"kind": "replace", "template": "A"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("alpha", "a.py", "python", 1, 1, 1, 4, "hel"),
        fix("alpha", "a.py", "python", 1, 1, 1, 4, "A", True),
        match("zeta", "a.py", "python", 1, 1, 1, 6, "hello"),
        fix("zeta", "a.py", "python", 1, 1, 1, 6, "Z", False, "overlap"),
    ]
    assert read(repo, "a.py") == "Alo\n"


def test_adjacent_fixes_both_applied(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "abcd\n")
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab", "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "cd", "fix": {"kind": "replace", "template": "2"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    fixes = [r for r in out if r.get("event") == "fix"]
    assert [f["applied"] for f in fixes] == [True, True]
    assert [f["skipped_reason"] for f in fixes] == [None, None]
    assert read(repo, "a.py") == "12\n"


def test_rules_without_fix_emit_no_fix_lines(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "TODO x\n")
    rules = [
        {"id": "plain", "kind": "exact", "pattern": "TODO"},
        {"id": "fixer", "kind": "exact", "pattern": "x", "fix": {"kind": "replace", "template": "y"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("plain", "a.py", "python", 1, 1, 1, 5, "TODO"),
        match("fixer", "a.py", "python", 1, 6, 1, 7, "x"),
        fix("fixer", "a.py", "python", 1, 6, 1, 7, "y", True),
    ]
    assert read(repo, "a.py") == "TODO y\n"


def test_global_ordering_across_files(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "b.py", "foo\n")
    write(repo, "a.js", "x; foo\n")
    write(repo, "sub/c.cpp", "foo;\n")
    rules = [{"id": "f", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "bar"}}]
    out = parse(run(repo, rules, tmp_path, ["--dry-run"]))
    assert out == [
        match("f", "a.js", "javascript", 1, 4, 1, 7, "foo"),
        fix("f", "a.js", "javascript", 1, 4, 1, 7, "bar", False),
        match("f", "b.py", "python", 1, 1, 1, 4, "foo"),
        fix("f", "b.py", "python", 1, 1, 1, 4, "bar", False),
        match("f", "sub/c.cpp", "cpp", 1, 1, 1, 4, "foo"),
        fix("f", "sub/c.cpp", "cpp", 1, 1, 1, 4, "bar", False),
    ]
    assert read(repo, "b.py") == "foo\n"
    assert read(repo, "a.js") == "x; foo\n"
    assert read(repo, "sub/c.cpp") == "foo;\n"


def test_apply_fixes_across_files(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "b.py", "foo\n")
    write(repo, "sub/c.cpp", "foo;\n")
    write(repo, "notes.txt", "foo\n")
    rules = [{"id": "f", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "bar"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert len(out) == 4
    assert read(repo, "b.py") == "bar\n"
    assert read(repo, "sub/c.cpp") == "bar;\n"
    assert read(repo, "notes.txt") == "foo\n"


def test_apply_fixes_preserves_encoding(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "s = 'café'; old\n", encoding="latin-1")
    rules = [{"id": "e", "kind": "exact", "pattern": "old",
              "fix": {"kind": "replace", "template": "new"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes", "--encoding", "latin-1"]))
    assert out[1]["applied"] is True
    assert read(repo, "a.py", encoding="latin-1") == "s = 'café'; new\n"


# ---------------------------------------------------------------- validation

def test_invalid_fix_kind_is_error(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "foo\n")
    rules = [{"id": "e", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "delete", "template": ""}}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
    assert read(repo, "a.py") == "foo\n"


def test_non_string_template_is_error(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "foo\n")
    rules = [{"id": "e", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": 42}}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
    assert read(repo, "a.py") == "foo\n"
