import json
import subprocess
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parents[2] / "code_search.py"


def run(root, rules, tmp_path, extra=()):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(PROG), str(root), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=50,
    )
    return proc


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


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


SPEC_A = (
    'print("hello world")\n'
    'print("plaintext")\n'
    'print("plaintext:")\n'
    'print("""\n'
    "hello\n"
    "hello world\n"
    '""")\n'
)


def test_spec_example(tmp_path):
    root = make_tree(tmp_path, {"A.py": SPEC_A})
    rules = [
        {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
        {"id": "regex_rule", "kind": "regex", "pattern": "^hello.*$", "regex_flags": ["i", "m"]},
    ]
    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_output_has_exact_keys(tmp_path):
    root = make_tree(tmp_path, {"A.py": "x = 1\n"})
    proc = run(root, [{"id": "r", "kind": "exact", "pattern": "x"}], tmp_path)
    assert proc.returncode == 0
    res = parse(proc)
    assert len(res) == 1
    assert set(res[0].keys()) == {"rule_id", "file", "language", "start", "end", "match"}
    assert set(res[0]["start"].keys()) == {"line", "col"}
    assert set(res[0]["end"].keys()) == {"line", "col"}


def test_zero_matches_exit_zero_empty_stdout(tmp_path):
    root = make_tree(tmp_path, {"A.py": "x = 1\n"})
    proc = run(root, [{"id": "r", "kind": "exact", "pattern": "nothing_here"}], tmp_path)
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_empty_directory(tmp_path):
    root = make_tree(tmp_path, {})
    proc = run(root, [{"id": "r", "kind": "exact", "pattern": "x"}], tmp_path)
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_exact_multiple_matches_same_line(tmp_path):
    root = make_tree(tmp_path, {"a.py": "foo(foo, foo)\n"})
    proc = run(root, [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [
        m("f", "a.py", 1, 1, 1, 4, "foo"),
        m("f", "a.py", 1, 5, 1, 8, "foo"),
        m("f", "a.py", 1, 10, 1, 13, "foo"),
    ]


def test_exact_is_literal_not_regex(tmp_path):
    root = make_tree(tmp_path, {"a.py": "a.b\naxb\nx = a.b()\n"})
    proc = run(root, [{"id": "lit", "kind": "exact", "pattern": "a.b"}], tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [
        m("lit", "a.py", 1, 1, 1, 4, "a.b"),
        m("lit", "a.py", 3, 5, 3, 8, "a.b"),
    ]


def test_exact_is_case_sensitive(tmp_path):
    root = make_tree(tmp_path, {"a.py": "Foo = foo\n"})
    proc = run(root, [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path)
    assert parse(proc) == [m("f", "a.py", 1, 7, 1, 10, "foo")]


def test_matches_in_comments_and_strings(tmp_path):
    root = make_tree(tmp_path, {"a.py": "# TODO fix\ns = 'TODO later'\n"})
    proc = run(root, [{"id": "todo", "kind": "exact", "pattern": "TODO"}], tmp_path)
    assert parse(proc) == [
        m("todo", "a.py", 1, 3, 1, 7, "TODO"),
        m("todo", "a.py", 2, 6, 2, 10, "TODO"),
    ]


def test_exact_multiline_pattern(tmp_path):
    root = make_tree(tmp_path, {"a.py": "x = 1\ny = 2\n"})
    proc = run(root, [{"id": "ml", "kind": "exact", "pattern": "1\ny"}], tmp_path)
    assert parse(proc) == [m("ml", "a.py", 1, 5, 2, 2, "1\ny")]


def test_regex_basic_no_flags(tmp_path):
    root = make_tree(tmp_path, {"a.py": "def foo():\n    pass\ndef bar_baz(x):\n    return x\n"})
    rules = [{"id": "defs", "kind": "regex", "pattern": r"def (\w+)\("}]
    proc = run(root, rules, tmp_path)
    assert parse(proc) == [
        m("defs", "a.py", 1, 1, 1, 9, "def foo("),
        m("defs", "a.py", 3, 1, 3, 13, "def bar_baz("),
    ]


def test_regex_case_sensitive_by_default(tmp_path):
    root = make_tree(tmp_path, {"a.py": "Hello\nhello\n"})
    proc = run(root, [{"id": "h", "kind": "regex", "pattern": "hello"}], tmp_path)
    assert parse(proc) == [m("h", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(tmp_path):
    root = make_tree(tmp_path, {"a.py": "Hello\nhello\nHELLO\n"})
    proc = run(root, [{"id": "h", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}], tmp_path)
    assert parse(proc) == [
        m("h", "a.py", 1, 1, 1, 6, "Hello"),
        m("h", "a.py", 2, 1, 2, 6, "hello"),
        m("h", "a.py", 3, 1, 3, 6, "HELLO"),
    ]


def test_regex_without_m_anchor_only_file_start(tmp_path):
    root = make_tree(tmp_path, {"a.py": "abc = 1\nabc = 2\n"})
    proc = run(root, [{"id": "a", "kind": "regex", "pattern": "^abc"}], tmp_path)
    assert parse(proc) == [m("a", "a.py", 1, 1, 1, 4, "abc")]


def test_regex_flag_m(tmp_path):
    root = make_tree(tmp_path, {"a.py": "abc = 1\nabc = 2\n"})
    proc = run(root, [{"id": "a", "kind": "regex", "pattern": "^abc", "regex_flags": ["m"]}], tmp_path)
    assert parse(proc) == [
        m("a", "a.py", 1, 1, 1, 4, "abc"),
        m("a", "a.py", 2, 1, 2, 4, "abc"),
    ]


def test_regex_flag_s_spans_lines(tmp_path):
    root = make_tree(tmp_path, {"a.py": "start\nmiddle\nend = 1\n"})
    rules = [
        {"id": "dot", "kind": "regex", "pattern": "start.*end"},
        {"id": "dots", "kind": "regex", "pattern": "start.*end", "regex_flags": ["s"]},
    ]
    proc = run(root, rules, tmp_path)
    assert parse(proc) == [m("dots", "a.py", 1, 1, 3, 4, "start\nmiddle\nend")]


def test_regex_multiline_match_end_position(tmp_path):
    root = make_tree(tmp_path, {"a.py": "x = [\n    1,\n    2]\n"})
    rules = [{"id": "list", "kind": "regex", "pattern": r"\[[^\]]*\]"}]
    proc = run(root, rules, tmp_path)
    assert parse(proc) == [m("list", "a.py", 1, 5, 3, 7, "[\n    1,\n    2]")]


def test_only_py_files_scanned(tmp_path):
    # e.js removed: JavaScript files are scanned since checkpoint 2.
    root = make_tree(
        tmp_path,
        {
            "a.py": "needle\n",
            "b.txt": "needle\n",
            "c.pyc": "needle\n",
            "d.pyi": "needle\n",
            "noext": "needle\n",
        },
    )
    proc = run(root, [{"id": "n", "kind": "exact", "pattern": "needle"}], tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("n", "a.py", 1, 1, 1, 7, "needle")]


def test_nested_dirs_posix_relative_paths(tmp_path):
    root = make_tree(
        tmp_path,
        {
            "pkg/sub/deep.py": "needle\n",
            "pkg/mod.py": "x = needle\n",
        },
    )
    proc = run(root, [{"id": "n", "kind": "exact", "pattern": "needle"}], tmp_path)
    assert parse(proc) == [
        m("n", "pkg/mod.py", 1, 5, 1, 11, "needle"),
        m("n", "pkg/sub/deep.py", 1, 1, 1, 7, "needle"),
    ]


def test_ordering_by_file_lexicographic(tmp_path):
    root = make_tree(
        tmp_path,
        {
            # "bb.py" rather than "b.py": on case-insensitive filesystems (macOS)
            # "b.py" and "B.py" collide and one file silently overwrites the other.
            "bb.py": "needle\n",
            "a.py": "needle\n",
            "B.py": "needle\n",
            "z/x.py": "needle\n",
            "c.py": "needle\n",
        },
    )
    proc = run(root, [{"id": "n", "kind": "exact", "pattern": "needle"}], tmp_path)
    files = [r["file"] for r in parse(proc)]
    assert files == ["B.py", "a.py", "bb.py", "c.py", "z/x.py"]


def test_ordering_line_col_then_rule_id(tmp_path):
    root = make_tree(tmp_path, {"a.py": "foo bar\nbar foo\n"})
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "foo"},
        {"id": "beta", "kind": "regex", "pattern": "bar"},
        {"id": "alpha", "kind": "regex", "pattern": "fo+"},
    ]
    proc = run(root, rules, tmp_path)
    assert parse(proc) == [
        m("alpha", "a.py", 1, 1, 1, 4, "foo"),
        m("zeta", "a.py", 1, 1, 1, 4, "foo"),
        m("beta", "a.py", 1, 5, 1, 8, "bar"),
        m("beta", "a.py", 2, 1, 2, 4, "bar"),
        m("alpha", "a.py", 2, 5, 2, 8, "foo"),
        m("zeta", "a.py", 2, 5, 2, 8, "foo"),
    ]


def test_languages_field_explicit_python(tmp_path):
    root = make_tree(tmp_path, {"a.py": "needle\n"})
    rules = [{"id": "n", "kind": "exact", "pattern": "needle", "languages": ["python"]}]
    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("n", "a.py", 1, 1, 1, 7, "needle")]


def test_undecodable_file_skipped(tmp_path):
    root = make_tree(
        tmp_path,
        {
            "bad.py": b"needle = '\xff\xfe\xe9'\n",
            "good.py": "needle\n",
        },
    )
    proc = run(root, [{"id": "n", "kind": "exact", "pattern": "needle"}], tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("n", "good.py", 1, 1, 1, 7, "needle")]


def test_encoding_option_latin1(tmp_path):
    root = make_tree(tmp_path, {"a.py": "s = 'café needle'\n".encode("latin-1")})
    rules = [{"id": "n", "kind": "exact", "pattern": "needle"}]
    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == []
    proc = run(root, rules, tmp_path, extra=["--encoding", "latin-1"])
    assert proc.returncode == 0
    assert parse(proc) == [m("n", "a.py", 1, 11, 1, 17, "needle")]


def test_encoding_non_ascii_match_text(tmp_path):
    root = make_tree(tmp_path, {"a.py": "s = 'café'\n".encode("latin-1")})
    rules = [{"id": "c", "kind": "exact", "pattern": "café"}]
    proc = run(root, rules, tmp_path, extra=["--encoding", "latin-1"])
    assert proc.returncode == 0
    assert parse(proc) == [m("c", "a.py", 1, 6, 1, 10, "café")]


def test_unicode_columns_count_characters(tmp_path):
    root = make_tree(tmp_path, {"a.py": "s = 'éè中' + needle\n"})
    proc = run(root, [{"id": "n", "kind": "exact", "pattern": "needle"}], tmp_path)
    assert parse(proc) == [m("n", "a.py", 1, 13, 1, 19, "needle")]


def test_no_trailing_newline_at_eof(tmp_path):
    root = make_tree(tmp_path, {"a.py": "x = 1\ny = needle"})
    proc = run(root, [{"id": "n", "kind": "regex", "pattern": "needle$"}], tmp_path)
    assert parse(proc) == [m("n", "a.py", 2, 5, 2, 11, "needle")]


def test_each_line_is_json_object(tmp_path):
    root = make_tree(tmp_path, {"a.py": "a\na\na\n"})
    proc = run(root, [{"id": "r", "kind": "exact", "pattern": "a"}], tmp_path)
    lines = proc.stdout.decode("utf-8").split("\n")
    assert lines[-1] == ""
    assert len(lines) == 4
    for line in lines[:-1]:
        assert isinstance(json.loads(line), dict)
