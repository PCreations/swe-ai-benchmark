"""Acceptance tests for code_search.py (checkpoint 1: exact + regex rules on Python files)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 30


def write(path: Path, content, *, binary=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        path.write_bytes(content)
    else:
        path.write_bytes(content.encode("utf-8"))


def run(root: Path, rules, tmp_path: Path, extra_args=()):
    rules_file = tmp_path / "rules_input.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(root), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
    )
    return proc


def parse(proc):
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n"), f"output must end with newline: {out!r}"
    return [json.loads(line) for line in out.split("\n")[:-1]]


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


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
    {
        "id": "regex_rule",
        "kind": "regex",
        "pattern": "^hello.*$",
        "regex_flags": ["i", "m"],
    },
]


def test_spec_example(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.py", SPEC_A_PY)
    proc = run(repo, SPEC_RULES, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_spec_example_with_relative_root_path(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.py", SPEC_A_PY)
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(SPEC_RULES), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "repo", "--rules", "rules.json"],
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 0, proc.stderr
    assert [r["file"] for r in parse(proc)] == ["A.py", "A.py", "A.py"]


def test_exact_json_line_format(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "x"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").split("\n")
    assert lines[-1] == ""
    assert len(lines) == 2
    obj = json.loads(lines[0])
    assert set(obj.keys()) == {"rule_id", "file", "language", "start", "end", "match"}
    assert set(obj["start"].keys()) == {"line", "col"}
    assert set(obj["end"].keys()) == {"line", "col"}
    assert obj == m("r", "a.py", 1, 1, 1, 2, "x")


def test_zero_matches_exit_zero_and_empty_stdout(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "print('nothing here')\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "zzz_absent"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_empty_directory_exit_zero(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "x"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_only_py_files_scanned(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "TOKEN\n")
    write(repo / "b.txt", "TOKEN\n")
    write(repo / "c.pyc", "TOKEN\n")
    write(repo / "d.pyi", "TOKEN\n")
    write(repo / "e.js", "TOKEN\n")
    write(repo / "py", "TOKEN\n")
    write(repo / "f.py.bak", "TOKEN\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "TOKEN"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", 1, 1, 1, 6, "TOKEN")]


def test_nested_paths_relative_posix(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "pkg" / "sub" / "mod.py", "foo = 1\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "foo"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "pkg/sub/mod.py", 1, 1, 1, 4, "foo")]


def test_ordering_by_file_line_col_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "b.py", "key = 1\nother key\n")
    write(repo / "a" / "z.py", "key\n")
    write(repo / "c.py", "  key\n")
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "key"},
        {"id": "alpha", "kind": "regex", "pattern": "k.y"},
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("alpha", "a/z.py", 1, 1, 1, 4, "key"),
        m("zeta", "a/z.py", 1, 1, 1, 4, "key"),
        m("alpha", "b.py", 1, 1, 1, 4, "key"),
        m("zeta", "b.py", 1, 1, 1, 4, "key"),
        m("alpha", "b.py", 2, 7, 2, 10, "key"),
        m("zeta", "b.py", 2, 7, 2, 10, "key"),
        m("alpha", "c.py", 1, 3, 1, 6, "key"),
        m("zeta", "c.py", 1, 3, 1, 6, "key"),
    ]


def test_ordering_by_col_before_rule_id(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "bar foo\n")
    rules = [
        {"id": "a_rule", "kind": "exact", "pattern": "foo"},
        {"id": "b_rule", "kind": "exact", "pattern": "bar"},
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("b_rule", "a.py", 1, 1, 1, 4, "bar"),
        m("a_rule", "a.py", 1, 5, 1, 8, "foo"),
    ]


def test_exact_multiple_occurrences_same_line(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = foo(foo, foo)\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "foo"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.py", 1, 5, 1, 8, "foo"),
        m("r", "a.py", 1, 9, 1, 12, "foo"),
        m("r", "a.py", 1, 14, 1, 17, "foo"),
    ]


def test_exact_is_case_sensitive_and_literal(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "Foo foo a.b axb a.*b\n")
    rules = [
        {"id": "lit", "kind": "exact", "pattern": "a.*b"},
        {"id": "case", "kind": "exact", "pattern": "foo"},
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("case", "a.py", 1, 5, 1, 8, "foo"),
        m("lit", "a.py", 1, 17, 1, 21, "a.*b"),
    ]


def test_matches_in_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# TODO fix\ns = 'TODO later'\n")
    proc = run(repo, [{"id": "todo", "kind": "exact", "pattern": "TODO"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("todo", "a.py", 1, 3, 1, 7, "TODO"),
        m("todo", "a.py", 2, 6, 2, 10, "TODO"),
    ]


def test_exact_multiline_pattern(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 1\nif x:\n    pass\n")
    rules = [{"id": "ml", "kind": "exact", "pattern": "if x:\n    pa"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("ml", "a.py", 2, 1, 3, 7, "if x:\n    pa")]


def test_regex_basic_with_groups_reports_whole_match(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "def foo(a):\n    return a\ndef bar_2():\n    pass\n")
    rules = [{"id": "defs", "kind": "regex", "pattern": r"def (\w+)\("}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("defs", "a.py", 1, 1, 1, 9, "def foo("),
        m("defs", "a.py", 3, 1, 3, 11, "def bar_2("),
    ]


def test_regex_case_sensitive_without_flag(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "Hello\nhello\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "hello"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "Hello\nhELLo\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.py", 1, 1, 1, 6, "Hello"),
        m("r", "a.py", 2, 1, 2, 6, "hELLo"),
    ]


def test_regex_without_m_flag_anchors_whole_file(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abc = 1\nabc = 2\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "^abc"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", 1, 1, 1, 4, "abc")]


def test_regex_with_m_flag_anchors_each_line(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "abc = 1\nabc = 2\n x abc\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "^abc", "regex_flags": ["m"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.py", 1, 1, 1, 4, "abc"),
        m("r", "a.py", 2, 1, 2, 4, "abc"),
    ]


def test_regex_dot_does_not_cross_newline_without_s(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "start\nend\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "start.end"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_regex_flag_s_spans_lines(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "x = 0\n  start\nmid\nend = 1\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "start.*?end", "regex_flags": ["s"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", 2, 3, 4, 4, "start\nmid\nend")]


def test_regex_all_flags_combined(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "pass\nBEGIN x\ny END\n")
    rules = [
        {
            "id": "r",
            "kind": "regex",
            "pattern": "^begin.*?end$",
            "regex_flags": ["i", "m", "s"],
        }
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "a.py", 2, 1, 3, 6, "BEGIN x\ny END")]


def test_explicit_languages_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "import os\n")
    rules = [
        {"id": "r", "kind": "exact", "pattern": "import", "languages": ["python"]},
        {
            "id": "q",
            "kind": "regex",
            "pattern": r"\bos\b",
            "languages": ["python"],
            "regex_flags": [],
        },
    ]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        m("r", "a.py", 1, 1, 1, 7, "import"),
        m("q", "a.py", 1, 8, 1, 10, "os"),
    ]


def test_undecodable_file_skipped_with_default_utf8(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "bad.py", b"TOKEN = '\xff\xfe\xe9'\n", binary=True)
    write(repo / "good.py", "TOKEN = 1\n")
    proc = run(repo, [{"id": "r", "kind": "exact", "pattern": "TOKEN"}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "good.py", 1, 1, 1, 6, "TOKEN")]


def test_encoding_option_latin1(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "lat.py", b"TOKEN = 'caf\xe9'\n", binary=True)
    rules = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]

    proc_default = run(repo, rules, tmp_path)
    assert proc_default.returncode == 0, proc_default.stderr
    assert proc_default.stdout == b""

    proc = run(repo, rules, tmp_path, ["--encoding", "latin-1"])
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "lat.py", 1, 1, 1, 6, "TOKEN")]


def test_encoding_option_match_text_decoded(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "lat.py", b"name = 'caf\xe9'\n", binary=True)
    rules = [{"id": "r", "kind": "regex", "pattern": "caf."}]
    proc = run(repo, rules, tmp_path, ["--encoding", "latin-1"])
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [m("r", "lat.py", 1, 9, 1, 13, "caf\u00e9")]


def test_unicode_content_utf8(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "u.py", "s = 'h\u00e9llo w\u00f6rld'\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "w.rld"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    results = parse(proc)
    assert len(results) == 1
    assert results[0]["match"] == "w\u00f6rld"
    assert results[0]["file"] == "u.py"
    assert results[0]["start"]["line"] == 1
    assert results[0]["end"]["line"] == 1


def test_stdout_contains_only_json_lines(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "a = 1\nb = 2\n")
    write(repo / "notes.md", "a = 1\n")
    rules = [{"id": "assign", "kind": "regex", "pattern": r"\w = \d"}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    text = proc.stdout.decode("utf-8")
    lines = text.split("\n")
    assert lines[-1] == ""
    for line in lines[:-1]:
        obj = json.loads(line)
        assert isinstance(obj, dict)
    assert parse(proc) == [
        m("assign", "a.py", 1, 1, 1, 6, "a = 1"),
        m("assign", "a.py", 2, 1, 2, 6, "b = 2"),
    ]


def test_deterministic_across_runs(tmp_path):
    repo = tmp_path / "repo"
    for name in ["m.py", "a.py", "z/q.py", "b/c/d.py", "k.py"]:
        write(repo / name, "alpha beta\nbeta alpha\n")
    rules = [
        {"id": "b", "kind": "exact", "pattern": "beta"},
        {"id": "a", "kind": "regex", "pattern": "alpha|beta"},
    ]
    first = run(repo, rules, tmp_path)
    second = run(repo, rules, tmp_path)
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
    files = [r["file"] for r in parse(first)]
    assert files == sorted(files)
    assert set(files) == {"m.py", "a.py", "z/q.py", "b/c/d.py", "k.py"}
