"""Acceptance tests for selector rules and auto-fixes (--dry-run / --apply-fixes)."""
import json
import shutil
import subprocess
import sys

import pytest

from conftest import DATA_DIR, PROGRAM, PROJECT_ROOT

MATCH_KEYS = {"rule_id", "file", "language", "start", "end", "match"}
FIX_KEYS = {
    "event", "rule_id", "file", "language", "start", "end",
    "replacement", "applied", "skipped_reason",
}


class Run:
    def __init__(self, proc, root):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.root = root

    @property
    def lines(self):
        return [json.loads(l) for l in self.stdout.decode("utf-8").splitlines()]

    @property
    def fixes(self):
        return [o for o in self.lines if o.get("event") == "fix"]

    def read(self, rel):
        return (self.root / rel).read_bytes().decode("utf-8")


def run_cli(root, rules_path, *flags):
    cmd = [sys.executable, str(PROGRAM), str(root), "--rules", str(rules_path), *flags]
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, timeout=60)
    return Run(proc, root)


@pytest.fixture
def fx(tmp_path):
    def _run(files, rules, *flags):
        root = tmp_path / "repo"
        root.mkdir(exist_ok=True)
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content.encode("utf-8"))
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        return run_cli(root, rules_path, *flags)

    return _run


def pos(line, col):
    return {"line": line, "col": col}


def fix_line(rule_id, file, language, sl, sc, el, ec, replacement, applied, skipped=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped,
    }


def _rule(rid, kind, key, value, template, languages):
    r = {"id": rid, "kind": kind, key: value}
    if languages is not None:
        r["languages"] = languages
    if template is not None:
        r["fix"] = {"kind": "replace", "template": template}
    return r


def exact(rid, pat, template=None, languages=None):
    return _rule(rid, "exact", "pattern", pat, template, languages)


def pattern(rid, pat, template=None, languages=None):
    return _rule(rid, "pattern", "pattern", pat, template, languages)


def selector(rid, sel, template=None, languages=None):
    return _rule(rid, "selector", "selector", sel, template, languages)


