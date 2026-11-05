"""Acceptance tests for structure-aware `kind: "pattern"` rules."""
import json

from conftest import DATA_DIR, run_search


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def pm(rule_id, file, language, sl, sc, el, ec, text, captures):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
        "captures": captures,
    }


def prule(rid, pattern, languages=None):
    r = {"id": rid, "kind": "pattern", "pattern": pattern}
    if languages is not None:
        r["languages"] = languages
    return r


def spans(res):
    return [(o["start"]["line"], o["start"]["col"], o["end"]["line"], o["end"]["col"])
            for o in res.matches]


# ---------------------------------------------------------------- spec examples

def test_spec_pattern_example():
    # The spec's sample main.py contains no "TODO:", so only the pattern
    # matches of the example are expected (the exact rule matches nothing).
    ex = DATA_DIR / "example_pattern"
    res = run_search(ex / "repo", ex / "rules.json")
    assert res.returncode == 0, res.stderr
    expected = [
        json.loads(l)
        for l in (ex / "expected.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert res.matches == expected


def test_spec_nested_call_example_outer_match(search):
    res = search({"nested.py": "f(g(h(z)))\n"}, [prule("func-call", "$X($Y)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches[0] == pm(
        "func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
        {
            "$X": cap("f", rng(1, 1, 1, 2)),
            "$Y": cap("g(h(z))", rng(1, 3, 1, 10)),
        },
    )


def test_pattern_output_key_order_and_captures_sorted(search):
    res = search({"a.py": "x = b + a\n"}, [prule("add", "$Z + $A", ["python"])])
    assert res.returncode == 0, res.stderr
    obj = json.loads(res.stdout.decode("utf-8").splitlines()[0])
    assert list(obj.keys()) == [
        "rule_id", "file", "language", "start", "end", "match", "captures"
    ]
    assert list(obj["captures"].keys()) == ["$A", "$Z"]
    assert obj["captures"] == {
        "$A": cap("a", rng(1, 9, 1, 10)),
        "$Z": cap("b", rng(1, 5, 1, 6)),
    }
    assert obj["match"] == "b + a"


def test_exact_and_regex_matches_have_no_captures_key(search):
    res = search(
        {"a.py": "foo(1)\n"},
        [
            {"id": "e", "kind": "exact", "pattern": "foo"},
            {"id": "r", "kind": "regex", "pattern": "fo+"},
            prule("p", "foo($A)"),
        ],
    )
    assert res.returncode == 0, res.stderr
    by_id = {o["rule_id"]: o for o in res.matches}
    assert "captures" not in by_id["e"]
    assert "captures" not in by_id["r"]
    assert by_id["p"]["captures"] == {"$A": cap("1", rng(1, 5, 1, 6))}


# ---------------------------------------------------------------- structural matching

def test_comments_and_strings_are_not_matched_python(search):
    src = (
        "# print(x)\n"
        "s = 'print(y)'\n"
        't = """\nprint(z)\n"""\n'
        "print(w)\n"
    )
    res = search({"a.py": src}, [prule("p", "print($A)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("p", "a.py", "python", 6, 1, 6, 9, "print(w)", {"$A": cap("w", rng(6, 7, 6, 8))})
    ]


def test_comments_and_strings_are_not_matched_javascript(search):
    src = "// foo(a)\n/* foo(b) */\nconst s = \"foo(c)\";\nfoo(d);\n"
    res = search({"a.js": src}, [prule("p", "foo($A)", ["javascript"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("p", "a.js", "javascript", 4, 1, 4, 7, "foo(d)", {"$A": cap("d", rng(4, 5, 4, 6))})
    ]


def test_whitespace_insensitive_and_match_is_source_text(search):
    res = search({"a.py": "print(  name  )\n"}, [prule("p", "print($A)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("p", "a.py", "python", 1, 1, 1, 16, "print(  name  )",
           {"$A": cap("name", rng(1, 9, 1, 13))})
    ]


def test_multiline_match_positions(search):
    src = "foo(\n    bar,\n    baz\n)\n"
    res = search({"a.py": src}, [prule("p", "foo($A, $B)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("p", "a.py", "python", 1, 1, 4, 2, "foo(\n    bar,\n    baz\n)",
           {"$A": cap("bar", rng(2, 5, 2, 8)), "$B": cap("baz", rng(3, 5, 3, 8))})
    ]


def test_literal_parts_must_match(search):
    res = search({"a.py": "foo(1)\nfoo(2)\nbar(1)\n"}, [prule("p", "foo(1)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [pm("p", "a.py", "python", 1, 1, 1, 7, "foo(1)", {})]


def test_argument_count_must_match(search):
    res = search(
        {"a.py": "foo(1)\nfoo(1, 2)\nfoo()\n"},
        [prule("p", "foo($A)", ["python"])],
    )
    assert res.returncode == 0, res.stderr
    assert spans(res) == [(1, 1, 1, 7)]


def test_repeated_metavariable_must_bind_same_text(search):
    src = "count = count + 1\na = b + 1\n"
    res = search({"a.py": src}, [prule("inc", "$X = $X + 1", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("inc", "a.py", "python", 1, 1, 1, 18, "count = count + 1",
           {"$X": cap("count", rng(1, 1, 1, 6), rng(1, 9, 1, 14))})
    ]


def test_metavariable_matches_complex_expression(search):
    res = search(
        {"a.js": "console.log(a.b[0] + f(1, 2));\n"},
        [prule("log", "console.log($MSG)", ["javascript"])],
    )
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("log", "a.js", "javascript", 1, 1, 1, 30, "console.log(a.b[0] + f(1, 2))",
           {"$MSG": cap("a.b[0] + f(1, 2)", rng(1, 13, 1, 29))})
    ]


def test_multiple_matches_in_file_are_ordered(search):
    src = "if x:\n    log(1)\nlog(2)\n"
    res = search({"a.py": src}, [prule("p", "log($A)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert spans(res) == [(2, 5, 2, 11), (3, 1, 3, 7)]


# ---------------------------------------------------------------- languages

def test_cpp_pattern(search):
    src = '#include <cstdio>\nint main() {\n  printf("%d", x);\n  return 0;\n}\n'
    res = search({"m.cpp": src}, [prule("pf", "printf($FMT, $ARG)", ["cpp"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("pf", "m.cpp", "cpp", 3, 3, 3, 18, 'printf("%d", x)',
           {"$ARG": cap("x", rng(3, 16, 3, 17)), "$FMT": cap('"%d"', rng(3, 10, 3, 14))})
    ]


def test_pattern_languages_filter(search):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "void f() { foo(1); }\n"}
    res = search(files, [prule("p", "foo($A)", ["javascript"])])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"]) for o in res.matches] == [("b.js", "javascript")]


def test_pattern_default_languages_all_three(search):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "void f() { foo(1); }\n"}
    res = search(files, [prule("p", "foo($A)")])
    assert res.returncode == 0, res.stderr
    assert sorted((o["file"], o["language"], o["match"]) for o in res.matches) == [
        ("a.py", "python", "foo(1)"),
        ("b.js", "javascript", "foo(1)"),
        ("c.cpp", "cpp", "foo(1)"),
    ]


# ---------------------------------------------------------------- special metavariables

def test_double_dollar_matches_literal_dollar(search):
    src = "$.ajax(opts);\njq.ajax(opts);\n"
    res = search({"a.js": src}, [prule("jq", "$$.ajax($O)", ["javascript"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("jq", "a.js", "javascript", 1, 1, 1, 13, "$.ajax(opts)",
           {"$O": cap("opts", rng(1, 8, 1, 12))})
    ]


def test_optional_metavariable_matches_with_and_without(search):
    src = "def f():\n    return\n\ndef g():\n    return 5\n"
    res = search({"a.py": src}, [prule("ret", "return $X?", ["python"])])
    assert res.returncode == 0, res.stderr
    got = [(o["start"], o["end"], o["match"]) for o in res.matches]
    assert got == [
        (pos(2, 5), pos(2, 11), "return"),
        (pos(5, 5), pos(5, 13), "return 5"),
    ]
    present = res.matches[1]["captures"]
    assert len(present) == 1
    (only,) = present.values()
    assert only == cap("5", rng(5, 12, 5, 13))


# ---------------------------------------------------------------- unicode & ordering

def test_unicode_columns_in_captures(search):
    res = search({"a.py": 'x = "é"; print("ü", y)\n'}, [prule("p", "print($A, $B)", ["python"])])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        pm("p", "a.py", "python", 1, 10, 1, 23, 'print("ü", y)',
           {"$A": cap('"ü"', rng(1, 16, 1, 19)), "$B": cap("y", rng(1, 21, 1, 22))})
    ]


def test_same_start_sorted_by_end_then_rule_id(search):
    rules = [
        prule("a-call", "$A.$B($C)", ["python"]),
        prule("z-attr", "$A.$B", ["python"]),
        prule("m-attr", "$P.$Q", ["python"]),
    ]
    res = search({"a.py": "a.b(c)\n"}, rules)
    assert res.returncode == 0, res.stderr
    assert [(o["rule_id"], o["match"]) for o in res.matches] == [
        ("m-attr", "a.b"),
        ("z-attr", "a.b"),
        ("a-call", "a.b(c)"),
    ]


def test_pattern_and_exact_interleaved_by_position(search):
    src = "foo(1)\nbar = 1\nfoo(2)\n"
    rules = [prule("p", "foo($A)", ["python"]), {"id": "e", "kind": "exact", "pattern": "bar"}]
    res = search({"a.py": src}, rules)
    assert res.returncode == 0, res.stderr
    assert [(o["rule_id"], o["start"]["line"]) for o in res.matches] == [
        ("p", 1), ("e", 2), ("p", 3)
    ]
