import json

EXAMPLE_SRC = (
    'print("hello world")\n'
    'print("plaintext")\n'
    'print("plaintext:")\n'
    'print("""\n'
    'hello\n'
    'hello world\n'
    '""")\n'
)

EXAMPLE_RULES = [
    {"id": "plaintext", "kind": "exact", "pattern": "plaintext:"},
    {"id": "regex_rule", "kind": "regex", "pattern": "^hello.*$",
     "regex_flags": ["i", "m"]},
]


def m(rule_id, file, sl, sc, el, ec, text):
    return {"rule_id": rule_id, "file": file, "language": "python",
            "start": {"line": sl, "col": sc}, "end": {"line": el, "col": ec},
            "match": text}


def test_spec_example(runner):
    runner.write("A.py", EXAMPLE_SRC)
    assert runner.matches(EXAMPLE_RULES) == [
        m("plaintext", "A.py", 3, 8, 3, 18, "plaintext:"),
        m("regex_rule", "A.py", 5, 1, 5, 6, "hello"),
        m("regex_rule", "A.py", 6, 1, 6, 12, "hello world"),
    ]


def test_output_objects_have_exactly_required_keys(runner):
    runner.write("A.py", EXAMPLE_SRC)
    proc = runner.run(EXAMPLE_RULES)
    assert proc.returncode == 0
    lines = proc.stdout.split("\n")
    assert lines[-1] == ""
    for line in lines[:-1]:
        obj = json.loads(line)
        assert set(obj) == {"rule_id", "file", "language", "start", "end", "match"}
        assert set(obj["start"]) == {"line", "col"}
        assert set(obj["end"]) == {"line", "col"}


