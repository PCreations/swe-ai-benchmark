import pytest

from conftest import parse_jsonl

MAIN_PY = 'def run():\n    print("hello")\n    return 42\n'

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


def pos(line, col):
    return {"line": line, "col": col}


def match_line(rule_id, file, lang, s, e, text, captures=None):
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


def fix_line(rule_id, file, lang, s, e, replacement, applied, skipped=None):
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


# NOTE: the spec example shows end col 18 for the 14-char `print("hello")`
# starting at col 5, contradicting its own capture range and the `return 42`
# line (exclusive end columns). As in test_patterns.py, the consistent
# exclusive convention from earlier checkpoints is used: end col 19.
PRINT_MATCH = match_line(
    "py-print-to-logger",
    "main.py",
    "python",
    (2, 5),
    (2, 19),
    'print("hello")',
    {"$ARG": {"text": '"hello"', "ranges": [{"start": pos(2, 11), "end": pos(2, 18)}]}},
)
RETURN_MATCH = match_line(
    "remove-returns", "main.py", "python", (3, 5), (3, 14), "return 42"
)


def read(tmp_path, rel):
    return (tmp_path / "repo" / rel).read_bytes().decode("utf-8")


# ---------------------------------------------------------------- spec examples


def test_spec_example_dry_run(run_search, tmp_path):
    proc = run_search({"main.py": MAIN_PY}, SPEC_RULES, ["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        PRINT_MATCH,
        fix_line("py-print-to-logger", "main.py", "python", (2, 5), (2, 19),
                 'logger.info("hello")', False),
        RETURN_MATCH,
        fix_line("remove-returns", "main.py", "python", (3, 5), (3, 14), "pass", False),
    ]
    assert read(tmp_path, "main.py") == MAIN_PY


def test_spec_example_apply_fixes(run_search, tmp_path):
    proc = run_search({"main.py": MAIN_PY}, SPEC_RULES, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        PRINT_MATCH,
        fix_line("py-print-to-logger", "main.py", "python", (2, 5), (2, 19),
                 'logger.info("hello")', True),
        RETURN_MATCH,
        fix_line("remove-returns", "main.py", "python", (3, 5), (3, 14), "pass", True),
    ]
    assert read(tmp_path, "main.py") == 'def run():\n    logger.info("hello")\n    pass\n'


def test_no_flag_prints_only_matches_and_does_not_write(run_search, tmp_path):
    proc = run_search({"main.py": MAIN_PY}, SPEC_RULES)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [PRINT_MATCH, RETURN_MATCH]
    assert read(tmp_path, "main.py") == MAIN_PY


def test_dry_run_and_apply_fixes_mutually_exclusive(run_search, tmp_path):
    proc = run_search({"main.py": MAIN_PY}, SPEC_RULES, ["--dry-run", "--apply-fixes"])
    assert proc.returncode != 0
    assert read(tmp_path, "main.py") == MAIN_PY


# ---------------------------------------------------------------- selectors


def test_selector_without_fix_has_no_captures(run_search):
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement"}]
    files = {
        "a.py": "def f():\n    return 1\n",
        "b.js": "function g() {\n  return 2;\n}\n",
        "c.cpp": "int h() {\n  return 3;\n}\n",
    }
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert [(o["file"], o["language"], o["start"], o["match"]) for o in out] == [
        ("a.py", "python", pos(2, 5), "return 1"),
        ("b.js", "javascript", pos(2, 3), "return 2;"),
        ("c.cpp", "cpp", pos(2, 3), "return 3;"),
    ]
    for o in out:
        assert "captures" not in o
        assert set(o) == {"rule_id", "file", "language", "start", "end", "match"}


def test_selector_languages_filter(run_search):
    rules = [
        {
            "id": "ret",
            "kind": "selector",
            "selector": "return_statement",
            "languages": ["javascript"],
        }
    ]
    files = {
        "a.py": "def f():\n    return 1\n",
        "b.js": "function g() {\n  return 2;\n}\n",
    }
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert [o["file"] for o in out] == ["b.js"]
    assert out[0]["end"] == pos(2, 12)


def test_selector_comment(run_search):
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    files = {"a.py": "x = 1  # note\n", "b.js": "// hi\nlet y = 2;\n"}
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert out == [
        match_line("c", "a.py", "python", (1, 8), (1, 14), "# note"),
        match_line("c", "b.js", "javascript", (1, 1), (1, 6), "// hi"),
    ]


def test_selector_invalid_node_type_is_error(run_search):
    rules = [{"id": "bad", "kind": "selector", "selector": "not_a_node_type"}]
    proc = run_search({"a.py": "x = 1\n"}, rules)
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_selector_missing_selector_is_error(run_search):
    rules = [{"id": "bad", "kind": "selector"}]
    proc = run_search({"a.py": "x = 1\n"}, rules)
    assert proc.returncode != 0
    assert proc.stdout == b""


# ---------------------------------------------------------------- templates


def test_exact_rule_fix_with_match_placeholder(run_search, tmp_path):
    rules = [
        {
            "id": "wrap",
            "kind": "exact",
            "pattern": "foo",
            "fix": {"kind": "replace", "template": "bar($MATCH)"},
        }
    ]
    src = "x = foo\n"
    proc = run_search({"a.py": src}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        match_line("wrap", "a.py", "python", (1, 5), (1, 8), "foo"),
        fix_line("wrap", "a.py", "python", (1, 5), (1, 8), "bar(foo)", True),
    ]
    assert read(tmp_path, "a.py") == "x = bar(foo)\n"


def test_double_dollar_renders_literal_dollar(run_search, tmp_path):
    rules = [
        {
            "id": "money",
            "kind": "regex",
            "pattern": "price",
            "fix": {"kind": "replace", "template": "$$price$$"},
        }
    ]
    proc = run_search({"a.js": "let price = 1;\n"}, rules, ["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert out[1]["replacement"] == "$price$"
    assert read(tmp_path, "a.js") == "let price = 1;\n"


def test_empty_template_deletes_match(run_search, tmp_path):
    rules = [
        {
            "id": "del",
            "kind": "exact",
            "pattern": "XXX",
            "fix": {"kind": "replace", "template": ""},
        }
    ]
    proc = run_search({"a.py": "aXXXb = 1\n"}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert out[1] == fix_line("del", "a.py", "python", (1, 2), (1, 5), "", True)
    assert read(tmp_path, "a.py") == "ab = 1\n"


def test_template_uses_multiple_captures(run_search, tmp_path):
    rules = [
        {
            "id": "swap",
            "kind": "pattern",
            "languages": ["javascript"],
            "pattern": "add($A, $B)",
            "fix": {"kind": "replace", "template": "add($B, $A)"},
        }
    ]
    proc = run_search({"a.js": "const r = add(x, y + 1);\n"}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert out[1]["replacement"] == "add(y + 1, x)"
    assert out[1]["applied"] is True
    assert read(tmp_path, "a.js") == "const r = add(y + 1, x);\n"


def test_placeholder_case_sensitive(run_search):
    rules = [
        {
            "id": "p",
            "kind": "pattern",
            "languages": ["python"],
            "pattern": "f($X)",
            "fix": {"kind": "replace", "template": "g($X)"},
        }
    ]
    proc = run_search({"a.py": "f(1)\n"}, rules, ["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert out[1]["replacement"] == "g(1)"


def test_multiline_match_replacement_and_unicode(run_search, tmp_path):
    rules = [
        {
            "id": "r",
            "kind": "regex",
            "pattern": "é+",
            "fix": {"kind": "replace", "template": "E"},
        }
    ]
    src = "s = 'ééé'\nt = 'aé'\n"
    proc = run_search({"a.py": src}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert out == [
        match_line("r", "a.py", "python", (1, 6), (1, 9), "ééé"),
        fix_line("r", "a.py", "python", (1, 6), (1, 9), "E", True),
        match_line("r", "a.py", "python", (2, 7), (2, 8), "é"),
        fix_line("r", "a.py", "python", (2, 7), (2, 8), "E", True),
    ]
    assert read(tmp_path, "a.py") == "s = 'E'\nt = 'aE'\n"


# ---------------------------------------------------------------- conflicts


def test_overlapping_fixes_skipped_in_apply_mode(run_search, tmp_path):
    rules = [
        {
            "id": "a-long",
            "kind": "exact",
            "pattern": "abcdef",
            "fix": {"kind": "replace", "template": "LONG"},
        },
        {
            "id": "b-inner",
            "kind": "exact",
            "pattern": "cd",
            "fix": {"kind": "replace", "template": "INNER"},
        },
    ]
    src = "x = 'abcdef'\n"
    proc = run_search({"a.py": src}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        match_line("a-long", "a.py", "python", (1, 6), (1, 12), "abcdef"),
        fix_line("a-long", "a.py", "python", (1, 6), (1, 12), "LONG", True),
        match_line("b-inner", "a.py", "python", (1, 8), (1, 10), "cd"),
        fix_line("b-inner", "a.py", "python", (1, 8), (1, 10), "INNER", False, "overlap"),
    ]
    assert read(tmp_path, "a.py") == "x = 'LONG'\n"


def test_same_start_overlap_resolved_by_rule_id(run_search, tmp_path):
    rules = [
        {
            "id": "zeta",
            "kind": "exact",
            "pattern": "foo",
            "fix": {"kind": "replace", "template": "Z"},
        },
        {
            "id": "alpha",
            "kind": "exact",
            "pattern": "foo",
            "fix": {"kind": "replace", "template": "A"},
        },
    ]
    proc = run_search({"a.py": "foo\n"}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        match_line("alpha", "a.py", "python", (1, 1), (1, 4), "foo"),
        fix_line("alpha", "a.py", "python", (1, 1), (1, 4), "A", True),
        match_line("zeta", "a.py", "python", (1, 1), (1, 4), "foo"),
        fix_line("zeta", "a.py", "python", (1, 1), (1, 4), "Z", False, "overlap"),
    ]
    assert read(tmp_path, "a.py") == "A\n"


def test_adjacent_fixes_both_applied(run_search, tmp_path):
    rules = [
        {
            "id": "r",
            "kind": "exact",
            "pattern": "ab",
            "fix": {"kind": "replace", "template": "X"},
        }
    ]
    proc = run_search({"a.py": "s = 'abab'\n"}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    fixes = [o for o in out if o.get("event") == "fix"]
    assert [f["applied"] for f in fixes] == [True, True]
    assert [f["skipped_reason"] for f in fixes] == [None, None]
    assert read(tmp_path, "a.py") == "s = 'XX'\n"


def test_rule_without_fix_emits_no_fix_line(run_search, tmp_path):
    rules = [
        {"id": "plain", "kind": "exact", "pattern": "foo"},
        {
            "id": "withfix",
            "kind": "exact",
            "pattern": "bar",
            "fix": {"kind": "replace", "template": "baz"},
        },
    ]
    proc = run_search({"a.py": "foo = bar\n"}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        match_line("plain", "a.py", "python", (1, 1), (1, 4), "foo"),
        match_line("withfix", "a.py", "python", (1, 7), (1, 10), "bar"),
        fix_line("withfix", "a.py", "python", (1, 7), (1, 10), "baz", True),
    ]
    assert read(tmp_path, "a.py") == "foo = baz\n"


def test_fixes_across_multiple_files_sorted(run_search, tmp_path):
    rules = [
        {
            "id": "r",
            "kind": "exact",
            "pattern": "old",
            "fix": {"kind": "replace", "template": "new"},
        }
    ]
    files = {"b.js": "old;\n", "a/x.py": "old\n", "c.cpp": "// old\n"}
    proc = run_search(files, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert [(o["file"], "event" in o) for o in out] == [
        ("a/x.py", False),
        ("a/x.py", True),
        ("b.js", False),
        ("b.js", True),
        ("c.cpp", False),
        ("c.cpp", True),
    ]
    assert read(tmp_path, "a/x.py") == "new\n"
    assert read(tmp_path, "b.js") == "new;\n"
    assert read(tmp_path, "c.cpp") == "// new\n"


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "fix",
    [
        {"kind": "delete", "template": "x"},
        {"template": "x"},
        {"kind": "replace", "template": 5},
        {"kind": "replace"},
        "replace",
    ],
)
def test_invalid_fix_object_is_error(run_search, tmp_path, fix):
    rules = [{"id": "r", "kind": "exact", "pattern": "foo", "fix": fix}]
    proc = run_search({"a.py": "foo\n"}, rules)
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert read(tmp_path, "a.py") == "foo\n"


# ---------------------------------------------------------------- extra coverage


def test_selector_cpp_include_excludes_newline(run_search):
    rules = [{"id": "inc", "kind": "selector", "selector": "import"}]
    proc = run_search({"a.cpp": "#include <vector>\nint x;\n"}, rules)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        match_line("inc", "a.cpp", "cpp", (1, 1), (1, 18), "#include <vector>")
    ]


def test_selector_method_declaration_only_inside_class(run_search):
    rules = [{"id": "m", "kind": "selector", "selector": "method_declaration"}]
    src = "def top():\n    pass\nclass A:\n    def m(self):\n        pass\n"
    proc = run_search({"a.py": src}, rules)
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert [o["start"] for o in out] == [pos(4, 5)]


def test_unknown_placeholder_left_verbatim(run_search):
    rules = [
        {
            "id": "p",
            "kind": "pattern",
            "languages": ["python"],
            "pattern": "f($X)",
            "fix": {"kind": "replace", "template": "g($x, $X, $MATCH)"},
        }
    ]
    proc = run_search({"a.py": "f(1)\n"}, rules, ["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout)[1]["replacement"] == "g($x, 1, f(1))"


def test_apply_preserves_crlf_line_endings(run_search, tmp_path):
    rules = [
        {
            "id": "r",
            "kind": "exact",
            "pattern": "old",
            "fix": {"kind": "replace", "template": "new"},
        }
    ]
    proc = run_search({"a.py": b"x = old\r\ny = old\r\n"}, rules, ["--apply-fixes"])
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "repo" / "a.py").read_bytes() == b"x = new\r\ny = new\r\n"
