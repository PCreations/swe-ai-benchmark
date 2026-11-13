"""Acceptance tests for code_search.py (checkpoint 1: exact + regex rules on Python)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 30


def run(root_dir, rules, extra_args=(), tmp_path=None):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )
    return proc


def parse(proc):
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n"), "each JSON object must end with a newline"
    return [json.loads(line) for line in out.splitlines()]


def write(base, rel, content, encoding="utf-8"):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_bytes(content.encode(encoding))
    return p


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


SPEC_A = 'print("hello world")\nprint("plaintext")\nprint("plaintext:")\nprint("""\nhello\nhello world\n""")\n'

SPEC_RULES = [
    {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
    {"id": "regex_rule", "kind": "regex", "pattern": "^hello.*$", "regex_flags": ["i", "m"]},
]


def test_spec_example(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "A.py", SPEC_A)
    proc = run(repo, SPEC_RULES, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_output_objects_have_exactly_the_required_keys(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "A.py", SPEC_A)
    proc = run(repo, SPEC_RULES, tmp_path=tmp_path)
    assert proc.returncode == 0
    results = parse(proc)
    assert results
    for r in results:
        assert set(r) == {"rule_id", "file", "language", "start", "end", "match"}
        assert set(r["start"]) == {"line", "col"}
        assert set(r["end"]) == {"line", "col"}


def test_zero_matches_exit_zero_and_empty_stdout(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 1\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "nothere"}], tmp_path=tmp_path)
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_empty_directory(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "x"}], tmp_path=tmp_path)
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_only_py_files_scanned(tmp_path):
    # Checkpoint 2 added JavaScript/C++ extensions; .js is no longer excluded,
    # so this test now only checks non-source extensions are ignored.
    repo = tmp_path / "repo"
    write(repo, "a.py", "token\n")
    write(repo, "b.txt", "token\n")
    write(repo, "c.pyc", "token\n")
    write(repo, "d.pyw", "token\n")
    write(repo, "py", "token\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path=tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("r", "a.py", 1, 1, 1, 6, "token")]


def test_nested_paths_relative_posix(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "pkg/sub/mod.py", "    foo()\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("r", "pkg/sub/mod.py", 1, 5, 1, 8, "foo")]


def test_ordering_by_file_line_col_rule(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "b.py", "zz abc\nabc\n")
    write(repo, "a.py", "abc\n")
    write(repo, "C.py", "abc\n")
    write(repo, "a/z.py", "abc\n")
    rules = [
        {"id": "z_rule", "kind": "exact", "pattern": "abc"},
        {"id": "a_rule", "kind": "regex", "pattern": "a.c"},
    ]
    proc = run(repo, rules, tmp_path=tmp_path)
    assert proc.returncode == 0
    files = ["C.py", "a.py", "a/z.py"]
    expected = []
    for f in files:
        expected.append(m("a_rule", f, 1, 1, 1, 4, "abc"))
        expected.append(m("z_rule", f, 1, 1, 1, 4, "abc"))
    expected += [
        m("a_rule", "b.py", 1, 4, 1, 7, "abc"),
        m("z_rule", "b.py", 1, 4, 1, 7, "abc"),
        m("a_rule", "b.py", 2, 1, 2, 4, "abc"),
        m("z_rule", "b.py", 2, 1, 2, 4, "abc"),
    ]
    assert parse(proc) == expected


def test_multiple_exact_matches_on_same_line(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = foo + foo\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert parse(proc) == [
        m("r", "a.py", 1, 5, 1, 8, "foo"),
        m("r", "a.py", 1, 11, 1, 14, "foo"),
    ]


def test_exact_is_literal_not_regex(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "a.b\naxb\nx = [1]*\n")
    rules = [
        {"id": "dot", "kind": "exact", "pattern": "a.b"},
        {"id": "brk", "kind": "exact", "pattern": "[1]*"},
    ]
    proc = run(repo, rules, tmp_path=tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [
        m("dot", "a.py", 1, 1, 1, 4, "a.b"),
        m("brk", "a.py", 3, 5, 3, 9, "[1]*"),
    ]


def test_exact_is_case_sensitive(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "Foo\nfoo\nFOO\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "foo"}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 2, 1, 2, 4, "foo")]


def test_matches_in_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "# secret here\ns = 'secret'\nsecret = 1\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "secret"}], tmp_path=tmp_path)
    assert parse(proc) == [
        m("r", "a.py", 1, 3, 1, 9, "secret"),
        m("r", "a.py", 2, 6, 2, 12, "secret"),
        m("r", "a.py", 3, 1, 3, 7, "secret"),
    ]


def test_exact_multiline_pattern(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 1\ny = 2\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "1\ny"}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 1, 5, 2, 2, "1\ny")]


def test_regex_without_flags_is_case_sensitive(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "Hello\nhello\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "hel+o"}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "Hello\nhello\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "hel+o", "regex_flags": ["i"]}], tmp_path=tmp_path)
    assert parse(proc) == [
        m("r", "a.py", 1, 1, 1, 6, "Hello"),
        m("r", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_without_m_anchors_to_file_start(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "def a(): pass\ndef b(): pass\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "^def \\w+"}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 1, 1, 1, 6, "def a")]


def test_regex_flag_m(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "def a(): pass\ndef b(): pass\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "^def \\w+", "regex_flags": ["m"]}], tmp_path=tmp_path)
    assert parse(proc) == [
        m("r", "a.py", 1, 1, 1, 6, "def a"),
        m("r", "a.py", 2, 1, 2, 6, "def b"),
    ]


def test_regex_dot_does_not_cross_lines_without_s(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "start\nend\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "start.end"}], tmp_path=tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == []


def test_regex_flag_s_multiline_match_coordinates(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "x = 0  # BEGIN\nmiddle\nEND here\n")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "BEGIN.*?END", "regex_flags": ["s"]}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 1, 10, 3, 4, "BEGIN\nmiddle\nEND")]


def test_regex_combined_flags_ims(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "pass\nBEGIN\nx\nend\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "^begin.*?^end$", "regex_flags": ["i", "m", "s"]}]
    proc = run(repo, rules, tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 2, 1, 4, 4, "BEGIN\nx\nend")]


def test_regex_multiple_matches_non_overlapping(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "v = 12 + 345\n")
    proc = run(repo, [{"id": "num", "kind": "regex", "pattern": "[0-9]+"}], tmp_path=tmp_path)
    assert parse(proc) == [
        m("num", "a.py", 1, 5, 1, 7, "12"),
        m("num", "a.py", 1, 10, 1, 13, "345"),
    ]


def test_languages_field_explicit_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "import os\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "import", "languages": ["python"]}]
    proc = run(repo, rules, tmp_path=tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("r", "a.py", 1, 1, 1, 7, "import")]


def test_undecodable_file_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "bad.py", b"x = '\xff\xfe token'\n")
    write(repo, "good.py", "token\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path=tmp_path)
    assert proc.returncode == 0
    assert parse(proc) == [m("r", "good.py", 1, 1, 1, 6, "token")]


def test_encoding_option(tmp_path):
    repo = tmp_path / "repo"
    # 'caf\xe9' is latin-1 for "café"; invalid as utf-8
    write(repo, "a.py", b"s = 'caf\xe9'\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "café"}]
    proc = run(repo, rules, extra_args=("--encoding", "latin-1"), tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", 1, 6, 1, 10, "café")]

    proc2 = run(repo, rules, tmp_path=tmp_path)
    assert proc2.returncode == 0
    assert parse(proc2) == []


def test_match_output_is_valid_json_with_special_chars(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", 'x = "a\\"b"\n')
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": '"a\\"b"'}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 1, 5, 1, 11, '"a\\"b"')]


def test_file_without_trailing_newline(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "a = 1\nlast_token")
    proc = run(repo, [{"id": "r", "kind": "regex", "pattern": "last_\\w+$"}], tmp_path=tmp_path)
    assert parse(proc) == [m("r", "a.py", 2, 1, 2, 11, "last_token")]


def test_root_dir_with_trailing_slash(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "sub/a.py", "tok\n")
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps([{"id": "r", "kind": "exact", "pattern": "tok"}]))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(repo) + "/", "--rules", str(rules_file)],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 0
    assert parse(proc) == [m("r", "sub/a.py", 1, 1, 1, 4, "tok")]


def test_relative_root_dir(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "tok\n")
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps([{"id": "r", "kind": "exact", "pattern": "tok"}]))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "repo", "--rules", "rules.json"],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 0
    assert parse(proc) == [m("r", "a.py", 1, 1, 1, 4, "tok")]
