"""Acceptance tests for checkpoint 4: selector rules and auto-fixes."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parents[2] / "code_search.py"


def run(root, rules, tmp_path, extra=()):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROG), str(root), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=50,
    )


def parse(proc):
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def make_tree(tmp_path, files):
    root = tmp_path / "repo"
    root.mkdir()
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
    return root


def pos(line, col):
    return {"line": line, "col": col}


def m(rule_id, file, lang, s, e, text, captures=None):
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


def fx(rule_id, file, lang, s, e, replacement, applied, skipped=None):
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


def fix(template):
    return {"kind": "replace", "template": template}


def run_ok(tmp_path, files, rules, extra=()):
    root = make_tree(tmp_path, files)
    proc = run(root, rules, tmp_path, extra)
    assert proc.returncode == 0, proc.stderr
    return parse(proc), root


def read(root, name):
    return (root / name).read_bytes().decode("utf-8")


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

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
        m(
            # NOTE: the spec example prints end col 18 here, but 'print("hello")' is 14
            # characters starting at col 5, so the exclusive end used by every other range
            # (including "return 42" -> 14 and the $ARG capture -> 18) is col 19.
            "py-print-to-logger", "main.py", "python", (2, 5), (2, 19), 'print("hello")',
            {"$ARG": {"text": '"hello"', "ranges": [{"start": pos(2, 11), "end": pos(2, 18)}]}},
        ),
        fx("py-print-to-logger", "main.py", "python", (2, 5), (2, 19),
           'logger.info("hello")', applied),
        m("remove-returns", "main.py", "python", (3, 5), (3, 14), "return 42"),
        fx("remove-returns", "main.py", "python", (3, 5), (3, 14), "pass", applied),
    ]


def test_spec_example_dry_run(tmp_path):
    out, root = run_ok(tmp_path, {"main.py": SPEC_MAIN}, SPEC_RULES, ["--dry-run"])
    assert out == spec_expected(False)
    assert read(root, "main.py") == SPEC_MAIN


def test_spec_example_apply_fixes(tmp_path):
    out, root = run_ok(tmp_path, {"main.py": SPEC_MAIN}, SPEC_RULES, ["--apply-fixes"])
    assert out == spec_expected(True)
    assert read(root, "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_spec_example_no_flag_only_matches_no_write(tmp_path):
    out, root = run_ok(tmp_path, {"main.py": SPEC_MAIN}, SPEC_RULES)
    assert out == [r for r in spec_expected(False) if "event" not in r]
    assert read(root, "main.py") == SPEC_MAIN


def test_flags_mutually_exclusive(tmp_path):
    root = make_tree(tmp_path, {"main.py": SPEC_MAIN})
    proc = run(root, SPEC_RULES, tmp_path, ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert read(root, "main.py") == SPEC_MAIN


def test_raw_json_line_key_order_for_fix(tmp_path):
    root = make_tree(tmp_path, {"main.py": SPEC_MAIN})
    proc = run(root, SPEC_RULES, tmp_path, ["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").splitlines()
    fix_line = json.loads(lines[3])
    assert list(fix_line.keys()) == [
        "event", "rule_id", "file", "language", "start", "end",
        "replacement", "applied", "skipped_reason",
    ]


# --------------------------------------------------------------------------
# Template expansion
# --------------------------------------------------------------------------


def test_match_placeholder_and_dollar_escape(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("[$MATCH] costs $$5")}]
    out, root = run_ok(tmp_path, {"a.py": "x = foo\n"}, rules, ["--apply-fixes"])
    assert out == [
        m("r", "a.py", "python", (1, 5), (1, 8), "foo"),
        fx("r", "a.py", "python", (1, 5), (1, 8), "[foo] costs $5", True),
    ]
    assert read(root, "a.py") == "x = [foo] costs $5\n"


def test_empty_template_deletes_match(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "  # TODO", "fix": fix("")}]
    out, root = run_ok(tmp_path, {"a.py": "x = 1  # TODO\n"}, rules, ["--apply-fixes"])
    assert out[1] == fx("r", "a.py", "python", (1, 6), (1, 14), "", True)
    assert read(root, "a.py") == "x = 1\n"


def test_regex_rule_with_fix(tmp_path):
    rules = [{"id": "r", "kind": "regex", "pattern": "old_\\w+", "fix": fix("new($MATCH)")}]
    out, root = run_ok(tmp_path, {"a.py": "old_a(old_bb)\n"}, rules, ["--apply-fixes"])
    assert out == [
        m("r", "a.py", "python", (1, 1), (1, 6), "old_a"),
        fx("r", "a.py", "python", (1, 1), (1, 6), "new(old_a)", True),
        m("r", "a.py", "python", (1, 7), (1, 13), "old_bb"),
        fx("r", "a.py", "python", (1, 7), (1, 13), "new(old_bb)", True),
    ]
    assert read(root, "a.py") == "new(old_a)(new(old_bb))\n"


def test_multiple_captures_swap(tmp_path):
    rules = [{"id": "swap", "kind": "pattern", "pattern": "f($A, $B)", "fix": fix("f($B, $A)")}]
    out, root = run_ok(tmp_path, {"a.py": "f(1, foo)\n"}, rules, ["--dry-run"])
    assert out[1] == fx("swap", "a.py", "python", (1, 1), (1, 10), "f(foo, 1)", False)
    assert read(root, "a.py") == "f(1, foo)\n"


def test_repeated_capture_uses_first_occurrence_text(tmp_path):
    rules = [{"id": "r", "kind": "pattern", "pattern": "eq($X, $X)", "fix": fix("same($X)")}]
    out, root = run_ok(tmp_path, {"a.py": "eq(a,  a)\n"}, rules, ["--apply-fixes"])
    assert out[1] == fx("r", "a.py", "python", (1, 1), (1, 10), "same(a)", True)
    assert read(root, "a.py") == "same(a)\n"


def test_capture_placeholder_used_twice_and_with_match(tmp_path):
    rules = [{"id": "r", "kind": "pattern", "pattern": "g($V)", "fix": fix("$V+$V/*$MATCH*/")}]
    out, root = run_ok(tmp_path, {"a.js": "g(x);\n"}, rules, ["--apply-fixes"])
    assert out[1] == fx("r", "a.js", "javascript", (1, 1), (1, 5), "x+x/*g(x)*/", True)
    assert read(root, "a.js") == "x+x/*g(x)*/;\n"


def test_multiline_capture_replacement(tmp_path):
    src = "print(\n    a\n)\n"
    rules = [{"id": "r", "kind": "pattern", "pattern": "print($A)", "fix": fix("log($A)")}]
    out, root = run_ok(tmp_path, {"a.py": src}, rules, ["--apply-fixes"])
    assert out[1] == fx("r", "a.py", "python", (1, 1), (3, 2), "log(a)", True)
    assert read(root, "a.py") == "log(a)\n"


# --------------------------------------------------------------------------
# Applying / conflicts
# --------------------------------------------------------------------------


def test_multiple_fixes_with_length_changes(tmp_path):
    src = "aa = 1\nb = aa + aa\naa\n"
    rules = [{"id": "r", "kind": "exact", "pattern": "aa", "fix": fix("longer_name")}]
    out, root = run_ok(tmp_path, {"a.py": src}, rules, ["--apply-fixes"])
    fixes = [r for r in out if r.get("event") == "fix"]
    assert len(fixes) == 4
    assert all(f["applied"] is True and f["skipped_reason"] is None for f in fixes)
    assert read(root, "a.py") == (
        "longer_name = 1\nb = longer_name + longer_name\nlonger_name\n"
    )


def test_identical_range_overlap_skips_later_rule_id(tmp_path):
    rules = [
        {"id": "b-rule", "kind": "exact", "pattern": "foo", "fix": fix("B")},
        {"id": "a-rule", "kind": "exact", "pattern": "foo", "fix": fix("A")},
    ]
    out, root = run_ok(tmp_path, {"a.py": "foo\n"}, rules, ["--apply-fixes"])
    assert out == [
        m("a-rule", "a.py", "python", (1, 1), (1, 4), "foo"),
        fx("a-rule", "a.py", "python", (1, 1), (1, 4), "A", True),
        m("b-rule", "a.py", "python", (1, 1), (1, 4), "foo"),
        fx("b-rule", "a.py", "python", (1, 1), (1, 4), "B", False, "overlap"),
    ]
    assert read(root, "a.py") == "A\n"


def test_partial_overlap_skipped(tmp_path):
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abc", "fix": fix("X")},
        {"id": "r2", "kind": "exact", "pattern": "bcd", "fix": fix("Y")},
    ]
    out, root = run_ok(tmp_path, {"a.py": "abcde\n"}, rules, ["--apply-fixes"])
    assert out == [
        m("r1", "a.py", "python", (1, 1), (1, 4), "abc"),
        fx("r1", "a.py", "python", (1, 1), (1, 4), "X", True),
        m("r2", "a.py", "python", (1, 2), (1, 5), "bcd"),
        fx("r2", "a.py", "python", (1, 2), (1, 5), "Y", False, "overlap"),
    ]
    assert read(root, "a.py") == "Xde\n"


def test_adjacent_fixes_do_not_overlap(tmp_path):
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab", "fix": fix("1")},
        {"id": "r2", "kind": "exact", "pattern": "cd", "fix": fix("2")},
    ]
    out, root = run_ok(tmp_path, {"a.py": "abcd\n"}, rules, ["--apply-fixes"])
    fixes = [r for r in out if r.get("event") == "fix"]
    assert all(f["applied"] is True for f in fixes) and len(fixes) == 2
    assert read(root, "a.py") == "12\n"


def test_rule_without_fix_emits_only_matches(tmp_path):
    rules = [
        {"id": "nofix", "kind": "exact", "pattern": "x"},
        {"id": "withfix", "kind": "exact", "pattern": "y", "fix": fix("z")},
    ]
    out, root = run_ok(tmp_path, {"a.py": "x y\n"}, rules, ["--apply-fixes"])
    assert out == [
        m("nofix", "a.py", "python", (1, 1), (1, 2), "x"),
        m("withfix", "a.py", "python", (1, 3), (1, 4), "y"),
        fx("withfix", "a.py", "python", (1, 3), (1, 4), "z", True),
    ]
    assert read(root, "a.py") == "x z\n"


def test_apply_across_multiple_files_and_languages(tmp_path):
    files = {
        "b.js": "var tmp = 1;\n",
        "a/x.cpp": "int tmp = 2;\n",
        "c.py": "tmp = 3\n",
        "d.txt": "tmp\n",
    }
    rules = [{"id": "r", "kind": "exact", "pattern": "tmp", "fix": fix("val")}]
    out, root = run_ok(tmp_path, files, rules, ["--apply-fixes"])
    assert out == [
        m("r", "a/x.cpp", "cpp", (1, 5), (1, 8), "tmp"),
        fx("r", "a/x.cpp", "cpp", (1, 5), (1, 8), "val", True),
        m("r", "b.js", "javascript", (1, 5), (1, 8), "tmp"),
        fx("r", "b.js", "javascript", (1, 5), (1, 8), "val", True),
        m("r", "c.py", "python", (1, 1), (1, 4), "tmp"),
        fx("r", "c.py", "python", (1, 1), (1, 4), "val", True),
    ]
    assert read(root, "a/x.cpp") == "int val = 2;\n"
    assert read(root, "b.js") == "var val = 1;\n"
    assert read(root, "c.py") == "val = 3\n"
    assert read(root, "d.txt") == "tmp\n"


def test_language_filter_restricts_fixes(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "tmp", "languages": ["javascript"],
              "fix": fix("val")}]
    out, root = run_ok(tmp_path, {"a.py": "tmp\n", "b.js": "tmp\n"}, rules, ["--apply-fixes"])
    assert [r["file"] for r in out] == ["b.js", "b.js"]
    assert read(root, "a.py") == "tmp\n"
    assert read(root, "b.js") == "val\n"


def test_dry_run_reports_all_candidates_and_writes_nothing(tmp_path):
    src = "foo foo\n"
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix("bar")}]
    out, root = run_ok(tmp_path, {"a.py": src}, rules, ["--dry-run"])
    assert out == [
        m("r", "a.py", "python", (1, 1), (1, 4), "foo"),
        fx("r", "a.py", "python", (1, 1), (1, 4), "bar", False),
        m("r", "a.py", "python", (1, 5), (1, 8), "foo"),
        fx("r", "a.py", "python", (1, 5), (1, 8), "bar", False),
    ]
    assert read(root, "a.py") == src


def test_unicode_replacement_written_utf8(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "hello", "fix": fix("héllo ✓")}]
    out, root = run_ok(tmp_path, {"a.py": "é = 'hello'\n"}, rules, ["--apply-fixes"])
    assert out[1] == fx("r", "a.py", "python", (1, 6), (1, 11), "héllo ✓", True)
    assert read(root, "a.py") == "é = 'héllo ✓'\n"


def test_apply_preserves_other_content_and_no_trailing_newline(tmp_path):
    src = "a = 1\n\nb = old"
    rules = [{"id": "r", "kind": "exact", "pattern": "old", "fix": fix("new")}]
    out, root = run_ok(tmp_path, {"a.py": src}, rules, ["--apply-fixes"])
    assert read(root, "a.py") == "a = 1\n\nb = new"


def test_second_run_after_apply_finds_nothing(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "old", "fix": fix("new")}]
    root = make_tree(tmp_path, {"a.py": "old\n"})
    p1 = run(root, rules, tmp_path, ["--apply-fixes"])
    assert p1.returncode == 0, p1.stderr
    p2 = run(root, rules, tmp_path, ["--apply-fixes"])
    assert p2.returncode == 0, p2.stderr
    assert parse(p2) == []


# --------------------------------------------------------------------------
# Rule validation
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_fix",
    [
        {"kind": "delete", "template": ""},
        {"kind": "replace", "template": 5},
        {"kind": "replace", "template": None},
        {"template": "x"},
        "replace",
    ],
)
def test_invalid_fix_rejected(tmp_path, bad_fix):
    root = make_tree(tmp_path, {"a.py": "foo\n"})
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": bad_fix}]
    proc = run(root, rules, tmp_path, ["--apply-fixes"])
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert read(root, "a.py") == "foo\n"


@pytest.mark.parametrize("bad", ["no_such_node", "Return_Statement", "", 3])
def test_invalid_selector_rejected(tmp_path, bad):
    root = make_tree(tmp_path, {"a.py": "def f():\n    return 1\n"})
    rules = [{"id": "s", "kind": "selector", "selector": bad}]
    proc = run(root, rules, tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""


# --------------------------------------------------------------------------
# Selector rules
# --------------------------------------------------------------------------


def test_selector_python_return_statements(tmp_path):
    src = "def f(x):\n    if x:\n        return 1\n    return x + 2\n"
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["python"]}]
    out, _ = run_ok(tmp_path, {"a.py": src}, rules)
    assert out == [
        m("ret", "a.py", "python", (3, 9), (3, 17), "return 1"),
        m("ret", "a.py", "python", (4, 5), (4, 17), "return x + 2"),
    ]
    assert all("captures" not in r for r in out)


def test_selector_javascript_return_statement(tmp_path):
    src = "function f() {\n  return 7;\n}\n"
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    out, _ = run_ok(tmp_path, {"a.js": src}, rules)
    assert len(out) == 1
    r = out[0]
    assert r["rule_id"] == "ret" and r["file"] == "a.js" and r["language"] == "javascript"
    assert r["start"] == pos(2, 3)
    assert r["match"].startswith("return 7")
    assert "captures" not in r


def test_selector_cpp_return_statement(tmp_path):
    src = "int main() {\n    return 0;\n}\n"
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    out, _ = run_ok(tmp_path, {"m.cpp": src}, rules)
    assert len(out) == 1
    assert out[0]["language"] == "cpp" and out[0]["start"] == pos(2, 5)
    assert out[0]["match"].startswith("return 0")


def test_selector_language_filter(tmp_path):
    files = {"a.py": "def f():\n    return 1\n", "b.js": "function g() { return 2; }\n"}
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["javascript"]}]
    out, _ = run_ok(tmp_path, files, rules)
    assert [r["file"] for r in out] == ["b.js"]


def test_selector_python_comment_with_fix(tmp_path):
    src = "x = 1  # note\n# whole line\ny = '# not a comment'\n"
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["python"],
              "fix": fix("")}]
    out, root = run_ok(tmp_path, {"a.py": src}, rules, ["--apply-fixes"])
    assert out == [
        m("c", "a.py", "python", (1, 8), (1, 14), "# note"),
        fx("c", "a.py", "python", (1, 8), (1, 14), "", True),
        m("c", "a.py", "python", (2, 1), (2, 13), "# whole line"),
        fx("c", "a.py", "python", (2, 1), (2, 13), "", True),
    ]
    assert read(root, "a.py") == "x = 1  \n\ny = '# not a comment'\n"


def test_selector_fix_with_match_placeholder(tmp_path):
    src = "def f():\n    return 1\n"
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["python"], "fix": fix("pass  # was: $MATCH")}]
    out, root = run_ok(tmp_path, {"a.py": src}, rules, ["--apply-fixes"])
    assert out[1] == fx("ret", "a.py", "python", (2, 5), (2, 13),
                        "pass  # was: return 1", True)
    assert read(root, "a.py") == "def f():\n    pass  # was: return 1\n"


def test_selector_mixed_with_other_rules_ordering(tmp_path):
    src = "def f():\n    return foo\n"
    rules = [
        {"id": "z-exact", "kind": "exact", "pattern": "return"},
        {"id": "a-sel", "kind": "selector", "selector": "return_statement",
         "languages": ["python"]},
    ]
    out, _ = run_ok(tmp_path, {"a.py": src}, rules)
    assert out == [
        m("a-sel", "a.py", "python", (2, 5), (2, 15), "return foo"),
        m("z-exact", "a.py", "python", (2, 5), (2, 11), "return"),
    ]
