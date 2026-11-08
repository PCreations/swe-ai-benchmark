from conftest import parse_jsonl

EXAMPLE_A = '''print("hello world")
print("plaintext")
print("plaintext:")
print("""
hello
hello world
""")
'''

EXAMPLE_RULES = [
    {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
    {
        "id": "regex_rule",
        "kind": "regex",
        "pattern": "^hello.*$",
        "regex_flags": ["i", "m"],
    },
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


def test_spec_example(run_search):
    proc = run_search({"A.py": EXAMPLE_A}, EXAMPLE_RULES)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_output_objects_have_exact_keys(run_search):
    proc = run_search({"A.py": EXAMPLE_A}, EXAMPLE_RULES)
    assert proc.returncode == 0
    for obj in parse_jsonl(proc.stdout):
        assert set(obj) == {"rule_id", "file", "language", "start", "end", "match"}
        assert set(obj["start"]) == {"line", "col"}
        assert set(obj["end"]) == {"line", "col"}


def test_zero_matches_exit_zero_and_empty_output(run_search):
    proc = run_search(
        {"a.py": "x = 1\n"}, [{"id": "r", "kind": "exact", "pattern": "nothere"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_only_py_files_scanned(run_search):
    files = {
        "a.py": "TOKEN\n",
        "b.txt": "TOKEN\n",
        "c.pyc": "TOKEN\n",
        "d.pyi": "TOKEN\n",
        "e.py.bak": "TOKEN\n",
        "README.md": "TOKEN\n",
    }
    proc = run_search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("t", "a.py", 1, 1, 1, 6, "TOKEN")]


def test_nested_paths_posix_and_sorted_by_file(run_search):
    files = {
        "z.py": "foo\n",
        "pkg/sub/b.py": "foo\n",
        "pkg/a.py": "foo\n",
        "a.py": "foo\n",
        "pkg_x.py": "foo\n",
    }
    proc = run_search(files, [{"id": "f", "kind": "exact", "pattern": "foo"}])
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    paths = [o["file"] for o in out]
    assert paths == sorted(["z.py", "pkg/sub/b.py", "pkg/a.py", "a.py", "pkg_x.py"])
    assert all("\\" not in p for p in paths)


def test_ordering_line_col_then_rule_id(run_search):
    src = "abc abc\nabc\n"
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "abc"},
        {"id": "alpha", "kind": "regex", "pattern": "a"},
    ]
    proc = run_search({"x.py": src}, rules)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("alpha", "x.py", 1, 1, 1, 2, "a"),
        m("zeta", "x.py", 1, 1, 1, 4, "abc"),
        m("alpha", "x.py", 1, 5, 1, 6, "a"),
        m("zeta", "x.py", 1, 5, 1, 8, "abc"),
        m("alpha", "x.py", 2, 1, 2, 2, "a"),
        m("zeta", "x.py", 2, 1, 2, 4, "abc"),
    ]


def test_exact_match_is_literal_not_regex(run_search):
    src = "a.b\naxb\n(x)*\n"
    rules = [
        {"id": "dot", "kind": "exact", "pattern": "a.b"},
        {"id": "meta", "kind": "exact", "pattern": "(x)*"},
    ]
    proc = run_search({"x.py": src}, rules)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("dot", "x.py", 1, 1, 1, 4, "a.b"),
        m("meta", "x.py", 3, 1, 3, 5, "(x)*"),
    ]


