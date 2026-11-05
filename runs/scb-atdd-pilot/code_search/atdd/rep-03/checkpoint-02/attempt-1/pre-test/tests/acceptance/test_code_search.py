import json

from conftest import m

EXAMPLE_SOURCE = (
    'print("hello world")\n'
    'print("plaintext")\n'
    'print("plaintext:")\n'
    'print("""\n'
    "hello\n"
    "hello world\n"
    '""")\n'
)

EXAMPLE_RULES = [
    {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
    {
        "id": "regex_rule",
        "kind": "regex",
        "pattern": "^hello.*$",
        "regex_flags": ["i", "m"],
    },
]


def test_spec_example(runner):
    runner.write("A.py", EXAMPLE_SOURCE)
    assert runner.matches(EXAMPLE_RULES) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_spec_example_exact_output_format(runner):
    runner.write("A.py", EXAMPLE_SOURCE)
    proc = runner.run(EXAMPLE_RULES)
    assert proc.returncode == 0
    lines = proc.stdout.decode("utf-8").split("\n")
    assert lines[-1] == ""
    objs = [json.loads(line) for line in lines[:-1]]
    assert len(objs) == 3
    for obj in objs:
        assert set(obj.keys()) == {"rule_id", "file", "language", "start", "end", "match"}
        assert set(obj["start"].keys()) == {"line", "col"}
        assert set(obj["end"].keys()) == {"line", "col"}


def test_zero_matches_exit_zero_and_empty_stdout(runner):
    runner.write("a.py", "x = 1\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "nothere"}])
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_empty_repo_exit_zero(runner):
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "x"}])
    assert proc.returncode == 0
    assert proc.stdout == b""