def test_zero_matches_exit_zero_and_empty_stdout(runner):
    runner.write("a.py", "x = 1\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "nothere"}])
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_empty_root_dir(runner):
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "x"}])
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_only_py_files_scanned(runner):
    runner.write("a.py", "TOKEN\n")
    runner.write("b.txt", "TOKEN\n")
    runner.write("c.pyc", "TOKEN\n")
    runner.write("d.pyi", "TOKEN\n")
    runner.write("e.py.bak", "TOKEN\n")
    runner.write("noext", "TOKEN\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "TOKEN"}])
    assert res == [m("r", "a.py", 1, 1, 1, 6, "TOKEN")]


def test_nested_paths_are_relative_posix(runner):
    runner.write("pkg/sub/mod.py", "foo = 1\n")
    runner.write("pkg/init.py", "foo\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "foo"}])
    assert res == [
        m("r", "pkg/init.py", 1, 1, 1, 4, "foo"),
        m("r", "pkg/sub/mod.py", 1, 1, 1, 4, "foo"),
    ]


def test_files_sorted_lexicographically(runner):
    for name in ["b.py", "a/z.py", "C.py", "a.py", "ab.py", "a_b.py"]:
        runner.write(name, "X\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "X"}])
    files = [r["file"] for r in res]
    assert files == sorted(["b.py", "a/z.py", "C.py", "a.py", "ab.py", "a_b.py"])


def test_ordering_by_line_col_then_rule_id(runner):
    runner.write("a.py", "abc abc\nabc\n")
    rules = [
        {"id": "zeta", "kind": "exact", "pattern": "abc"},
        {"id": "alpha", "kind": "regex", "pattern": "a[b]c"},
        {"id": "mid", "kind": "exact", "pattern": "bc"},
    ]
    res = runner.matches(rules)
    assert res == [
        m("alpha", "a.py", 1, 1, 1, 4, "abc"),
        m("zeta", "a.py", 1, 1, 1, 4, "abc"),
        m("mid", "a.py", 1, 2, 1, 4, "bc"),
        m("alpha", "a.py", 1, 5, 1, 8, "abc"),
        m("zeta", "a.py", 1, 5, 1, 8, "abc"),
        m("mid", "a.py", 1, 6, 1, 8, "bc"),
        m("alpha", "a.py", 2, 1, 2, 4, "abc"),
        m("zeta", "a.py", 2, 1, 2, 4, "abc"),
        m("mid", "a.py", 2, 2, 2, 4, "bc"),
    ]


def test_exact_is_literal_not_regex(runner):
    runner.write("a.py", "x = a.b\ny = axb\nz = (1+2)*\n")
    res = runner.matches([
        {"id": "dot", "kind": "exact", "pattern": "a.b"},
        {"id": "meta", "kind": "exact", "pattern": "(1+2)*"},
    ])
    assert res == [
        m("dot", "a.py", 1, 5, 1, 8, "a.b"),
        m("meta", "a.py", 3, 5, 3, 11, "(1+2)*"),
    ]


def test_exact_is_case_sensitive(runner):
    runner.write("a.py", "Foo foo FOO\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "foo"}])
    assert res == [m("r", "a.py", 1, 5, 1, 8, "foo")]


def test_matches_in_comments_and_strings(runner):
    runner.write("a.py", "# secret here\ns = 'secret'\nsecret = 1\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "secret"}])
    assert res == [
        m("r", "a.py", 1, 3, 1, 9, "secret"),
        m("r", "a.py", 2, 6, 2, 12, "secret"),
        m("r", "a.py", 3, 1, 3, 7, "secret"),
    ]


def test_exact_multiline_pattern(runner):
    runner.write("a.py", "a = 1\nb = 2\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "1\nb"}])
    assert res == [m("r", "a.py", 1, 5, 2, 2, "1\nb")]


def test_regex_without_flags_is_case_sensitive(runner):
    runner.write("a.py", "Hello\nhello\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "hello"}])
    assert res == [m("r", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_flag_i(runner):
    runner.write("a.py", "Hello\nhello\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "hello",
                           "regex_flags": ["i"]}])
    assert res == [
        m("r", "a.py", 1, 1, 1, 6, "Hello"),
        m("r", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_without_m_anchors_whole_file(runner):
    runner.write("a.py", "foo = 1\nfoo = 2\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "^foo"}])
    assert res == [m("r", "a.py", 1, 1, 1, 4, "foo")]


def test_regex_flag_m(runner):
    runner.write("a.py", "foo = 1\nfoo = 2\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "^foo",
                           "regex_flags": ["m"]}])
    assert res == [
        m("r", "a.py", 1, 1, 1, 4, "foo"),
        m("r", "a.py", 2, 1, 2, 4, "foo"),
    ]


def test_regex_dot_does_not_cross_newline_without_s(runner):
    runner.write("a.py", "start\nend\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "start.end"}])
    assert res == []


def test_regex_flag_s_multiline_match(runner):
    runner.write("a.py", "x = start\nend = 1\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "start.end",
                           "regex_flags": ["s"]}])
    assert res == [m("r", "a.py", 1, 5, 2, 4, "start\nend")]


def test_regex_multiple_matches_per_line(runner):
    runner.write("a.py", "x1 = y22 + z333\n")
    res = runner.matches([{"id": "num", "kind": "regex", "pattern": r"\d+"}])
    assert res == [
        m("num", "a.py", 1, 2, 1, 3, "1"),
        m("num", "a.py", 1, 7, 1, 9, "22"),
        m("num", "a.py", 1, 13, 1, 16, "333"),
    ]


def test_languages_field_explicit_python(runner):
    runner.write("a.py", "import os\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "os",
                           "languages": ["python"]}])
    assert res == [m("r", "a.py", 1, 8, 1, 10, "os")]


def test_columns_count_characters_not_bytes(runner):
    runner.write("a.py", "s = 'héllo wörld'\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "wörld"}])
    assert res == [m("r", "a.py", 1, 12, 1, 17, "wörld")]


def test_undecodable_file_skipped(runner):
    runner.write("bad.py", b"x = '\xff\xfe TOKEN'\n")
    runner.write("good.py", "TOKEN\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "TOKEN"}])
    assert res == [m("r", "good.py", 1, 1, 1, 6, "TOKEN")]


def test_encoding_option(runner):
    runner.write("a.py", "s = 'café'\n", encoding="latin-1")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "café"}],
                         extra_args=["--encoding", "latin-1"])
    assert res == [m("r", "a.py", 1, 6, 1, 10, "café")]


def test_default_encoding_is_utf8_skips_latin1(runner):
    runner.write("a.py", "s = 'café'\n", encoding="latin-1")
    runner.write("b.py", "s = 'café'\n", encoding="utf-8")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "caf"}])
    assert res == [m("r", "b.py", 1, 6, 1, 9, "caf")]


def test_match_on_last_line_without_trailing_newline(runner):
    runner.write("a.py", "a = 1\nb = TOKEN")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "TOKEN"}])
    assert res == [m("r", "a.py", 2, 5, 2, 10, "TOKEN")]


def test_root_dir_given_with_trailing_slash(runner):
    runner.write("sub/a.py", "TOKEN\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "TOKEN"}],
                         root=str(runner.repo) + "/")
    assert res == [m("r", "sub/a.py", 1, 1, 1, 6, "TOKEN")]


def test_deterministic_output(runner):
    for i in range(10):
        runner.write(f"d{i % 3}/f{i}.py", "alpha beta\nbeta alpha\n")
    rules = [
        {"id": "b", "kind": "exact", "pattern": "beta"},
        {"id": "a", "kind": "regex", "pattern": r"\w+"},
    ]
    first = runner.run(rules)
    second = runner.run(rules)
    assert first.returncode == 0
    assert first.stdout == second.stdout
    res = [json.loads(l) for l in first.stdout.splitlines()]
    keys = [(r["file"], r["start"]["line"], r["start"]["col"], r["rule_id"])
            for r in res]
    assert keys == sorted(keys)
    assert len(res) == 10 * (2 + 4)
