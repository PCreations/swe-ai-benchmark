"""Acceptance tests for code_search.py (checkpoint 1: exact + regex rules on Python files)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 30

EXPECTED_KEYS = {"rule_id", "file", "language", "start", "end", "match"}


def run(root_dir, rules, extra_args=(), tmp_path=None):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )
    return proc


def parse_output(proc):
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n"), "each JSON object must be followed by a newline"
    lines = out[:-1].split("\n")
    result = []
    for line in lines:
        obj = json.loads(line)
        assert set(obj.keys()) == EXPECTED_KEYS, obj
        assert set(obj["start"].keys()) == {"line", "col"}
        assert set(obj["end"].keys()) == {"line", "col"}
        result.append(obj)
    return result


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


def write(path, content, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_bytes(content.encode(encoding))


SPEC_A_PY = (
    'print("hello world")\n'
    'print("plaintext")\n'
    'print("plaintext:")\n'
    'print("""\n'
    "hello\n"
    "hello world\n"
    '""")\n'
)

SPEC_RULES = [
    {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
    {"id": "regex_rule", "kind": "regex", "pattern": "^hello.*$", "regex_flags": ["i", "m"]},
]


def test_spec_example(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.py", SPEC_A_PY)
    proc = run(repo, SPEC_RULES, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_spec_example_exact_output_format(tmp_path):
    """Each line is a standalone JSON object; nothing else on stdout."""
    repo = tmp_path / "repo"
    write(repo / "A.py", SPEC_A_PY)
    proc = run(repo, SPEC_RULES, tmp_path=tmp_path)
    assert proc.returncode == 0
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 3
    for line in lines:
        assert isinstance(json.loads(line), dict)


def test_zero_matches_exit_zero_and_empty_output(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "nothere"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_empty_rules_array(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\n")
    proc = run(repo, [], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_empty_directory(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "x"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_only_py_files_scanned(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "TOKEN\n")
    write(repo / "b.txt", "TOKEN\n")
    write(repo / "c.pyc", "TOKEN\n")
    write(repo / "d.pyi", "TOKEN\n")
    write(repo / "e.ts", "TOKEN\n")  # .js is scanned since checkpoint 2
    write(repo / "py", "TOKEN\n")
    write(repo / "f.py.bak", "TOKEN\n")
    proc = run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("t", "a.py", 1, 1, 1, 6, "TOKEN")]


def test_nested_paths_relative_posix(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "pkg" / "sub" / "mod.py", "foo = 1\n")
    write(repo / "top.py", "  foo\n")
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("f", "pkg/sub/mod.py", 1, 1, 1, 4, "foo"),
        m("f", "top.py", 1, 3, 1, 6, "foo"),
    ]


def test_file_ordering_lexicographic(tmp_path):
    repo = tmp_path / "repo"
    # '/' (0x2f) < '_' (0x5f); 'B' < 'a'; 'a.py' vs 'a/...' : '.' (0x2e) < '/' (0x2f)
    for name in ["a_b.py", "a/b.py", "a.py", "B.py", "z.py"]:
        write(repo / name, "X\n")
    proc = run(repo, [{"id": "x", "kind": "exact", "pattern": "X"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    files = [o["file"] for o in parse_output(proc)]
    assert files == ["B.py", "a.py", "a/b.py", "a_b.py", "z.py"]


def test_ordering_by_line_col_then_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abc abc\nabc\n")
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "abc"},
        {"id": "alpha", "kind": "regex", "pattern": "ab"},
        {"id": "mid", "kind": "exact", "pattern": "c"},
    ]
    proc = run(repo, rules, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("alpha", "a.py", 1, 1, 1, 3, "ab"),
        m("zeta", "a.py", 1, 1, 1, 4, "abc"),
        m("mid", "a.py", 1, 3, 1, 4, "c"),
        m("alpha", "a.py", 1, 5, 1, 7, "ab"),
        m("zeta", "a.py", 1, 5, 1, 8, "abc"),
        m("mid", "a.py", 1, 7, 1, 8, "c"),
        m("alpha", "a.py", 2, 1, 2, 3, "ab"),
        m("zeta", "a.py", 2, 1, 2, 4, "abc"),
        m("mid", "a.py", 2, 3, 2, 4, "c"),
    ]


def test_exact_is_literal_not_regex(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = a.b(1)\ny = axb(1)\n")
    proc = run(repo, [{"id": "lit", "kind": "exact", "pattern": "a.b("}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("lit", "a.py", 1, 5, 1, 9, "a.b(")]


def test_exact_is_case_sensitive(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "Foo\nfoo\nFOO\n")
    proc = run(repo, [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "a.py", 2, 1, 2, 4, "foo")]


def test_matches_in_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# TODO here\ns = 'TODO'\n")
    proc = run(repo, [{"id": "todo", "kind": "exact", "pattern": "TODO"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("todo", "a.py", 1, 3, 1, 7, "TODO"),
        m("todo", "a.py", 2, 6, 2, 10, "TODO"),
    ]


def test_exact_multiline_pattern(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "def f():\n    return 1\n")
    proc = run(repo, [{"id": "ml", "kind": "exact", "pattern": "f():\n    ret"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("ml", "a.py", 1, 5, 2, 8, "f():\n    ret")]


def test_regex_case_sensitive_by_default(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "Hello\nhello\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "hel+o"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("r", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "Hello\nhello\n")
    proc = run(
        repo, [{"id": "r", "kind": "regex", "pattern": "hel+o", "regex_flags": ["i"]}], tmp_path=tmp_path
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("r", "a.py", 1, 1, 1, 6, "Hello"),
        m("r", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_without_m_anchors_whole_file(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abc = 1\nabc = 2\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "^abc"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("r", "a.py", 1, 1, 1, 4, "abc")]


def test_regex_with_m_anchors_each_line(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abc = 1\nabc = 2\n")
    proc = run(
        repo, [{"id": "r", "kind": "regex", "pattern": "^abc", "regex_flags": ["m"]}], tmp_path=tmp_path
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("r", "a.py", 1, 1, 1, 4, "abc"),
        m("r", "a.py", 2, 1, 2, 4, "abc"),
    ]


def test_regex_dot_does_not_cross_newline_without_s(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "start\nend\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "start.end"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == []


def test_regex_flag_s_multiline_match(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 'start'\ny = 'end'\n")
    proc = run(
        repo,
        [{"id": "r", "kind": "regex", "pattern": "start.*?end", "regex_flags": ["s"]}],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("r", "a.py", 1, 6, 2, 9, "start'\ny = 'end")]


def test_regex_all_flags_combined(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "pass\nBEGIN x\ny END\n")
    proc = run(
        repo,
        [{"id": "r", "kind": "regex", "pattern": "^begin.*?end$", "regex_flags": ["i", "m", "s"]}],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("r", "a.py", 2, 1, 3, 6, "BEGIN x\ny END")]


def test_regex_multiple_matches_on_one_line(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x1 = y22 + z333\n")
    proc = run(repo, [{"id": "num", "kind": "regex", "pattern": "[0-9]+"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("num", "a.py", 1, 2, 1, 3, "1"),
        m("num", "a.py", 1, 7, 1, 9, "22"),
        m("num", "a.py", 1, 13, 1, 16, "333"),
    ]


def test_explicit_languages_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "import os\n")
    proc = run(
        repo,
        [{"id": "imp", "kind": "exact", "pattern": "import", "languages": ["python"]}],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("imp", "a.py", 1, 1, 1, 7, "import")]


def test_non_ascii_columns_counted_in_characters(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "s = 'héllo wörld' # target\n")
    proc = run(repo, [{"id": "t", "kind": "exact", "pattern": "wörld"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("t", "a.py", 1, 12, 1, 17, "wörld")]


def test_non_ascii_match_output_roundtrips(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# 日本語\n")
    proc = run(repo, [{"id": "jp", "kind": "regex", "pattern": "日.語"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("jp", "a.py", 1, 3, 1, 6, "日本語")]


def test_undecodable_file_skipped_default_utf8(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "bad.py", b"x = '\xff\xfe TOKEN'\n")
    write(repo / "good.py", "TOKEN\n")
    proc = run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("t", "good.py", 1, 1, 1, 6, "TOKEN")]


def test_encoding_option_latin1(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "s = 'café TOKEN'\n", encoding="latin-1")
    proc = run(
        repo,
        [{"id": "t", "kind": "exact", "pattern": "café"}],
        extra_args=("--encoding", "latin-1"),
        tmp_path=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("t", "a.py", 1, 6, 1, 10, "café")]


def test_encoding_option_skips_files_failing_that_encoding(tmp_path):
    repo = tmp_path / "repo"
    # Valid UTF-8 but invalid ASCII -> skipped under --encoding ascii
    write(repo / "nonascii.py", "# é TOKEN\n")
    write(repo / "plain.py", "# TOKEN\n")
    proc = run(
        repo,
        [{"id": "t", "kind": "exact", "pattern": "TOKEN"}],
        extra_args=("--encoding", "ascii"),
        tmp_path=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("t", "plain.py", 1, 3, 1, 8, "TOKEN")]


def test_root_dir_with_trailing_slash(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "d" / "a.py", "foo\n")
    proc = run(str(repo) + "/", [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "d/a.py", 1, 1, 1, 4, "foo")]


def test_relative_root_dir(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo\n")
    proc = run("repo", [{"id": "f", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("f", "a.py", 1, 1, 1, 4, "foo")]


def test_file_without_trailing_newline(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\nlast_token")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "last_\\w+$"}], tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [m("r", "a.py", 2, 1, 2, 11, "last_token")]


def test_same_match_from_two_rules_both_reported(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "eval(x)\n")
    rules = [
        {"id": "r2", "kind": "regex", "pattern": "eval"},
        {"id": "r1", "kind": "exact", "pattern": "eval"},
    ]
    proc = run(repo, rules, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse_output(proc) == [
        m("r1", "a.py", 1, 1, 1, 5, "eval"),
        m("r2", "a.py", 1, 1, 1, 5, "eval"),
    ]
