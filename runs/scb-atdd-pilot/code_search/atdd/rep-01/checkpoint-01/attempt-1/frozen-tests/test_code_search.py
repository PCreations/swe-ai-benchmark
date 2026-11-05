import json

from conftest import DATA_DIR, m, run_search

EXACT_KEYS = {"rule_id", "file", "language", "start", "end", "match"}


# ---------------------------------------------------------------- spec example

def test_spec_example_output_matches_exactly():
    ex = DATA_DIR / "example"
    res = run_search(ex / "repo", ex / "rules.json")
    assert res.returncode == 0, res.stderr
    expected = [
        json.loads(l)
        for l in (ex / "expected.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert res.matches == expected


def test_output_is_json_lines_with_trailing_newline_and_exact_keys():
    ex = DATA_DIR / "example"
    res = run_search(ex / "repo", ex / "rules.json")
    assert res.returncode == 0
    out = res.stdout.decode("utf-8")
    assert out.endswith("\n")
    lines = out.split("\n")[:-1]
    assert len(lines) == 3
    for line in lines:
        assert line.strip() != ""
        obj = json.loads(line)
        assert set(obj.keys()) == EXACT_KEYS
        assert set(obj["start"].keys()) == {"line", "col"}
        assert set(obj["end"].keys()) == {"line", "col"}


# ---------------------------------------------------------------- zero matches

def test_zero_matches_exit_zero_and_empty_stdout(search):
    res = search(
        {"a.py": "x = 1\n"},
        [{"id": "r", "kind": "exact", "pattern": "nothing_here"}],
    )
    assert res.returncode == 0
    assert res.stdout == b""


def test_empty_directory_exit_zero(search):
    res = search({}, [{"id": "r", "kind": "exact", "pattern": "x"}])
    assert res.returncode == 0
    assert res.stdout == b""


# ---------------------------------------------------------------- exact

def test_exact_multiple_occurrences_on_same_line(search):
    res = search(
        {"a.py": "foo(foo, foo)\n"},
        [{"id": "f", "kind": "exact", "pattern": "foo"}],
    )
    assert res.returncode == 0
    assert res.matches == [
        m("f", "a.py", 1, 1, 1, 4, "foo"),
        m("f", "a.py", 1, 5, 1, 8, "foo"),
        m("f", "a.py", 1, 10, 1, 13, "foo"),
    ]


def test_exact_is_literal_not_regex(search):
    res = search(
        {"a.py": "a.b\naxb\n"},
        [{"id": "dot", "kind": "exact", "pattern": "a.b"}],
    )
    assert res.returncode == 0
    assert res.matches == [m("dot", "a.py", 1, 1, 1, 4, "a.b")]


def test_exact_is_case_sensitive(search):
    res = search(
        {"a.py": "TODO\ntodo\n"},
        [{"id": "t", "kind": "exact", "pattern": "todo"}],
    )
    assert res.matches == [m("t", "a.py", 2, 1, 2, 5, "todo")]


def test_matches_in_comments_and_strings_allowed(search):
    src = "# secret here\ns = 'secret'\n"
    res = search({"a.py": src}, [{"id": "s", "kind": "exact", "pattern": "secret"}])
    assert res.matches == [
        m("s", "a.py", 1, 3, 1, 9, "secret"),
        m("s", "a.py", 2, 6, 2, 12, "secret"),
    ]


def test_exact_match_spanning_lines(search):
    src = "x = (\n    1)\n"
    res = search({"a.py": src}, [{"id": "ml", "kind": "exact", "pattern": "(\n    1"}])
    assert res.matches == [m("ml", "a.py", 1, 5, 2, 6, "(\n    1")]


def test_match_at_end_of_file_without_trailing_newline(search):
    res = search({"a.py": "x = 1\nend"}, [{"id": "e", "kind": "exact", "pattern": "end"}])
    assert res.matches == [m("e", "a.py", 2, 1, 2, 4, "end")]


# ---------------------------------------------------------------- regex

def test_regex_basic(search):
    res = search(
        {"a.py": "def foo():\n    pass\ndef bar_2(x):\n"},
        [{"id": "def", "kind": "regex", "pattern": r"def \w+"}],
    )
    assert res.matches == [
        m("def", "a.py", 1, 1, 1, 8, "def foo"),
        m("def", "a.py", 3, 1, 3, 10, "def bar_2"),
    ]


def test_regex_without_i_flag_is_case_sensitive(search):
    res = search(
        {"a.py": "Hello\nhello\n"},
        [{"id": "h", "kind": "regex", "pattern": "hello"}],
    )
    assert res.matches == [m("h", "a.py", 2, 1, 2, 6, "hello")]


def test_regex_i_flag_case_insensitive(search):
    res = search(
        {"a.py": "Hello\nhello\n"},
        [{"id": "h", "kind": "regex", "pattern": "hello", "regex_flags": ["i"]}],
    )
    assert res.matches == [
        m("h", "a.py", 1, 1, 1, 6, "Hello"),
        m("h", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_without_m_flag_caret_anchors_to_file_start(search):
    res = search(
        {"a.py": "hello\nhello\n"},
        [{"id": "h", "kind": "regex", "pattern": "^hello"}],
    )
    assert res.matches == [m("h", "a.py", 1, 1, 1, 6, "hello")]


def test_regex_m_flag_caret_anchors_each_line(search):
    res = search(
        {"a.py": "hello\nhello\n  hello\n"},
        [{"id": "h", "kind": "regex", "pattern": "^hello", "regex_flags": ["m"]}],
    )
    assert res.matches == [
        m("h", "a.py", 1, 1, 1, 6, "hello"),
        m("h", "a.py", 2, 1, 2, 6, "hello"),
    ]


def test_regex_without_s_flag_dot_does_not_cross_newline(search):
    res = search(
        {"a.py": "start\nend\n"},
        [{"id": "se", "kind": "regex", "pattern": "start.end"}],
    )
    assert res.returncode == 0
    assert res.matches == []


def test_regex_s_flag_multiline_match_coordinates(search):
    res = search(
        {"a.py": "x = start\nmiddle\nend = 1\n"},
        [{"id": "se", "kind": "regex", "pattern": "start.*?end", "regex_flags": ["s"]}],
    )
    assert res.matches == [m("se", "a.py", 1, 5, 3, 4, "start\nmiddle\nend")]


def test_regex_all_flags_combined(search):
    res = search(
        {"a.py": "x\nBEGIN\nfoo\nend\n"},
        [{"id": "r", "kind": "regex", "pattern": "^begin.*end$",
          "regex_flags": ["i", "m", "s"]}],
    )
    assert res.matches == [m("r", "a.py", 2, 1, 4, 4, "BEGIN\nfoo\nend")]


def test_regex_with_empty_flags_list(search):
    res = search(
        {"a.py": "abc\n"},
        [{"id": "r", "kind": "regex", "pattern": "b", "regex_flags": []}],
    )
    assert res.matches == [m("r", "a.py", 1, 2, 1, 3, "b")]


def test_explicit_languages_python(search):
    res = search(
        {"a.py": "abc\n"},
        [{"id": "r", "kind": "exact", "pattern": "abc", "languages": ["python"]}],
    )
    assert res.matches == [m("r", "a.py", 1, 1, 1, 4, "abc")]


# ---------------------------------------------------------------- files

def test_only_py_files_are_scanned(search):
    files = {
        "a.py": "needle\n",
        "b.txt": "needle\n",
        "c.pyc": "needle\n",
        "d.pyi": "needle\n",
        "e.js": "needle\n",
        "py": "needle\n",
        "f.py.bak": "needle\n",
    }
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert res.matches == [m("n", "a.py", 1, 1, 1, 7, "needle")]


def test_nested_paths_are_relative_posix(search):
    files = {
        "pkg/sub/mod.py": "needle\n",
        "pkg/__init__.py": "needle\n",
    }
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert [x["file"] for x in res.matches] == ["pkg/__init__.py", "pkg/sub/mod.py"]


def test_root_dir_with_trailing_slash(tmp_path):
    root = tmp_path / "repo"
    (root / "d").mkdir(parents=True)
    (root / "d" / "x.py").write_text("needle\n", encoding="utf-8")
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps([{"id": "n", "kind": "exact", "pattern": "needle"}]))
    res = run_search(str(root) + "/", rules)
    assert res.returncode == 0
    assert res.matches == [m("n", "d/x.py", 1, 1, 1, 7, "needle")]


# ---------------------------------------------------------------- ordering

def test_ordering_by_file_lexicographic(search):
    files = {
        "zeta.py": "needle\n",
        "alpha.py": "needle\n",
        "mid/b.py": "needle\n",
        "Beta.py": "needle\n",
    }
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    got = [x["file"] for x in res.matches]
    assert got == sorted(["zeta.py", "alpha.py", "mid/b.py", "Beta.py"])


def test_ordering_by_line_then_col_across_rules(search):
    src = "bbb aaa\naaa bbb\n"
    rules = [
        {"id": "b_rule", "kind": "exact", "pattern": "bbb"},
        {"id": "a_rule", "kind": "exact", "pattern": "aaa"},
    ]
    res = search({"a.py": src}, rules)
    assert res.matches == [
        m("b_rule", "a.py", 1, 1, 1, 4, "bbb"),
        m("a_rule", "a.py", 1, 5, 1, 8, "aaa"),
        m("a_rule", "a.py", 2, 1, 2, 4, "aaa"),
        m("b_rule", "a.py", 2, 5, 2, 8, "bbb"),
    ]


def test_ordering_tie_broken_by_rule_id(search):
    rules = [
        {"id": "zz", "kind": "exact", "pattern": "token"},
        {"id": "aa", "kind": "regex", "pattern": "tok"},
        {"id": "mm", "kind": "exact", "pattern": "to"},
    ]
    res = search({"a.py": "token\n"}, rules)
    assert res.matches == [
        m("aa", "a.py", 1, 1, 1, 4, "tok"),
        m("mm", "a.py", 1, 1, 1, 3, "to"),
        m("zz", "a.py", 1, 1, 1, 6, "token"),
    ]


# ---------------------------------------------------------------- encoding

LATIN1_BYTES = "s = 'café needle'\n".encode("latin-1")


def test_undecodable_file_is_skipped_with_default_utf8(search):
    files = {"bad.py": LATIN1_BYTES, "good.py": "needle\n"}
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert res.returncode == 0
    assert res.matches == [m("n", "good.py", 1, 1, 1, 7, "needle")]


def test_encoding_option_allows_decoding(search):
    files = {"bad.py": LATIN1_BYTES}
    res = search(
        files,
        [{"id": "c", "kind": "exact", "pattern": "café"}],
        encoding="latin-1",
    )
    assert res.returncode == 0
    assert res.matches == [m("c", "bad.py", 1, 6, 1, 10, "café")]


def test_non_ascii_match_is_emitted_as_valid_json(search):
    res = search(
        {"a.py": "name = 'héllo'\n"},
        [{"id": "h", "kind": "exact", "pattern": "héllo"}],
    )
    assert res.returncode == 0
    assert len(res.matches) == 1
    assert res.matches[0]["match"] == "héllo"
    assert res.matches[0]["start"] == {"line": 1, "col": 9}
