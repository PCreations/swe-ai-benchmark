"""Acceptance tests for checkpoint 4: selector rules and auto-fixes (--dry-run / --apply-fixes)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 50


def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def run(repo: Path, rules, tmp_path: Path, *extra):
    rules_file = tmp_path / "rules_input.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(repo), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n"), f"output must end with newline: {out!r}"
    return [json.loads(line) for line in out.split("\n")[:-1]]


def make_repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    for name, content in files.items():
        write(repo / name, content)
    return repo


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


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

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
        # NOTE: the specification example prints end col 18 for this match, which is
        # inconsistent with its own exclusive-end convention (`return 42` -> col 14,
        # `"hello"` capture -> col 18).  `print("hello")` spans cols 5..18 inclusive,
        # so its exclusive end is col 19.
        mt("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$ARG": cap('"hello"', rng(2, 11, 2, 18))}),
        fx("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'logger.info("hello")', applied),
        mt("remove-returns", "main.py", "python", 3, 5, 3, 14, "return 42"),
        fx("remove-returns", "main.py", "python", 3, 5, 3, 14, "pass", applied),
    ]


def test_spec_example_dry_run(tmp_path):
    repo = make_repo(tmp_path, {"main.py": SPEC_MAIN})
    results = parse(run(repo, SPEC_RULES, tmp_path, "--dry-run"))
    assert results == spec_expected(False)
    assert read(repo / "main.py") == SPEC_MAIN


def test_spec_example_apply_fixes(tmp_path):
    repo = make_repo(tmp_path, {"main.py": SPEC_MAIN})
    results = parse(run(repo, SPEC_RULES, tmp_path, "--apply-fixes"))
    assert results == spec_expected(True)
    assert read(repo / "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_spec_example_no_flag_prints_only_matches(tmp_path):
    repo = make_repo(tmp_path, {"main.py": SPEC_MAIN})
    results = parse(run(repo, SPEC_RULES, tmp_path))
    assert results == [r for r in spec_expected(False) if "event" not in r]
    assert read(repo / "main.py") == SPEC_MAIN


def test_dry_run_and_apply_are_mutually_exclusive(tmp_path):
    repo = make_repo(tmp_path, {"main.py": SPEC_MAIN})
    proc = run(repo, SPEC_RULES, tmp_path, "--dry-run", "--apply-fixes")
    assert proc.returncode != 0
    assert read(repo / "main.py") == SPEC_MAIN


def test_output_is_raw_json_lines_with_match_before_fix(tmp_path):
    repo = make_repo(tmp_path, {"main.py": SPEC_MAIN})
    proc = run(repo, SPEC_RULES, tmp_path, "--dry-run")
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 4
    assert "event" not in json.loads(lines[0])
    assert json.loads(lines[1])["event"] == "fix"
    assert "event" not in json.loads(lines[2])
    assert json.loads(lines[3])["event"] == "fix"


# ---------------------------------------------------------------------------
# Fixes on exact / regex rules, template expansion
# ---------------------------------------------------------------------------


def test_exact_rule_fix_apply(tmp_path):
    src = "x = foo\ny = foo + foo\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "ren", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "barbaz"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("ren", "a.py", "python", 1, 5, 1, 8, "foo"),
        fx("ren", "a.py", "python", 1, 5, 1, 8, "barbaz", True),
        mt("ren", "a.py", "python", 2, 5, 2, 8, "foo"),
        fx("ren", "a.py", "python", 2, 5, 2, 8, "barbaz", True),
        mt("ren", "a.py", "python", 2, 11, 2, 14, "foo"),
        fx("ren", "a.py", "python", 2, 11, 2, 14, "barbaz", True),
    ]
    assert read(repo / "a.py") == "x = barbaz\ny = barbaz + barbaz\n"


def test_regex_rule_fix_with_match_placeholder(tmp_path):
    src = "// TODO fix\nint x = 1;\n"
    repo = make_repo(tmp_path, {"m.cpp": src})
    rules = [{"id": "todo", "kind": "regex", "pattern": "TODO", "languages": ["cpp"],
              "fix": {"kind": "replace", "template": "[$MATCH]"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("todo", "m.cpp", "cpp", 1, 4, 1, 8, "TODO"),
        fx("todo", "m.cpp", "cpp", 1, 4, 1, 8, "[TODO]", True),
    ]
    assert read(repo / "m.cpp") == "// [TODO] fix\nint x = 1;\n"


def test_dollar_dollar_renders_literal_dollar(tmp_path):
    src = "price = cost\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "d", "kind": "exact", "pattern": "cost",
              "fix": {"kind": "replace", "template": "$$MATCH + $MATCH$$"}}]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    assert results == [
        mt("d", "a.py", "python", 1, 9, 1, 13, "cost"),
        fx("d", "a.py", "python", 1, 9, 1, 13, "$MATCH + cost$", False),
    ]
    assert read(repo / "a.py") == src


def test_empty_template_deletes_match(tmp_path):
    src = "a = 1  # remove me\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "del", "kind": "exact", "pattern": "  # remove me",
              "fix": {"kind": "replace", "template": ""}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("del", "a.py", "python", 1, 6, 1, 19, "  # remove me"),
        fx("del", "a.py", "python", 1, 6, 1, 19, "", True),
    ]
    assert read(repo / "a.py") == "a = 1\n"


def test_pattern_fix_with_multiple_captures_swapped(tmp_path):
    src = "function f() {\n  return add(a, b);\n}\n"
    repo = make_repo(tmp_path, {"x.js": src})
    rules = [{"id": "swap", "kind": "pattern", "pattern": "add($X, $Y)",
              "languages": ["javascript"],
              "fix": {"kind": "replace", "template": "add($Y, $X) /* $MATCH */"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("swap", "x.js", "javascript", 2, 10, 2, 19, "add(a, b)",
           {"$X": cap("a", rng(2, 14, 2, 15)), "$Y": cap("b", rng(2, 17, 2, 18))}),
        fx("swap", "x.js", "javascript", 2, 10, 2, 19, "add(b, a) /* add(a, b) */", True),
    ]
    assert read(repo / "x.js") == "function f() {\n  return add(b, a) /* add(a, b) */;\n}\n"


def test_template_placeholders_are_case_sensitive(tmp_path):
    src = "print(x)\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "cs", "kind": "pattern", "pattern": "print($ARG)",
              "fix": {"kind": "replace", "template": "log($ARG)"}}]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    fixes = [r for r in results if r.get("event") == "fix"]
    assert fixes == [fx("cs", "a.py", "python", 1, 1, 1, 9, "log(x)", False)]


def test_repeated_capture_uses_first_occurrence_text(tmp_path):
    src = "y = v + v\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "dbl", "kind": "pattern", "pattern": "$A + $A", "languages": ["python"],
              "fix": {"kind": "replace", "template": "2 * $A"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("dbl", "a.py", "python", 1, 5, 1, 10, "v + v",
           {"$A": cap("v", rng(1, 5, 1, 6), rng(1, 9, 1, 10))}),
        fx("dbl", "a.py", "python", 1, 5, 1, 10, "2 * v", True),
    ]
    assert read(repo / "a.py") == "y = 2 * v\n"


def test_multiline_match_replacement(tmp_path):
    src = 'x = """\nab\ncd\n"""\nz = 1\n'
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "ml", "kind": "regex", "pattern": 'ab\\ncd', "fix": {"kind": "replace", "template": "Q"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("ml", "a.py", "python", 2, 1, 3, 3, "ab\ncd"),
        fx("ml", "a.py", "python", 2, 1, 3, 3, "Q", True),
    ]
    assert read(repo / "a.py") == 'x = """\nQ\n"""\nz = 1\n'


def test_rules_without_fix_emit_no_fix_lines(tmp_path):
    src = "foo bar\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [
        {"id": "a-nofix", "kind": "exact", "pattern": "foo"},
        {"id": "b-fix", "kind": "exact", "pattern": "bar", "fix": {"kind": "replace", "template": "BAR"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("a-nofix", "a.py", "python", 1, 1, 1, 4, "foo"),
        mt("b-fix", "a.py", "python", 1, 5, 1, 8, "bar"),
        fx("b-fix", "a.py", "python", 1, 5, 1, 8, "BAR", True),
    ]
    assert read(repo / "a.py") == "foo BAR\n"


def test_fixes_across_multiple_files_sorted_by_file(tmp_path):
    repo = make_repo(tmp_path, {
        "b.py": "old\n",
        "a.js": "var old = 1;\n",
        "sub/c.cpp": "int old;\n",
    })
    rules = [{"id": "r", "kind": "exact", "pattern": "old", "fix": {"kind": "replace", "template": "new"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("r", "a.js", "javascript", 1, 5, 1, 8, "old"),
        fx("r", "a.js", "javascript", 1, 5, 1, 8, "new", True),
        mt("r", "b.py", "python", 1, 1, 1, 4, "old"),
        fx("r", "b.py", "python", 1, 1, 1, 4, "new", True),
        mt("r", "sub/c.cpp", "cpp", 1, 5, 1, 8, "old"),
        fx("r", "sub/c.cpp", "cpp", 1, 5, 1, 8, "new", True),
    ]
    assert read(repo / "a.js") == "var new = 1;\n"
    assert read(repo / "b.py") == "new\n"
    assert read(repo / "sub" / "c.cpp") == "int new;\n"


def test_dry_run_does_not_modify_any_file(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "old\n", "b.js": "old;\n"})
    rules = [{"id": "r", "kind": "exact", "pattern": "old", "fix": {"kind": "replace", "template": "new"}}]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    assert [r["applied"] for r in results if r.get("event") == "fix"] == [False, False]
    assert read(repo / "a.py") == "old\n"
    assert read(repo / "b.js") == "old;\n"


def test_unmodified_files_untouched_by_apply(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "nothing here\n", "notes.txt": "old\n"})
    rules = [{"id": "r", "kind": "exact", "pattern": "old", "fix": {"kind": "replace", "template": "new"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == []
    assert read(repo / "a.py") == "nothing here\n"
    assert read(repo / "notes.txt") == "old\n"


# ---------------------------------------------------------------------------
# Conflict resolution
# ---------------------------------------------------------------------------


def test_overlapping_fix_from_later_start_is_skipped(tmp_path):
    src = "abcdef\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abcd", "fix": {"kind": "replace", "template": "X"}},
        {"id": "r2", "kind": "exact", "pattern": "cdef", "fix": {"kind": "replace", "template": "Y"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("r1", "a.py", "python", 1, 1, 1, 5, "abcd"),
        fx("r1", "a.py", "python", 1, 1, 1, 5, "X", True),
        mt("r2", "a.py", "python", 1, 3, 1, 7, "cdef"),
        fx("r2", "a.py", "python", 1, 3, 1, 7, "Y", False, "overlap"),
    ]
    assert read(repo / "a.py") == "Xef\n"


def test_same_start_overlap_resolved_by_rule_id(tmp_path):
    src = "hello world\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "hello", "fix": {"kind": "replace", "template": "Z"}},
        {"id": "alpha", "kind": "exact", "pattern": "hello world", "fix": {"kind": "replace", "template": "A"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    # NOTE (checkpoint 5, QA round 2): line order follows the plain-search
    # order (shorter match first at the same start, see test_qa5_round2.py);
    # the overlap is still resolved by rule id.
    assert results == [
        mt("zeta", "a.py", "python", 1, 1, 1, 6, "hello"),
        fx("zeta", "a.py", "python", 1, 1, 1, 6, "Z", False, "overlap"),
        mt("alpha", "a.py", "python", 1, 1, 1, 12, "hello world"),
        fx("alpha", "a.py", "python", 1, 1, 1, 12, "A", True),
    ]
    assert read(repo / "a.py") == "A\n"


def test_adjacent_fixes_do_not_overlap(tmp_path):
    src = "abcd\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab", "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "cd", "fix": {"kind": "replace", "template": "2"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert [r["applied"] for r in results if r.get("event") == "fix"] == [True, True]
    assert read(repo / "a.py") == "12\n"


def test_overlap_skip_chain_compares_against_applied_fixes(tmp_path):
    # r1 [1,5) applied; r2 [3,7) overlaps r1 -> skipped; r3 [6,8) overlaps only the
    # skipped r2, so it is applied.
    src = "abcdefgh\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abcd", "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "cdef", "fix": {"kind": "replace", "template": "2"}},
        {"id": "r3", "kind": "exact", "pattern": "fg", "fix": {"kind": "replace", "template": "3"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    fixes = [r for r in results if r.get("event") == "fix"]
    assert fixes == [
        fx("r1", "a.py", "python", 1, 1, 1, 5, "1", True),
        fx("r2", "a.py", "python", 1, 3, 1, 7, "2", False, "overlap"),
        fx("r3", "a.py", "python", 1, 6, 1, 8, "3", True),
    ]
    assert read(repo / "a.py") == "1e3h\n"


def test_multiple_fixes_on_same_line_keep_original_positions(tmp_path):
    src = "a = xx + xx + xx\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "r", "kind": "exact", "pattern": "xx", "fix": {"kind": "replace", "template": "longer_name"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    fixes = [r for r in results if r.get("event") == "fix"]
    assert fixes == [
        fx("r", "a.py", "python", 1, 5, 1, 7, "longer_name", True),
        fx("r", "a.py", "python", 1, 10, 1, 12, "longer_name", True),
        fx("r", "a.py", "python", 1, 15, 1, 17, "longer_name", True),
    ]
    assert read(repo / "a.py") == "a = longer_name + longer_name + longer_name\n"


# ---------------------------------------------------------------------------
# Selector rules
# ---------------------------------------------------------------------------


def test_selector_return_statement_match_has_no_captures(tmp_path):
    src = "def f(x):\n    if x:\n        return 1\n    return None\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("ret", "a.py", "python", 3, 9, 3, 17, "return 1"),
        mt("ret", "a.py", "python", 4, 5, 4, 16, "return None"),
    ]


def test_selector_default_languages_all(tmp_path):
    repo = make_repo(tmp_path, {
        "a.py": "def f():\n    return 1\n",
        "b.js": "function g() {\n  return 2;\n}\n",
        "c.cpp": "int h() {\n  return 3;\n}\n",
    })
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["file"], r["language"], r["start"]) for r in results] == [
        ("a.py", "python", pos(2, 5)),
        ("b.js", "javascript", pos(2, 3)),
        ("c.cpp", "cpp", pos(2, 3)),
    ]
    for r in results:
        assert "captures" not in r
        assert r["match"].startswith("return ")


def test_selector_language_filter(tmp_path):
    repo = make_repo(tmp_path, {
        "a.py": "def f():\n    return 1\n",
        "b.js": "function g() {\n  return 2;\n}\n",
    })
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert len(results) == 1
    assert results[0]["file"] == "b.js"


def test_selector_python_comment(tmp_path):
    src = "x = 1  # note\n# whole line\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("c", "a.py", "python", 1, 8, 1, 14, "# note"),
        mt("c", "a.py", "python", 2, 1, 2, 13, "# whole line"),
    ]


def test_selector_python_call_expression_nested(tmp_path):
    src = "f(g(x))\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("call", "a.py", "python", 1, 1, 1, 8, "f(g(x))"),
        mt("call", "a.py", "python", 1, 3, 1, 7, "g(x)"),
    ]


def test_selector_nested_fix_inner_skipped_as_overlap(tmp_path):
    src = "f(g(x))\n"
    repo = make_repo(tmp_path, {"a.py": src})
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression", "languages": ["python"],
              "fix": {"kind": "replace", "template": "CALL"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("call", "a.py", "python", 1, 1, 1, 8, "f(g(x))"),
        fx("call", "a.py", "python", 1, 1, 1, 8, "CALL", True),
        mt("call", "a.py", "python", 1, 3, 1, 7, "g(x)"),
        fx("call", "a.py", "python", 1, 3, 1, 7, "CALL", False, "overlap"),
    ]
    assert read(repo / "a.py") == "CALL\n"


def test_selector_js_string_literal_fix_with_match(tmp_path):
    src = "const a = 'hi';\n"
    repo = make_repo(tmp_path, {"a.js": src})
    rules = [{"id": "s", "kind": "selector", "selector": "string_literal", "languages": ["javascript"],
              "fix": {"kind": "replace", "template": "String($MATCH)"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("s", "a.js", "javascript", 1, 11, 1, 15, "'hi'"),
        fx("s", "a.js", "javascript", 1, 11, 1, 15, "String('hi')", True),
    ]
    assert read(repo / "a.js") == "const a = String('hi');\n"


def test_selector_cpp_return_with_fix_dry_run(tmp_path):
    src = "int main() {\n  return 0;\n}\n"
    repo = make_repo(tmp_path, {"m.cpp": src})
    rules = [{"id": "r", "kind": "selector", "selector": "return_statement", "languages": ["cpp"],
              "fix": {"kind": "replace", "template": "return 1;"}}]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    assert len(results) == 2
    match, fix = results
    assert "event" not in match and "captures" not in match
    assert match["start"] == pos(2, 3)
    assert match["match"].startswith("return 0")
    assert fix["event"] == "fix"
    assert fix["start"] == match["start"] and fix["end"] == match["end"]
    assert fix["replacement"] == "return 1;"
    assert fix["applied"] is False and fix["skipped_reason"] is None
    assert read(repo / "m.cpp") == src


# ---------------------------------------------------------------------------
# Rule validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_rule", [
    {"id": "x", "kind": "selector", "selector": "not_a_node_type"},
    {"id": "x", "kind": "selector"},
    {"id": "x", "kind": "exact", "pattern": "a", "fix": {"kind": "delete", "template": ""}},
    {"id": "x", "kind": "exact", "pattern": "a", "fix": {"kind": "replace", "template": 5}},
    {"id": "x", "kind": "exact", "pattern": "a", "fix": "replace"},
])
def test_invalid_rules_rejected(tmp_path, bad_rule):
    repo = make_repo(tmp_path, {"a.py": "a\n"})
    proc = run(repo, [bad_rule], tmp_path)
    assert proc.returncode != 0
    assert read(repo / "a.py") == "a\n"


# ---------------------------------------------------------------------------
# Additional scenarios
# ---------------------------------------------------------------------------


def test_apply_fixes_with_non_ascii_text(tmp_path):
    src = 's = "héllo"; t = "wörld"\n'
    repo = make_repo(tmp_path, {"a.js": src})
    rules = [{"id": "q", "kind": "selector", "selector": "string_literal", "languages": ["javascript"],
              "fix": {"kind": "replace", "template": "T($MATCH)"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    fixes = [r for r in results if r.get("event") == "fix"]
    assert fixes == [
        fx("q", "a.js", "javascript", 1, 5, 1, 12, 'T("héllo")', True),
        fx("q", "a.js", "javascript", 1, 18, 1, 25, 'T("wörld")', True),
    ]
    assert read(repo / "a.js") == 's = T("héllo"); t = T("wörld")\n'


def test_overlap_is_tracked_per_file(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "abcd\n", "b.py": "abcd\n"})
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abc", "fix": {"kind": "replace", "template": "1"}},
        {"id": "r2", "kind": "exact", "pattern": "bcd", "fix": {"kind": "replace", "template": "2"}},
    ]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    fixes = [(r["file"], r["rule_id"], r["applied"], r["skipped_reason"])
             for r in results if r.get("event") == "fix"]
    assert fixes == [
        ("a.py", "r1", True, None), ("a.py", "r2", False, "overlap"),
        ("b.py", "r1", True, None), ("b.py", "r2", False, "overlap"),
    ]
    assert read(repo / "a.py") == "1d\n"
    assert read(repo / "b.py") == "1d\n"


def test_cpp_selector_call_expression_fix(tmp_path):
    src = 'int main() {\n  printf("%d", 1);\n  return 0;\n}\n'
    repo = make_repo(tmp_path, {"m.cpp": src})
    rules = [{"id": "c", "kind": "selector", "selector": "call_expression", "languages": ["cpp"],
              "fix": {"kind": "replace", "template": "log($MATCH)"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("c", "m.cpp", "cpp", 2, 3, 2, 18, 'printf("%d", 1)'),
        fx("c", "m.cpp", "cpp", 2, 3, 2, 18, 'log(printf("%d", 1))', True),
    ]
    assert read(repo / "m.cpp") == 'int main() {\n  log(printf("%d", 1));\n  return 0;\n}\n'


def test_selector_rule_ignores_python_syntax_errors(tmp_path):
    repo = make_repo(tmp_path, {"bad.py": "def (:\n    return 1\n", "ok.py": "def f():\n    return 2\n"})
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [mt("ret", "ok.py", "python", 2, 5, 2, 13, "return 2")]


def test_apply_twice_is_stable_when_nothing_left_to_fix(tmp_path):
    repo = make_repo(tmp_path, {"a.py": "print(x)\n"})
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"],
              "fix": {"kind": "replace", "template": "log($A)"}}]
    parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert read(repo / "a.py") == "log(x)\n"
    assert parse(run(repo, rules, tmp_path, "--apply-fixes")) == []
    assert read(repo / "a.py") == "log(x)\n"
