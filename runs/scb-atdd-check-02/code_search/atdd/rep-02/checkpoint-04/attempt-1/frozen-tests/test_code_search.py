import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"


def write_tree(base: Path, files: dict) -> Path:
    repo = base / "repo"
    repo.mkdir()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_bytes(content.encode("utf-8"))
    return repo


def run(tmp_path, files, rules, extra_args=()):
    repo = write_tree(tmp_path, files)
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        cwd=str(tmp_path),
        timeout=60,
    )
    return proc


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


SPEC_FILE = (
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
    got = parse(run(tmp_path, {"A.py": SPEC_FILE}, SPEC_RULES))
    assert got == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_spec_example_output_lines_exact_keys(tmp_path):
    proc = run(tmp_path, {"A.py": SPEC_FILE}, SPEC_RULES)
    assert proc.returncode == 0
    lines = proc.stdout.decode("utf-8").split("\n")
    assert lines[-1] == ""
    for line in lines[:-1]:
        obj = json.loads(line)
        assert set(obj) == {"rule_id", "file", "language", "start", "end", "match"}
        assert set(obj["start"]) == {"line", "col"}
        assert set(obj["end"]) == {"line", "col"}


def test_zero_matches_exit_zero_empty_output(tmp_path):
    proc = run(tmp_path, {"a.py": "x = 1\n"}, [{"id": "r", "kind": "exact", "pattern": "nothing_here"}])
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_empty_rules_array(tmp_path):
    proc = run(tmp_path, {"a.py": "x = 1\n"}, [])
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_only_py_files_scanned(tmp_path):
    files = {
        "a.py": "TOKEN\n",
        "b.txt": "TOKEN\n",
        "c.pyc": "TOKEN\n",
        "d.pyi": "TOKEN\n",
        "e.py.bak": "TOKEN\n",
        "noext": "TOKEN\n",
    }
    got = parse(run(tmp_path, files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]))
    assert got == [m("t", "a.py", 1, 1, 1, 6, "TOKEN")]


def test_nested_dirs_posix_paths_and_file_ordering(tmp_path):
    files = {
        "z.py": "foo\n",
        "pkg/sub/mod.py": "  foo\n",
        "b.py": "foo\n",
        "pkg/a.py": "foo\n",
    }
    got = parse(run(tmp_path, files, [{"id": "f", "kind": "exact", "pattern": "foo"}]))
    assert got == [
        m("f", "b.py", 1, 1, 1, 4, "foo"),
        m("f", "pkg/a.py", 1, 1, 1, 4, "foo"),
        m("f", "pkg/sub/mod.py", 1, 3, 1, 6, "foo"),
        m("f", "z.py", 1, 1, 1, 4, "foo"),
    ]


def test_exact_multiple_occurrences_same_line_and_lines(tmp_path):
    src = "x = foo + foo\n# foo in comment\ns = 'foo'\n"
    got = parse(run(tmp_path, {"a.py": src}, [{"id": "f", "kind": "exact", "pattern": "foo"}]))
    assert got == [
        m("f", "a.py", 1, 5, 1, 8, "foo"),
        m("f", "a.py", 1, 11, 1, 14, "foo"),
        m("f", "a.py", 2, 3, 2, 6, "foo"),
        m("f", "a.py", 3, 6, 3, 9, "foo"),
    ]


def test_exact_is_literal_not_regex(tmp_path):
    src = "a = b.c\nabc = 1\nx = (1+2)*3\n"
    rules = [
        {"id": "dot", "kind": "exact", "pattern": "b.c"},
        {"id": "paren", "kind": "exact", "pattern": "(1+2)*"},
    ]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [
        m("dot", "a.py", 1, 5, 1, 8, "b.c"),
        m("paren", "a.py", 3, 5, 3, 11, "(1+2)*"),
    ]


def test_exact_is_case_sensitive(tmp_path):
    src = "Foo\nfoo\nFOO\n"
    got = parse(run(tmp_path, {"a.py": src}, [{"id": "f", "kind": "exact", "pattern": "foo"}]))
    assert got == [m("f", "a.py", 2, 1, 2, 4, "foo")]


def test_exact_multiline_pattern(tmp_path):
    src = "def f():\n    return 1\n"
    got = parse(run(tmp_path, {"a.py": src}, [{"id": "ml", "kind": "exact", "pattern": "f():\n    ret"}]))
    assert got == [m("ml", "a.py", 1, 5, 2, 8, "f():\n    ret")]


