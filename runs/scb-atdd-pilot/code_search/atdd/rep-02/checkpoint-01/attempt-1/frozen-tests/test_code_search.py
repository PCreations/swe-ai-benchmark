import json

from conftest import parse_jsonl

EXAMPLE_SOURCE = '''print("hello world")
print("plaintext")
print("plaintext:")
print("""
hello
hello world
""")
'''

EXAMPLE_RULES = [
    {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
    {"id": "regex_rule", "kind": "regex", "pattern": "^hello.*$", "regex_flags": ["i", "m"]},
]


def m(rule_id, file, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": "python",
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


def ok(proc):
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


def test_spec_example(runner):
    proc = runner.search({"A.py": EXAMPLE_SOURCE}, EXAMPLE_RULES)
    assert ok(proc) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_output_objects_have_exactly_the_specified_keys(runner):
    proc = runner.search({"A.py": EXAMPLE_SOURCE}, EXAMPLE_RULES)
    for obj in ok(proc):
        assert set(obj) == {"rule_id", "file", "language", "start", "end", "match"}
        assert set(obj["start"]) == {"line", "col"}
        assert set(obj["end"]) == {"line", "col"}


def test_each_line_is_standalone_json(runner):
    proc = runner.search({"A.py": EXAMPLE_SOURCE}, EXAMPLE_RULES)
    assert proc.returncode == 0
    lines = proc.stdout.split("\n")
    assert lines[-1] == ""
    for line in lines[:-1]:
        assert isinstance(json.loads(line), dict)


def test_zero_matches_exit_zero_and_empty_output(runner):
    proc = runner.search({"A.py": "x = 1\n"}, [{"id": "r", "kind": "exact", "pattern": "nothing_here"}])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""


def test_empty_directory(runner):
    proc = runner.search({}, [{"id": "r", "kind": "exact", "pattern": "x"}])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""


def test_non_python_files_are_ignored(runner):
    files = {
        "a.py": "TOKEN\n",
        "b.txt": "TOKEN\n",
        "c.pyc": "TOKEN\n",
        "d.pyi": "TOKEN\n",
        "e.py.bak": "TOKEN\n",
        "README.md": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [m("t", "a.py", 1, 1, 1, 6, "TOKEN")]


def test_nested_paths_relative_posix_and_sorted_by_file(runner):
    files = {
        "z.py": "TOKEN\n",
        "pkg/sub/mod.py": "TOKEN\n",
        "pkg/a.py": "TOKEN\n",
        "a.py": "TOKEN\n",
        "B.py": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    got = ok(proc)
    assert [o["file"] for o in got] == sorted(["z.py", "pkg/sub/mod.py", "pkg/a.py", "a.py", "B.py"])
    for o in got:
        assert o["start"] == {"line": 1, "col": 1}
        assert o["end"] == {"line": 1, "col": 6}


def test_ordering_by_line_then_col_then_rule_id(runner):
    src = "foo bar foo\nbar foo\n"
    rules = [
        {"id": "z_rule", "kind": "exact", "pattern": "foo"},
        {"id": "a_rule", "kind": "regex", "pattern": "fo+"},
        {"id": "bar", "kind": "exact", "pattern": "bar"},
    ]
    proc = runner.search({"x.py": src}, rules)
    assert ok(proc) == [
        m("a_rule", "x.py", 1, 1, 1, 4, "foo"),
        m("z_rule", "x.py", 1, 1, 1, 4, "foo"),
        m("bar", "x.py", 1, 5, 1, 8, "bar"),
        m("a_rule", "x.py", 1, 9, 1, 12, "foo"),
        m("z_rule", "x.py", 1, 9, 1, 12, "foo"),
        m("bar", "x.py", 2, 1, 2, 4, "bar"),
        m("a_rule", "x.py", 2, 5, 2, 8, "foo"),
        m("z_rule", "x.py", 2, 5, 2, 8, "foo"),
    ]


def test_exact_match_multiple_occurrences_on_same_line(runner):
    proc = runner.search({"x.py": "a = b + b  # b\n"}, [{"id": "b", "kind": "exact", "pattern": "b"}])
    assert ok(proc) == [
        m("b", "x.py", 1, 5, 1, 6, "b"),
        m("b", "x.py", 1, 9, 1, 10, "b"),
        m("b", "x.py", 1, 14, 1, 15, "b"),
    ]


def test_exact_is_literal_not_regex(runner):
    src = "x = a.b\ny = aXb\nz = [a.*]\n"
    rules = [
        {"id": "dot", "kind": "exact", "pattern": "a.b"},
        {"id": "star", "kind": "exact", "pattern": "a.*"},
    ]
    proc = runner.search({"x.py": src}, rules)
    assert ok(proc) == [
        m("dot", "x.py", 1, 5, 1, 8, "a.b"),
        m("star", "x.py", 3, 6, 3, 9, "a.*"),
    ]


def test_exact_is_case_sensitive(runner):
    proc = runner.search({"x.py": "Foo\nfoo\nFOO\n"}, [{"id": "f", "kind": "exact", "pattern": "foo"}])
    assert ok(proc) == [m("f", "x.py", 2, 1, 2, 4, "foo")]


def test_matches_in_comments_and_strings_are_reported(runner):
    src = '# TODO fix\ns = "TODO later"\n"""\nTODO\n"""\n'
    proc = runner.search({"x.py": src}, [{"id": "todo", "kind": "exact", "pattern": "TODO"}])
    assert ok(proc) == [
        m("todo", "x.py", 1, 3, 1, 7, "TODO"),
        m("todo", "x.py", 2, 6, 2, 10, "TODO"),
        m("todo", "x.py", 4, 1, 4, 5, "TODO"),
    ]


def test_exact_multiline_pattern_end_position(runner):
    src = "a = 1\nb = 2\n"
    proc = runner.search({"x.py": src}, [{"id": "ml", "kind": "exact", "pattern": "1\nb"}])
    assert ok(proc) == [m("ml", "x.py", 1, 5, 2, 2, "1\nb")]


def test_regex_without_flags_is_case_sensitive(runner):
    proc = runner.search({"x.py": "Hello\nhello\n"}, [{"id": "r", "kind": "regex", "pattern": "hello"}])
    assert ok(proc) == [m("r", "x.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(runner):
    proc = runner.search(
        {"x.py": "Hello\nhello\n"},
        [{"id": "r", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}],
    )
    assert ok(proc) == [
        m("r", "x.py", 1, 1, 1, 6, "Hello"),
        m("r", "x.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_caret_without_m_only_matches_file_start(runner):
    src = "def a():\n    pass\ndef b():\n    pass\n"
    proc = runner.search({"x.py": src}, [{"id": "d", "kind": "regex", "pattern": "^def \\w+"}])
    assert ok(proc) == [m("d", "x.py", 1, 1, 1, 6, "def a")]


def test_regex_flag_m(runner):
    src = "def a():\n    pass\ndef b():\n    pass\n"
    proc = runner.search(
        {"x.py": src}, [{"id": "d", "kind": "regex", "pattern": "^def \\w+", "regex_flags": ["m"]}]
    )
    assert ok(proc) == [
        m("d", "x.py", 1, 1, 1, 6, "def a"),
        m("d", "x.py", 3, 1, 3, 6, "def b"),
    ]


def test_regex_dot_does_not_cross_newline_without_s(runner):
    src = "start\nend\n"
    proc = runner.search({"x.py": src}, [{"id": "r", "kind": "regex", "pattern": "start.end"}])
    assert ok(proc) == []


def test_regex_flag_s_multiline_match(runner):
    src = "x = 1\nstart\nmiddle\nend here\n"
    proc = runner.search(
        {"x.py": src}, [{"id": "r", "kind": "regex", "pattern": "start.*end", "regex_flags": ["s"]}]
    )
    assert ok(proc) == [m("r", "x.py", 2, 1, 4, 4, "start\nmiddle\nend")]


def test_regex_all_flags_combined(runner):
    src = "BEGIN\nx\nend\nbegin y END\n"
    proc = runner.search(
        {"x.py": src},
        [{"id": "r", "kind": "regex", "pattern": "^begin.*?end$", "regex_flags": ["i", "m", "s"]}],
    )
    assert ok(proc) == [
        m("r", "x.py", 1, 1, 3, 4, "BEGIN\nx\nend"),
        m("r", "x.py", 4, 1, 4, 12, "begin y END"),
    ]


def test_regex_match_text_is_whole_match_even_with_groups(runner):
    src = "import os\nimport sys\n"
    proc = runner.search({"x.py": src}, [{"id": "imp", "kind": "regex", "pattern": "import (\\w+)"}])
    assert ok(proc) == [
        m("imp", "x.py", 1, 1, 1, 10, "import os"),
        m("imp", "x.py", 2, 1, 2, 11, "import sys"),
    ]


def test_regex_match_at_end_of_line_col(runner):
    src = "value = 42\n"
    proc = runner.search({"x.py": src}, [{"id": "n", "kind": "regex", "pattern": "\\d+"}])
    assert ok(proc) == [m("n", "x.py", 1, 9, 1, 11, "42")]


def test_explicit_languages_python(runner):
    proc = runner.search(
        {"x.py": "foo\n"},
        [{"id": "f", "kind": "exact", "pattern": "foo", "languages": ["python"]}],
    )
    assert ok(proc) == [m("f", "x.py", 1, 1, 1, 4, "foo")]


def test_columns_count_characters_not_bytes(runner):
    src = 's = "éé" + TARGET\n'
    proc = runner.search({"x.py": src}, [{"id": "t", "kind": "exact", "pattern": "TARGET"}])
    assert ok(proc) == [m("t", "x.py", 1, 12, 1, 18, "TARGET")]


def test_unicode_pattern_and_match(runner):
    src = '# café au lait\n'
    proc = runner.search({"x.py": src}, [{"id": "c", "kind": "exact", "pattern": "café"}])
    got = ok(proc)
    assert got == [m("c", "x.py", 1, 3, 1, 7, "café")]


def test_file_without_trailing_newline(runner):
    proc = runner.search({"x.py": "a = 1\nlast"}, [{"id": "l", "kind": "regex", "pattern": "last$"}])
    assert ok(proc) == [m("l", "x.py", 2, 1, 2, 5, "last")]


def test_undecodable_file_is_skipped_with_default_utf8(runner):
    files = {
        "bad.py": "x = 'caf\xe9' # TOKEN\n".encode("latin-1"),
        "good.py": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [m("t", "good.py", 1, 1, 1, 6, "TOKEN")]


def test_encoding_option_allows_decoding(runner):
    files = {"latin.py": "s = '\xe9t\xe9' # TOKEN\n".encode("latin-1")}
    proc = runner.search(
        files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], extra=["--encoding", "latin-1"]
    )
    assert ok(proc) == [m("t", "latin.py", 1, 13, 1, 18, "TOKEN")]


def test_encoding_option_skips_files_failing_that_encoding(runner):
    files = {
        "ascii_ok.py": "TOKEN\n",
        "utf8.py": "s = 'é' # TOKEN\n",
    }
    proc = runner.search(
        files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], extra=["--encoding", "ascii"]
    )
    assert ok(proc) == [m("t", "ascii_ok.py", 1, 1, 1, 6, "TOKEN")]


def test_rules_from_example_files_on_disk(runner, tmp_path):
    from pathlib import Path

    data = Path(__file__).parent / "data"
    root = data / "example_repo"
    proc = runner.run(root, data / "example_rules.json")
    assert ok(proc) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]