def test_only_py_files_scanned(runner):
    runner.write("a.py", "needle\n")
    runner.write("b.txt", "needle\n")
    runner.write("c.pyc", "needle\n")
    runner.write("d.pyi", "needle\n")
    runner.write("e.PY.bak", "needle\n")
    runner.write("noext", "needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [m("r", "a.py", 1, 1, 1, 7, "needle")]


def test_nested_paths_relative_posix(runner):
    runner.write("pkg/sub/mod.py", "foo = 1\n")
    runner.write("pkg/init.py", "foo = 2\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "foo"}])
    assert res == [
        m("r", "pkg/init.py", 1, 1, 1, 4, "foo"),
        m("r", "pkg/sub/mod.py", 1, 1, 1, 4, "foo"),
    ]


def test_ordering_by_file_line_col_rule(runner):
    runner.write("b.py", "abc abc\nabc\n")
    runner.write("a.py", "  abc\n")
    rules = [
        {"id": "z_rule", "kind": "exact", "pattern": "abc"},
        {"id": "a_rule", "kind": "regex", "pattern": "abc"},
    ]
    res = runner.matches(rules)
    assert res == [
        m("a_rule", "a.py", 1, 3, 1, 6, "abc"),
        m("z_rule", "a.py", 1, 3, 1, 6, "abc"),
        m("a_rule", "b.py", 1, 1, 1, 4, "abc"),
        m("z_rule", "b.py", 1, 1, 1, 4, "abc"),
        m("a_rule", "b.py", 1, 5, 1, 8, "abc"),
        m("z_rule", "b.py", 1, 5, 1, 8, "abc"),
        m("a_rule", "b.py", 2, 1, 2, 4, "abc"),
        m("z_rule", "b.py", 2, 1, 2, 4, "abc"),
    ]


def test_file_ordering_lexicographic(runner):
    # "B.py" < "a.py" < "a/x.py"? Lexicographic on posix path strings.
    runner.write("a.py", "q\n")
    runner.write("B.py", "q\n")
    runner.write("a_b.py", "q\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "q"}])
    files = [r["file"] for r in res]
    assert files == sorted(files)
    assert files == ["B.py", "a.py", "a_b.py"]


def test_exact_is_literal_not_regex(runner):
    runner.write("a.py", "x = a.b(c)\ny = axb(c)\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "a.b(c)"}])
    assert res == [m("r", "a.py", 1, 5, 1, 11, "a.b(c)")]


def test_exact_is_case_sensitive(runner):
    runner.write("a.py", "Foo foo FOO\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "foo"}])
    assert res == [m("r", "a.py", 1, 5, 1, 8, "foo")]


def test_matches_in_comments_and_strings(runner):
    runner.write("a.py", "# TODO fix\ns = 'TODO later'\n")
    res = runner.matches([{"id": "todo", "kind": "exact", "pattern": "TODO"}])
    assert res == [
        m("todo", "a.py", 1, 3, 1, 7, "TODO"),
        m("todo", "a.py", 2, 6, 2, 10, "TODO"),
    ]


def test_regex_without_flags_is_case_sensitive(runner):
    runner.write("a.py", "Hello\nhello\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "hello"}])
    assert res == [m("r", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(runner):
    runner.write("a.py", "Hello\nhello\n")
    res = runner.matches(
        [{"id": "r", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}]
    )
    assert res == [
        m("r", "a.py", 1, 1, 1, 6, "Hello"),
        m("r", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_caret_without_m_only_matches_file_start(runner):
    runner.write("a.py", "abc\nabc\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "^abc"}])
    assert res == [m("r", "a.py", 1, 1, 1, 4, "abc")]


def test_regex_flag_m(runner):
    runner.write("a.py", "abc\nabc\n")
    res = runner.matches(
        [{"id": "r", "kind": "regex", "pattern": "^abc", "regex_flags": ["m"]}]
    )
    assert res == [
        m("r", "a.py", 1, 1, 1, 4, "abc"),
        m("r", "a.py", 2, 1, 2, 4, "abc"),
    ]


def test_regex_multiline_span_with_s_flag(runner):
    runner.write("a.py", "x = 1\nstart\nmid\nend here\n")
    rules = [{"id": "r", "kind": "regex", "pattern": "start.*end", "regex_flags": ["s"]}]
    res = runner.matches(rules)
    assert res == [m("r", "a.py", 2, 1, 4, 4, "start\nmid\nend")]


def test_regex_dot_without_s_does_not_cross_lines(runner):
    runner.write("a.py", "start\nend\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "start.*end"}])
    assert res == []


def test_exact_multiline_pattern(runner):
    runner.write("a.py", "def f():\n    return 1\n")
    res = runner.matches(
        [{"id": "r", "kind": "exact", "pattern": "f():\n    return"}]
    )
    assert res == [m("r", "a.py", 1, 5, 2, 11, "f():\n    return")]


def test_multiple_matches_same_line(runner):
    runner.write("a.py", "x = foo(foo, foo)\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": r"foo"}])
    assert res == [
        m("r", "a.py", 1, 5, 1, 8, "foo"),
        m("r", "a.py", 1, 9, 1, 12, "foo"),
        m("r", "a.py", 1, 14, 1, 17, "foo"),
    ]


def test_languages_field_explicit_python(runner):
    runner.write("a.py", "needle\n")
    rules = [{"id": "r", "kind": "exact", "pattern": "needle", "languages": ["python"]}]
    assert runner.matches(rules) == [m("r", "a.py", 1, 1, 1, 7, "needle")]


def test_columns_count_characters_not_bytes(runner):
    runner.write("a.py", "s = 'héllo wörld'\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "wörld"}])
    assert res == [m("r", "a.py", 1, 12, 1, 17, "wörld")]


def test_non_ascii_match_output_roundtrips(runner):
    runner.write("a.py", "# café\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "caf."}])
    assert res == [m("r", "a.py", 1, 3, 1, 7, "café")]


def test_undecodable_file_is_skipped(runner):
    runner.write("bad.py", b"needle = '\xff\xfe\xfa'\n")
    runner.write("good.py", "needle = 1\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [m("r", "good.py", 1, 1, 1, 7, "needle")]


def test_encoding_option_latin1(runner):
    runner.write("a.py", "s = 'café'\n", encoding="latin-1")
    res = runner.matches(
        [{"id": "r", "kind": "exact", "pattern": "café"}],
        extra_args=["--encoding", "latin-1"],
    )
    assert res == [m("r", "a.py", 1, 6, 1, 10, "café")]


def test_encoding_option_skips_files_failing_that_encoding(runner):
    # Valid UTF-8 multi-byte sequence but invalid ASCII -> skipped with ascii.
    runner.write("a.py", "needle = 'é'\n")
    runner.write("b.py", "needle = 'e'\n")
    res = runner.matches(
        [{"id": "r", "kind": "exact", "pattern": "needle"}],
        extra_args=["--encoding", "ascii"],
    )
    assert res == [m("r", "b.py", 1, 1, 1, 7, "needle")]


def test_match_at_end_of_file_without_trailing_newline(runner):
    runner.write("a.py", "x = 1\nlast_token")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "last_token"}])
    assert res == [m("r", "a.py", 2, 1, 2, 11, "last_token")]


def test_regex_with_groups_reports_whole_match(runner):
    runner.write("a.py", "import os\nimport sys\n")
    res = runner.matches(
        [{"id": "imp", "kind": "regex", "pattern": r"import (\w+)"}]
    )
    assert res == [
        m("imp", "a.py", 1, 1, 1, 10, "import os"),
        m("imp", "a.py", 2, 1, 2, 11, "import sys"),
    ]


def test_root_dir_with_trailing_slash(runner, tmp_path):
    import subprocess
    import sys

    from conftest import SCRIPT

    runner.write("x/a.py", "foo\n")
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps([{"id": "r", "kind": "exact", "pattern": "foo"}]))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(runner.repo) + "/", "--rules", str(rules_file)],
        capture_output=True,
        timeout=60,
    )
    assert proc.returncode == 0
    res = [json.loads(line) for line in proc.stdout.decode().splitlines()]
    assert res == [m("r", "x/a.py", 1, 1, 1, 4, "foo")]