def test_regex_case_sensitive_by_default(tmp_path):
    src = "Hello\nhello\n"
    got = parse(run(tmp_path, {"a.py": src}, [{"id": "r", "kind": "regex", "pattern": "hello"}]))
    assert got == [m("r", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(tmp_path):
    src = "Hello\nhello\n"
    rules = [{"id": "r", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [
        m("r", "a.py", 1, 1, 1, 6, "Hello"),
        m("r", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_without_m_anchors_whole_text(tmp_path):
    src = "abc\nabd\n"
    rules = [{"id": "r", "kind": "regex", "pattern": "^ab."}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [m("r", "a.py", 1, 1, 1, 4, "abc")]


def test_regex_flag_m(tmp_path):
    src = "abc\nabd\n"
    rules = [{"id": "r", "kind": "regex", "pattern": "^ab.", "regex_flags": ["m"]}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [
        m("r", "a.py", 1, 1, 1, 4, "abc"),
        m("r", "a.py", 2, 1, 2, 4, "abd"),
    ]


def test_regex_without_s_dot_does_not_cross_newline(tmp_path):
    src = "start\nmiddle end\n"
    rules = [{"id": "r", "kind": "regex", "pattern": "start.*end"}]
    assert parse(run(tmp_path, {"a.py": src}, rules)) == []


def test_regex_flag_s_multiline_match(tmp_path):
    src = "x = 0\nstart\nmiddle end\n"
    rules = [{"id": "r", "kind": "regex", "pattern": "start.*end", "regex_flags": ["s"]}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [m("r", "a.py", 2, 1, 3, 11, "start\nmiddle end")]


def test_regex_all_flags_combined(tmp_path):
    src = "# BEGIN\nbody\n# end\n"
    rules = [{"id": "r", "kind": "regex", "pattern": "^# begin.*?^# END$", "regex_flags": ["i", "m", "s"]}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [m("r", "a.py", 1, 1, 3, 6, "# BEGIN\nbody\n# end")]


def test_regex_multiple_matches_on_line(tmp_path):
    src = "a1 = b22 + c333\n"
    rules = [{"id": "num", "kind": "regex", "pattern": r"\d+"}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [
        m("num", "a.py", 1, 2, 1, 3, "1"),
        m("num", "a.py", 1, 7, 1, 9, "22"),
        m("num", "a.py", 1, 13, 1, 16, "333"),
    ]


def test_regex_with_groups_reports_whole_match(tmp_path):
    src = "import os\nimport sys\n"
    rules = [{"id": "imp", "kind": "regex", "pattern": r"import (\w+)"}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [
        m("imp", "a.py", 1, 1, 1, 10, "import os"),
        m("imp", "a.py", 2, 1, 2, 11, "import sys"),
    ]


def test_ordering_by_line_col_then_rule_id(tmp_path):
    src = "foo bar\nbar foo\n"
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "foo"},
        {"id": "alpha", "kind": "regex", "pattern": "fo+"},
        {"id": "mid", "kind": "exact", "pattern": "bar"},
    ]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert got == [
        m("alpha", "a.py", 1, 1, 1, 4, "foo"),
        m("zeta", "a.py", 1, 1, 1, 4, "foo"),
        m("mid", "a.py", 1, 5, 1, 8, "bar"),
        m("mid", "a.py", 2, 1, 2, 4, "bar"),
        m("alpha", "a.py", 2, 5, 2, 8, "foo"),
        m("zeta", "a.py", 2, 5, 2, 8, "foo"),
    ]


def test_ordering_across_files_and_rules(tmp_path):
    files = {"b.py": "XX\n", "a.py": "\n\nXX\n"}
    rules = [
        {"id": "r2", "kind": "exact", "pattern": "XX"},
        {"id": "r1", "kind": "regex", "pattern": "X+"},
    ]
    got = parse(run(tmp_path, files, rules))
    assert got == [
        m("r1", "a.py", 3, 1, 3, 3, "XX"),
        m("r2", "a.py", 3, 1, 3, 3, "XX"),
        m("r1", "b.py", 1, 1, 1, 3, "XX"),
        m("r2", "b.py", 1, 1, 1, 3, "XX"),
    ]


def test_explicit_languages_python(tmp_path):
    rules = [{"id": "r", "kind": "exact", "pattern": "pass", "languages": ["python"]}]
    got = parse(run(tmp_path, {"a.py": "def f():\n    pass\n"}, rules))
    assert got == [m("r", "a.py", 2, 5, 2, 9, "pass")]


def test_regex_empty_flags_list(tmp_path):
    rules = [{"id": "r", "kind": "regex", "pattern": "pass", "regex_flags": []}]
    got = parse(run(tmp_path, {"a.py": "PASS\npass\n"}, rules))
    assert got == [m("r", "a.py", 2, 1, 2, 5, "pass")]


def test_undecodable_file_skipped_with_default_encoding(tmp_path):
    files = {
        "bad.py": b"x = '\xff\xfe caf\xe9'\nTOKEN\n",
        "good.py": "TOKEN\n",
    }
    got = parse(run(tmp_path, files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]))
    assert got == [m("t", "good.py", 1, 1, 1, 6, "TOKEN")]


def test_encoding_option_latin1(tmp_path):
    files = {"latin.py": b"# caf\xe9\nTOKEN = 1\n"}
    rules = [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]
    got = parse(run(tmp_path, files, rules, extra_args=("--encoding", "latin-1")))
    assert got == [m("t", "latin.py", 2, 1, 2, 6, "TOKEN")]


def test_encoding_option_match_text_decoded(tmp_path):
    files = {"latin.py": b"name = 'caf\xe9'\n"}
    rules = [{"id": "t", "kind": "regex", "pattern": "caf."}]
    got = parse(run(tmp_path, files, rules, extra_args=("--encoding", "latin-1")))
    assert got == [m("t", "latin.py", 1, 9, 1, 13, "café")]


def test_utf8_non_ascii_match_text(tmp_path):
    src = "s = 'naïve'\n"
    rules = [{"id": "t", "kind": "regex", "pattern": "na.ve"}]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert len(got) == 1
    assert got[0]["match"] == "naïve"
    assert got[0]["start"] == {"line": 1, "col": 6}


def test_file_without_trailing_newline(tmp_path):
    got = parse(run(tmp_path, {"a.py": "x = 1\ny = END"}, [{"id": "e", "kind": "exact", "pattern": "END"}]))
    assert got == [m("e", "a.py", 2, 5, 2, 8, "END")]


def test_relative_root_dir(tmp_path):
    write_tree(tmp_path, {"sub/a.py": "foo\n"})
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps([{"id": "f", "kind": "exact", "pattern": "foo"}]), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "repo", "--rules", "rules.json"],
        capture_output=True,
        cwd=str(tmp_path),
        timeout=60,
    )
    assert parse(proc) == [m("f", "sub/a.py", 1, 1, 1, 4, "foo")]