def load_jsonl(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


SPEC_SRC = 'def run():\n    print("hello")\n    return 42\n'


# ---------------------------------------------------------------- spec examples

def _spec_copy(tmp_path):
    ex = DATA_DIR / "example_fixes"
    root = tmp_path / "repo"
    shutil.copytree(ex / "repo", root)
    return ex, root


def test_spec_example_dry_run_output_and_no_write(tmp_path):
    ex, root = _spec_copy(tmp_path)
    res = run_cli(root, ex / "rules.json", "--dry-run")
    assert res.returncode == 0, res.stderr
    assert res.lines == load_jsonl(ex / "expected_dry_run.jsonl")
    assert res.read("main.py") == SPEC_SRC


def test_spec_example_apply_fixes_output_and_file_rewritten(tmp_path):
    ex, root = _spec_copy(tmp_path)
    res = run_cli(root, ex / "rules.json", "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.lines == load_jsonl(ex / "expected_apply.jsonl")
    assert res.read("main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_spec_example_without_flags_prints_only_matches_and_no_write(tmp_path):
    ex, root = _spec_copy(tmp_path)
    res = run_cli(root, ex / "rules.json")
    assert res.returncode == 0, res.stderr
    expected = [o for o in load_jsonl(ex / "expected_dry_run.jsonl") if "event" not in o]
    assert res.lines == expected
    assert res.read("main.py") == SPEC_SRC


def test_dry_run_and_apply_fixes_are_mutually_exclusive(fx):
    res = fx({"a.py": "foo\n"}, [exact("r", "foo", "bar")], "--dry-run", "--apply-fixes")
    assert res.returncode != 0
    assert res.read("a.py") == "foo\n"


# ---------------------------------------------------------------- selector rules

def test_selector_python_return_statement_has_no_captures(fx):
    src = "def f():\n    return 1\n\ndef g():\n    return\n"
    res = fx({"a.py": src}, [selector("ret", "return_statement")])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        {"rule_id": "ret", "file": "a.py", "language": "python",
         "start": pos(2, 5), "end": pos(2, 13), "match": "return 1"},
        {"rule_id": "ret", "file": "a.py", "language": "python",
         "start": pos(5, 5), "end": pos(5, 11), "match": "return"},
    ]
    for o in res.lines:
        assert set(o) == MATCH_KEYS


def test_selector_comment_in_all_languages(fx):
    files = {
        "a.py": "x = 1  # py note\n",
        "b.js": "let y = 2; // js note\n",
        "c.cpp": "int z = 3; // cpp note\n",
    }
    res = fx(files, [selector("cmt", "comment")])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"], o["match"], o["start"], o["end"]) for o in res.lines] == [
        ("a.py", "python", "# py note", pos(1, 8), pos(1, 17)),
        ("b.js", "javascript", "// js note", pos(1, 12), pos(1, 22)),
        ("c.cpp", "cpp", "// cpp note", pos(1, 12), pos(1, 23)),
    ]


def test_selector_language_filter(fx):
    files = {"a.py": "# py\n", "b.js": "// js\n"}
    res = fx(files, [selector("cmt", "comment", languages=["javascript"])])
    assert res.returncode == 0, res.stderr
    assert [o["file"] for o in res.lines] == ["b.js"]


def test_selector_ignores_text_in_comments_and_strings(fx):
    src = '# return 1\ns = "return 2"\n'
    res = fx({"a.py": src}, [selector("ret", "return_statement")])
    assert res.returncode == 0, res.stderr
    assert res.lines == []


def test_selector_javascript_return_statement(fx):
    src = "function f() {\n  return x;\n}\n"
    res = fx({"a.js": src}, [selector("ret", "return_statement")])
    assert res.returncode == 0, res.stderr
    assert [(o["match"], o["start"], o["end"]) for o in res.lines] == [
        ("return x;", pos(2, 3), pos(2, 12)),
    ]


def test_selector_nested_call_expressions_both_reported(fx):
    res = fx({"a.py": "f(g(x))\n"}, [selector("call", "call_expression")])
    assert res.returncode == 0, res.stderr
    assert [(o["match"], o["start"], o["end"]) for o in res.lines] == [
        ("f(g(x))", pos(1, 1), pos(1, 8)),
        ("g(x)", pos(1, 3), pos(1, 7)),
    ]


def test_selector_mixed_with_exact_ordering(fx):
    src = "def f():\n    x = 1\n    return x\n"
    rules = [selector("b-ret", "return_statement"), exact("a-x", "x = 1")]
    res = fx({"a.py": src}, rules)
    assert res.returncode == 0, res.stderr
    assert [(o["rule_id"], o["start"]["line"]) for o in res.lines] == [("a-x", 2), ("b-ret", 3)]


@pytest.mark.parametrize("bad", ["not_a_node_type", "", "ReturnStatement", None])
def test_invalid_selector_is_error(fx, bad):
    rule = {"id": "s", "kind": "selector"}
    if bad is not None:
        rule["selector"] = bad
    res = fx({"a.py": "return_statement = 1\n"}, [rule])
    assert res.returncode != 0
    assert res.stdout == b""


# ---------------------------------------------------------------- fix validation

@pytest.mark.parametrize("fix", [
    {"kind": "delete", "template": ""},
    {"template": "x"},
    {"kind": "replace", "template": 5},
    {"kind": "replace"},
    "replace",
])
def test_invalid_fix_object_is_error_and_no_write(fx, fix):
    rule = {"id": "r", "kind": "exact", "pattern": "foo", "fix": fix}
    res = fx({"a.py": "foo\n"}, [rule], "--apply-fixes")
    assert res.returncode != 0
    assert res.read("a.py") == "foo\n"


# ---------------------------------------------------------------- templates

def test_fix_line_key_set(fx):
    res = fx({"a.py": "foo\n"}, [exact("r", "foo", "bar")], "--dry-run")
    assert res.returncode == 0, res.stderr
    assert len(res.fixes) == 1
    assert set(res.fixes[0]) == FIX_KEYS


def test_match_placeholder_expands_to_full_match(fx):
    res = fx({"a.py": "foo = 1\n"}, [exact("r", "foo", "[$MATCH]")], "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [fix_line("r", "a.py", "python", 1, 1, 1, 4, "[foo]", True)]
    assert res.read("a.py") == "[foo] = 1\n"


def test_double_dollar_renders_literal_dollar(fx):
    res = fx({"a.py": "foo\n"}, [exact("r", "foo", "$$MATCH $$ $MATCH$$")], "--dry-run")
    assert res.returncode == 0, res.stderr
    assert [f["replacement"] for f in res.fixes] == ["$MATCH $ foo$"]


def test_empty_template_deletes_match(fx):
    res = fx({"a.py": "keep DROP keep\n"}, [exact("r", "DROP ", "")], "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [fix_line("r", "a.py", "python", 1, 6, 1, 11, "", True)]
    assert res.read("a.py") == "keep keep\n"


def test_capture_placeholders_and_multiple_captures(fx):
    rules = [pattern("swap", "$A.add($B)", "$B + $A", ["python"])]
    res = fx({"a.py": "x.add(y.z)\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [f["replacement"] for f in res.fixes] == ["y.z + x"]
    assert res.read("a.py") == "y.z + x\n"


def test_repeated_capture_uses_first_occurrence_text(fx):
    rules = [pattern("dup", "f($A, $A)", "g($A)", ["python"])]
    res = fx({"a.py": "f(a,  a)\n"}, rules, "--dry-run")
    assert res.returncode == 0, res.stderr
    assert [f["replacement"] for f in res.fixes] == ["g(a)"]


def test_placeholders_are_case_sensitive_and_longest_name(fx):
    rules = [pattern("p", "f($X, $XY)", "$XY|$X|$MATCH", ["python"])]
    res = fx({"a.py": "f(1, 2)\n"}, rules, "--dry-run")
    assert res.returncode == 0, res.stderr
    assert [f["replacement"] for f in res.fixes] == ["2|1|f(1, 2)"]


def test_regex_fix_with_match_placeholder(fx):
    rules = [{"id": "num", "kind": "regex", "pattern": r"\d+",
              "fix": {"kind": "replace", "template": "N($MATCH)"}}]
    res = fx({"a.py": "a = 12 + 3\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.read("a.py") == "a = N(12) + N(3)\n"


def test_template_with_newlines_and_unicode(fx):
    rules = [exact("r", "X", "é\n  ü")]
    res = fx({"a.py": "a = X\nb = 1\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes[0]["replacement"] == "é\n  ü"
    assert res.read("a.py") == "a = é\n  ü\nb = 1\n"


# ---------------------------------------------------------------- modes

def test_no_flag_prints_no_fix_lines_and_does_not_write(fx):
    res = fx({"a.py": "foo\n"}, [exact("r", "foo", "bar")])
    assert res.returncode == 0, res.stderr
    assert res.lines == [{"rule_id": "r", "file": "a.py", "language": "python",
                          "start": pos(1, 1), "end": pos(1, 4), "match": "foo"}]
    assert res.read("a.py") == "foo\n"


def test_dry_run_does_not_write(fx):
    res = fx({"a.py": "foo foo\n"}, [exact("r", "foo", "bar")], "--dry-run")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [
        fix_line("r", "a.py", "python", 1, 1, 1, 4, "bar", False),
        fix_line("r", "a.py", "python", 1, 5, 1, 8, "bar", False),
    ]
    assert res.read("a.py") == "foo foo\n"


def test_rules_without_fix_produce_no_fix_lines(fx):
    rules = [exact("a-nofix", "foo"), exact("b-fix", "bar", "BAR")]
    res = fx({"a.py": "foo bar\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(o.get("event"), o["rule_id"]) for o in res.lines] == [
        (None, "a-nofix"), (None, "b-fix"), ("fix", "b-fix"),
    ]
    assert res.read("a.py") == "foo BAR\n"


def test_apply_multiple_fixes_same_line_reports_original_positions(fx):
    rules = [pattern("p", "print($A)", "log($A)", ["python"])]
    res = fx({"a.py": "print(aaaa); print(b)\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [
        fix_line("p", "a.py", "python", 1, 1, 1, 12, "log(aaaa)", True),
        fix_line("p", "a.py", "python", 1, 14, 1, 22, "log(b)", True),
    ]
    assert res.read("a.py") == "log(aaaa); log(b)\n"


def test_apply_multiline_match(fx):
    rules = [{"id": "blk", "kind": "regex", "pattern": "BEGIN.*?END", "regex_flags": ["s"],
              "fix": {"kind": "replace", "template": "BLOCK"}}]
    res = fx({"a.py": "x = 1\n# BEGIN\n# mid\n# END\ny = 2\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [fix_line("blk", "a.py", "python", 2, 3, 4, 6, "BLOCK", True)]
    assert res.read("a.py") == "x = 1\n# BLOCK\ny = 2\n"


def test_apply_across_files_and_languages(fx):
    files = {
        "a.js": "console.log(1);\n",
        "src/b.cpp": "int main() { return 0; }\n",
        "c.py": "untouched = 1\n",
    }
    rules = [
        pattern("js-log", "console.log($X)", "logger.debug($X)", ["javascript"]),
        selector("cpp-ret", "return_statement", "return 1;", ["cpp"]),
    ]
    res = fx(files, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(o.get("event"), o["file"], o["language"]) for o in res.lines] == [
        (None, "a.js", "javascript"), ("fix", "a.js", "javascript"),
        (None, "src/b.cpp", "cpp"), ("fix", "src/b.cpp", "cpp"),
    ]
    assert res.fixes[1] == fix_line("cpp-ret", "src/b.cpp", "cpp", 1, 14, 1, 23, "return 1;", True)
    assert res.read("a.js") == "logger.debug(1);\n"
    assert res.read("src/b.cpp") == "int main() { return 1; }\n"
    assert res.read("c.py") == "untouched = 1\n"


def test_apply_preserves_unicode_and_rest_of_file(fx):
    src = "s = 'héllo'  # ünïcode\nfoo()\n"
    res = fx({"a.py": src}, [exact("r", "foo", "bar")], "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [fix_line("r", "a.py", "python", 2, 1, 2, 4, "bar", True)]
    assert res.read("a.py") == "s = 'héllo'  # ünïcode\nbar()\n"


def test_apply_with_no_matches_leaves_files_and_prints_nothing(fx):
    res = fx({"a.py": "x = 1\n"}, [exact("r", "nope", "y")], "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.stdout == b""
    assert res.read("a.py") == "x = 1\n"


# ---------------------------------------------------------------- conflicts

def test_overlapping_fixes_later_one_skipped(fx):
    rules = [exact("r1", "foo bar", "A"), exact("r2", "bar baz", "B")]
    res = fx({"a.py": "foo bar baz\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(o.get("event"), o["rule_id"]) for o in res.lines] == [
        (None, "r1"), ("fix", "r1"), (None, "r2"), ("fix", "r2"),
    ]
    assert res.fixes == [
        fix_line("r1", "a.py", "python", 1, 1, 1, 8, "A", True),
        fix_line("r2", "a.py", "python", 1, 5, 1, 12, "B", False, "overlap"),
    ]
    assert res.read("a.py") == "A baz\n"


def test_same_range_tie_broken_by_rule_id(fx):
    rules = [exact("zeta", "foo", "Z"), exact("alpha", "foo", "A")]
    res = fx({"a.py": "foo\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(o.get("event"), o["rule_id"]) for o in res.lines] == [
        (None, "alpha"), ("fix", "alpha"), (None, "zeta"), ("fix", "zeta"),
    ]
    assert res.fixes == [
        fix_line("alpha", "a.py", "python", 1, 1, 1, 4, "A", True),
        fix_line("zeta", "a.py", "python", 1, 1, 1, 4, "Z", False, "overlap"),
    ]
    assert res.read("a.py") == "A\n"


def test_nested_selector_matches_inner_fix_skipped(fx):
    rules = [selector("call", "call_expression", "C", ["python"])]
    res = fx({"a.py": "f(g(x))\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.fixes == [
        fix_line("call", "a.py", "python", 1, 1, 1, 8, "C", True),
        fix_line("call", "a.py", "python", 1, 3, 1, 7, "C", False, "overlap"),
    ]
    assert res.read("a.py") == "C\n"


def test_adjacent_fixes_do_not_overlap(fx):
    rules = [exact("a", "ab", "1"), exact("b", "cd", "2")]
    res = fx({"a.py": "abcd\n"}, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [f["applied"] for f in res.fixes] == [True, True]
    assert res.read("a.py") == "12\n"


def test_overlap_is_per_file(fx):
    rules = [exact("r1", "foo bar", "A"), exact("r2", "bar", "B")]
    files = {"a.py": "foo bar\n", "b.py": "bar\n"}
    res = fx(files, rules, "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(f["file"], f["rule_id"], f["applied"], f["skipped_reason"]) for f in res.fixes] == [
        ("a.py", "r1", True, None),
        ("a.py", "r2", False, "overlap"),
        ("b.py", "r2", True, None),
    ]
    assert res.read("a.py") == "A\n"
    assert res.read("b.py") == "B\n"