def test_exact_is_case_sensitive(run_search):
    src = "Foo foo FOO\n"
    proc = run_search({"x.py": src}, [{"id": "r", "kind": "exact", "pattern": "foo"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 1, 5, 1, 8, "foo")]


def test_matches_in_comments_and_strings(run_search):
    src = "# secret here\nx = 'secret'\n"
    proc = run_search(
        {"x.py": src}, [{"id": "s", "kind": "exact", "pattern": "secret"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("s", "x.py", 1, 3, 1, 9, "secret"),
        m("s", "x.py", 2, 6, 2, 12, "secret"),
    ]


def test_regex_without_flags_is_case_sensitive(run_search):
    src = "Hello\nhello\n"
    proc = run_search(
        {"x.py": src}, [{"id": "r", "kind": "regex", "pattern": "hello"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(run_search):
    src = "Hello\nhello\n"
    proc = run_search(
        {"x.py": src},
        [{"id": "r", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}],
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("r", "x.py", 1, 1, 1, 6, "Hello"),
        m("r", "x.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_caret_without_m_only_matches_file_start(run_search):
    src = "foo\nfoo\n"
    proc = run_search({"x.py": src}, [{"id": "r", "kind": "regex", "pattern": "^foo"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 1, 1, 1, 4, "foo")]


def test_regex_multiline_match_end_position(run_search):
    src = "x = 1\nbegin\n  middle\nend here\n"
    proc = run_search(
        {"x.py": src},
        [{"id": "r", "kind": "regex", "pattern": "begin.*end", "regex_flags": ["s"]}],
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("r", "x.py", 2, 1, 4, 4, "begin\n  middle\nend")
    ]


def test_regex_without_s_dot_does_not_cross_newline(run_search):
    src = "begin\nend\n"
    proc = run_search(
        {"x.py": src}, [{"id": "r", "kind": "regex", "pattern": "begin.*end"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == b""


def test_exact_pattern_spanning_lines(run_search):
    src = "a = 1\nb = 2\n"
    proc = run_search(
        {"x.py": src}, [{"id": "r", "kind": "exact", "pattern": "1\nb"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 1, 5, 2, 2, "1\nb")]


def test_columns_count_characters_not_bytes(run_search):
    src = "s = 'éé' + target\n"
    proc = run_search(
        {"x.py": src}, [{"id": "r", "kind": "exact", "pattern": "target"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 1, 12, 1, 18, "target")]


def test_non_ascii_match_text_roundtrips(run_search):
    src = "name = 'café'\n"
    proc = run_search(
        {"x.py": src}, [{"id": "r", "kind": "exact", "pattern": "café"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 1, 9, 1, 13, "café")]


def test_languages_field_explicit_python(run_search):
    proc = run_search(
        {"x.py": "foo\n"},
        [{"id": "r", "kind": "exact", "pattern": "foo", "languages": ["python"]}],
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "x.py", 1, 1, 1, 4, "foo")]


def test_undecodable_file_skipped_default_utf8(run_search):
    files = {
        "bad.py": b"x = '\xff\xfe target'\n",
        "good.py": "target\n",
    }
    proc = run_search(files, [{"id": "r", "kind": "exact", "pattern": "target"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "good.py", 1, 1, 1, 7, "target")]


def test_encoding_option_latin1(run_search):
    files = {"l.py": "s = 'é' ; target\n".encode("latin-1")}
    proc = run_search(
        files,
        [{"id": "r", "kind": "exact", "pattern": "target"}],
        extra_args=["--encoding", "latin-1"],
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "l.py", 1, 11, 1, 17, "target")]


def test_encoding_option_skips_files_failing_that_encoding(run_search):
    files = {
        "ascii_ok.py": "target\n",
        "utf8_only.py": "s = 'é' target\n",
    }
    proc = run_search(
        files,
        [{"id": "r", "kind": "exact", "pattern": "target"}],
        extra_args=["--encoding", "ascii"],
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "ascii_ok.py", 1, 1, 1, 7, "target")]


def test_multiple_files_full_ordering(run_search):
    files = {
        "b.py": "x\ny x\n",
        "a.py": "  x\n",
    }
    rules = [
        {"id": "rx", "kind": "regex", "pattern": "x"},
        {"id": "ex", "kind": "exact", "pattern": "x"},
    ]
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("ex", "a.py", 1, 3, 1, 4, "x"),
        m("rx", "a.py", 1, 3, 1, 4, "x"),
        m("ex", "b.py", 1, 1, 1, 2, "x"),
        m("rx", "b.py", 1, 1, 1, 2, "x"),
        m("ex", "b.py", 2, 3, 2, 4, "x"),
        m("rx", "b.py", 2, 3, 2, 4, "x"),
    ]


def test_each_line_is_a_single_json_object(run_search):
    proc = run_search({"A.py": EXAMPLE_A}, EXAMPLE_RULES)
    assert proc.returncode == 0
    text = proc.stdout.decode("utf-8")
    lines = text.splitlines()
    assert len(lines) == 3
    assert text.endswith("\n")
