"""Acceptance tests for checkpoint 4: selector rules and auto-fixes."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50

MATCH_KEYS = {"rule_id", "file", "language", "start", "end", "match"}
FIX_KEYS = {
    "event", "rule_id", "file", "language", "start", "end",
    "replacement", "applied", "skipped_reason",
}


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    result = []
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        if "event" in obj:
            assert set(obj) == FIX_KEYS, obj
        else:
            assert set(obj) - {"captures"} == MATCH_KEYS, obj
        result.append(obj)
    return result


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def pos(line, col):
    return {"line": line, "col": col}


def m(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
    obj = {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
    }
    if captures is not None:
        obj["captures"] = captures
    return obj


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


SPEC_MAIN = 'def run():\n    print("hello")\n    return 42\n'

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

SPEC_CAPTURES = {
    "$ARG": {
        "text": '"hello"',
        "ranges": [{"start": pos(2, 11), "end": pos(2, 18)}],
    }
}


def spec_expected(applied):
    # NOTE: the spec example prints end col 18 for `print("hello")`, which is
    # inconsistent with the end-exclusive convention used everywhere else
    # (14 chars starting at col 5 -> end col 19). We follow the convention.
    return [
        m("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'print("hello")', SPEC_CAPTURES),
        fx("py-print-to-logger", "main.py", "python", 2, 5, 2, 19, 'logger.info("hello")', applied),
        m("remove-returns", "main.py", "python", 3, 5, 3, 14, "return 42"),
        fx("remove-returns", "main.py", "python", 3, 5, 3, 14, "pass", applied),
    ]


# ---------------------------------------------------------------- spec examples


def test_spec_dry_run(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN)
    proc = run(repo, SPEC_RULES, tmp_path, ["--dry-run"])
    assert parse(proc) == spec_expected(False)
    assert (repo / "main.py").read_text(encoding="utf-8") == SPEC_MAIN


def test_spec_apply_fixes(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN)
    proc = run(repo, SPEC_RULES, tmp_path, ["--apply-fixes"])
    assert parse(proc) == spec_expected(True)
    assert (repo / "main.py").read_text(encoding="utf-8") == (
        'def run():\n    logger.info("hello")\n    pass\n'
    )


def test_no_flag_prints_only_matches_and_does_not_write(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN)
    proc = run(repo, SPEC_RULES, tmp_path)
    assert parse(proc) == [o for o in spec_expected(False) if "event" not in o]
    assert (repo / "main.py").read_text(encoding="utf-8") == SPEC_MAIN


def test_dry_run_and_apply_are_mutually_exclusive(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN)
    proc = run(repo, SPEC_RULES, tmp_path, ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert (repo / "main.py").read_text(encoding="utf-8") == SPEC_MAIN


def test_output_is_one_json_object_per_line(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN)
    proc = run(repo, SPEC_RULES, tmp_path, ["--dry-run"])
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 4
    for line in lines:
        assert isinstance(json.loads(line), dict)


# ---------------------------------------------------------------- templates


def test_match_placeholder_and_dollar_escape(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = foo\n")
    rules = [{
        "id": "r", "kind": "exact", "pattern": "foo",
        "fix": {"kind": "replace", "template": "$$[$MATCH]$$"},
    }]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("r", "a.py", "python", 1, 5, 1, 8, "foo"),
        fx("r", "a.py", "python", 1, 5, 1, 8, "$[foo]$", True),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = $[foo]$\n"


def test_empty_template_deletes_match(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1  # TODO remove\n")
    rules = [{
        "id": "r", "kind": "exact", "pattern": "  # TODO remove",
        "fix": {"kind": "replace", "template": ""},
    }]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("r", "a.py", "python", 1, 6, 1, 21, "  # TODO remove"),
        fx("r", "a.py", "python", 1, 6, 1, 21, "", True),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 1\n"


def test_regex_rule_fix_with_match_placeholder(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "var a = 1;\nvar b = 2;\n")
    rules = [{
        "id": "var-to-let", "kind": "regex", "pattern": "var (\\w+)",
        "languages": ["javascript"],
        "fix": {"kind": "replace", "template": "let /*$MATCH*/"},
    }]
    proc = run(repo, rules, tmp_path, ["--dry-run"])
    assert parse(proc) == [
        m("var-to-let", "a.js", "javascript", 1, 1, 1, 6, "var a"),
        fx("var-to-let", "a.js", "javascript", 1, 1, 1, 6, "let /*var a*/", False),
        m("var-to-let", "a.js", "javascript", 2, 1, 2, 6, "var b"),
        fx("var-to-let", "a.js", "javascript", 2, 1, 2, 6, "let /*var b*/", False),
    ]
    assert (repo / "a.js").read_text(encoding="utf-8") == "var a = 1;\nvar b = 2;\n"


def test_pattern_multiple_captures_in_template(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "y = add(a, b)\n")
    rules = [{
        "id": "swap", "kind": "pattern", "pattern": "add($X, $Y)", "languages": ["python"],
        "fix": {"kind": "replace", "template": "add($Y, $X) # $MATCH"},
    }]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    out = parse(proc)
    assert len(out) == 2
    assert out[0]["match"] == "add(a, b)"
    assert out[1] == fx("swap", "a.py", "python", 1, 5, 1, 14, "add(b, a) # add(a, b)", True)
    assert (repo / "a.py").read_text(encoding="utf-8") == "y = add(b, a) # add(a, b)\n"


def test_multiline_replacement_and_non_ascii(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "s = 'café'\nOLD\nt = 1\n")
    rules = [{
        "id": "r", "kind": "exact", "pattern": "OLD",
        "fix": {"kind": "replace", "template": "# é\nNEW"},
    }]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("r", "a.py", "python", 2, 1, 2, 4, "OLD"),
        fx("r", "a.py", "python", 2, 1, 2, 4, "# é\nNEW", True),
    ]
    assert (repo / "a.py").read_bytes() == "s = 'café'\n# é\nNEW\nt = 1\n".encode("utf-8")


def test_rules_without_fix_produce_no_fix_lines(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo bar\n")
    rules = [
        {"id": "a", "kind": "exact", "pattern": "foo"},
        {"id": "b", "kind": "exact", "pattern": "bar",
         "fix": {"kind": "replace", "template": "baz"}},
    ]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("a", "a.py", "python", 1, 1, 1, 4, "foo"),
        m("b", "a.py", "python", 1, 5, 1, 8, "bar"),
        fx("b", "a.py", "python", 1, 5, 1, 8, "baz", True),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "foo baz\n"


def test_multiple_fixes_on_same_line_and_multiple_files(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "b.py", "x = aa + aa\n")
    write(repo / "a/c.js", "aa(aa);\n")
    rules = [{
        "id": "r", "kind": "exact", "pattern": "aa",
        "fix": {"kind": "replace", "template": "bbbb"},
    }]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("r", "a/c.js", "javascript", 1, 1, 1, 3, "aa"),
        fx("r", "a/c.js", "javascript", 1, 1, 1, 3, "bbbb", True),
        m("r", "a/c.js", "javascript", 1, 4, 1, 6, "aa"),
        fx("r", "a/c.js", "javascript", 1, 4, 1, 6, "bbbb", True),
        m("r", "b.py", "python", 1, 5, 1, 7, "aa"),
        fx("r", "b.py", "python", 1, 5, 1, 7, "bbbb", True),
        m("r", "b.py", "python", 1, 10, 1, 12, "aa"),
        fx("r", "b.py", "python", 1, 10, 1, 12, "bbbb", True),
    ]
    assert (repo / "b.py").read_text(encoding="utf-8") == "x = bbbb + bbbb\n"
    assert (repo / "a/c.js").read_text(encoding="utf-8") == "bbbb(bbbb);\n"


def test_file_without_fixes_untouched(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "nothing here\n")
    write(repo / "b.py", "foo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo",
              "fix": {"kind": "replace", "template": "bar"}}]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert len(parse(proc)) == 2
    assert (repo / "a.py").read_text(encoding="utf-8") == "nothing here\n"
    assert (repo / "b.py").read_text(encoding="utf-8") == "bar\n"


# ---------------------------------------------------------------- conflicts


def test_overlapping_fix_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(bar)\n")
    rules = [
        {"id": "outer", "kind": "exact", "pattern": "foo(bar)",
         "fix": {"kind": "replace", "template": "X"}},
        {"id": "inner", "kind": "exact", "pattern": "bar",
         "fix": {"kind": "replace", "template": "Y"}},
    ]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("outer", "a.py", "python", 1, 1, 1, 9, "foo(bar)"),
        fx("outer", "a.py", "python", 1, 1, 1, 9, "X", True),
        m("inner", "a.py", "python", 1, 5, 1, 8, "bar"),
        fx("inner", "a.py", "python", 1, 5, 1, 8, "Y", False, "overlap"),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "X\n"


def test_overlap_same_start_resolved_by_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abcdef\n")
    rules = [
        {"id": "z-long", "kind": "exact", "pattern": "abcdef",
         "fix": {"kind": "replace", "template": "LONG"}},
        {"id": "a-short", "kind": "exact", "pattern": "abc",
         "fix": {"kind": "replace", "template": "SHORT"}},
    ]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("a-short", "a.py", "python", 1, 1, 1, 4, "abc"),
        fx("a-short", "a.py", "python", 1, 1, 1, 4, "SHORT", True),
        m("z-long", "a.py", "python", 1, 1, 1, 7, "abcdef"),
        fx("z-long", "a.py", "python", 1, 1, 1, 7, "LONG", False, "overlap"),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "SHORTdef\n"


def test_partial_overlap_later_start_skipped(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abcdef\n")
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "abcd",
         "fix": {"kind": "replace", "template": "1"}},
        {"id": "r0", "kind": "exact", "pattern": "cdef",
         "fix": {"kind": "replace", "template": "2"}},
    ]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("r1", "a.py", "python", 1, 1, 1, 5, "abcd"),
        fx("r1", "a.py", "python", 1, 1, 1, 5, "1", True),
        m("r0", "a.py", "python", 1, 3, 1, 7, "cdef"),
        fx("r0", "a.py", "python", 1, 3, 1, 7, "2", False, "overlap"),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "1ef\n"


def test_adjacent_fixes_do_not_overlap(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abcd\n")
    rules = [
        {"id": "r1", "kind": "exact", "pattern": "ab",
         "fix": {"kind": "replace", "template": "X"}},
        {"id": "r2", "kind": "exact", "pattern": "cd",
         "fix": {"kind": "replace", "template": "Y"}},
    ]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("r1", "a.py", "python", 1, 1, 1, 3, "ab"),
        fx("r1", "a.py", "python", 1, 1, 1, 3, "X", True),
        m("r2", "a.py", "python", 1, 3, 1, 5, "cd"),
        fx("r2", "a.py", "python", 1, 3, 1, 5, "Y", True),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "XY\n"


def test_skipped_fix_after_overlap_does_not_block_later_fix(tmp_path):
    # r-b overlaps r-a and is skipped; r-c overlaps only the skipped r-b,
    # so it must still be applied.
    repo = tmp_path / "repo"
    write(repo / "a.py", "aaaXbbbYccc\n")
    rules = [
        {"id": "r-a", "kind": "exact", "pattern": "aaaX",
         "fix": {"kind": "replace", "template": "1"}},
        {"id": "r-b", "kind": "exact", "pattern": "XbbbY",
         "fix": {"kind": "replace", "template": "2"}},
        {"id": "r-c", "kind": "exact", "pattern": "Yccc",
         "fix": {"kind": "replace", "template": "3"}},
    ]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    out = parse(proc)
    fixes = [o for o in out if "event" in o]
    assert [(f["rule_id"], f["applied"], f["skipped_reason"]) for f in fixes] == [
        ("r-a", True, None),
        ("r-b", False, "overlap"),
        ("r-c", True, None),
    ]
    assert (repo / "a.py").read_text(encoding="utf-8") == "1bbb3\n"


# ---------------------------------------------------------------- rule validation


@pytest.mark.parametrize("fix", [
    {"kind": "delete", "template": "x"},
    {"kind": "replace", "template": 5},
    {"kind": "replace"},
    "replace",
])
def test_invalid_fix_rejected(tmp_path, fix):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
    assert (repo / "a.py").read_text(encoding="utf-8") == "foo\n"


@pytest.mark.parametrize("rule", [
    {"id": "s", "kind": "selector", "selector": "not_a_node_type"},
    {"id": "s", "kind": "selector"},
    {"id": "s", "kind": "selector", "selector": 3},
    {"id": "s", "kind": "selector", "selector": "comment", "languages": ["kotlin"]},  # "rust" is valid since checkpoint 5
])
def test_invalid_selector_rule_rejected(tmp_path, rule):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# hi\n")
    proc = run(repo, [rule], tmp_path)
    assert proc.returncode != 0


# ---------------------------------------------------------------- selectors


def test_selector_return_statement_python_no_captures(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "def f():\n    return 1\n\ndef g():\n    return\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("ret", "a.py", "python", 2, 5, 2, 13, "return 1"),
        m("ret", "a.py", "python", 5, 5, 5, 11, "return"),
    ]


def test_selector_comment_all_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1  # py comment\n")
    write(repo / "b.js", "let y = 2; // js comment\n")
    write(repo / "c.cpp", "int z = 3; // cpp comment\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("c", "a.py", "python", 1, 8, 1, 20, "# py comment"),
        m("c", "b.js", "javascript", 1, 12, 1, 25, "// js comment"),
        m("c", "c.cpp", "cpp", 1, 12, 1, 26, "// cpp comment"),
    ]


def test_selector_respects_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# py\n")
    write(repo / "b.js", "// js\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["javascript"]}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("c", "b.js", "javascript", 1, 1, 1, 6, "// js"),
    ]


def test_selector_call_expression_across_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "y = g(1)\n")
    write(repo / "b.js", "const y = g(1);\n")
    write(repo / "c.cpp", "int f() { return g(1); }\n")
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("call", "a.py", "python", 1, 5, 1, 9, "g(1)"),
        m("call", "b.js", "javascript", 1, 11, 1, 15, "g(1)"),
        m("call", "c.cpp", "cpp", 1, 18, 1, 22, "g(1)"),
    ]


def test_selector_function_declaration_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\ndef f(a):\n    return a\n")
    rules = [{"id": "fn", "kind": "selector", "selector": "function_declaration",
              "languages": ["python"]}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("fn", "a.py", "python", 2, 1, 3, 13, "def f(a):\n    return a"),
    ]


def test_selector_class_declaration_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "class A:\n    pass\n")
    rules = [{"id": "cls", "kind": "selector", "selector": "class_declaration"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("cls", "a.py", "python", 1, 1, 2, 9, "class A:\n    pass"),
    ]


def test_selector_numeric_literal(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 42\n")
    write(repo / "b.js", "let y = 7;\n")
    write(repo / "c.cpp", "int z = 99;\n")
    rules = [{"id": "num", "kind": "selector", "selector": "numeric_literal"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("num", "a.py", "python", 1, 5, 1, 7, "42"),
        m("num", "b.js", "javascript", 1, 9, 1, 10, "7"),
        m("num", "c.cpp", "cpp", 1, 9, 1, 11, "99"),
    ]


def test_selector_identifier_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "a = b\n")
    rules = [{"id": "id", "kind": "selector", "selector": "identifier"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("id", "a.py", "python", 1, 1, 1, 2, "a"),
        m("id", "a.py", "python", 1, 5, 1, 6, "b"),
    ]


def test_selector_no_match_valid_type(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\n")
    rules = [{"id": "w", "kind": "selector", "selector": "while_statement"}]
    assert parse(run(repo, rules, tmp_path)) == []


def test_selector_fix_dry_run_js(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "foo(1);\n// note\n")
    rules = [{"id": "strip-comments", "kind": "selector", "selector": "comment",
              "fix": {"kind": "replace", "template": "/* removed: $MATCH */"}}]
    proc = run(repo, rules, tmp_path, ["--dry-run"])
    assert parse(proc) == [
        m("strip-comments", "a.js", "javascript", 2, 1, 2, 8, "// note"),
        fx("strip-comments", "a.js", "javascript", 2, 1, 2, 8,
           "/* removed: // note */", False),
    ]
    assert (repo / "a.js").read_text(encoding="utf-8") == "foo(1);\n// note\n"


def test_selector_fix_apply_cpp(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.cpp", "int main() {\n  return 0; // done\n}\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["cpp"],
              "fix": {"kind": "replace", "template": "/* ok */"}}]
    proc = run(repo, rules, tmp_path, ["--apply-fixes"])
    assert parse(proc) == [
        m("c", "a.cpp", "cpp", 2, 13, 2, 20, "// done"),
        fx("c", "a.cpp", "cpp", 2, 13, 2, 20, "/* ok */", True),
    ]
    assert (repo / "a.cpp").read_text(encoding="utf-8") == "int main() {\n  return 0; /* ok */\n}\n"
