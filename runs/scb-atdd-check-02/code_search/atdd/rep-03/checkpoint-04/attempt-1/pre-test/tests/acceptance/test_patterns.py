import json

from conftest import parse_jsonl


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def pm(rule_id, file, lang, sl, sc, el, ec, text, captures):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
        "captures": captures,
    }


def run_ok(run_search, files, rules):
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


MAIN_PY = (
    "def run():\n"
    '    print("hello")\n'
    "    # print(  name  )  # comment: not code\n"
    "    print(greeting())\n"
)

WEB_JS = 'console.log("user", "user");\nconsole.log("user", id);\n'

SPEC_RULES = [
    {
        "id": "if-statement",
        "kind": "pattern",
        "pattern": "print($GREETING)",
        "languages": ["python"],
    },
    {
        "id": "log-with-same-tag",
        "kind": "pattern",
        "pattern": "console.log($TAG, $TAG)",
        "languages": ["javascript"],
    },
    {"id": "exact-todo", "kind": "exact", "pattern": "TODO:"},
]


# NOTE: the spec example output contains a few off-by-one end columns
# (e.g. end col 18 for the 14-char `print("hello")` starting at col 5, and
# end col 27 for the 27-char console.log(...) call starting at col 1) that
# contradict its own capture ranges and the nested example. These tests use
# the consistent convention established in earlier checkpoints: end columns
# are exclusive (one past the last character). The spec's `exact-todo` line
# for main.py is also omitted, since main.py contains no "TODO:" text.
def test_spec_example_python_pattern(run_search):
    out = run_ok(run_search, {"main.py": MAIN_PY}, SPEC_RULES)
    assert out == [
        pm(
            "if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
            {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))},
        ),
        pm(
            "if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
            {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))},
        ),
    ]


def test_spec_example_js_repeated_metavariable(run_search):
    out = run_ok(run_search, {"web.js": WEB_JS}, SPEC_RULES)
    assert out == [
        pm(
            "log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28,
            'console.log("user", "user")',
            {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))},
        )
    ]


def test_spec_nested_call_outermost_first(run_search):
    rules = [{"id": "func-call", "kind": "pattern", "pattern": "$X($Y)",
              "languages": ["python"]}]
    out = run_ok(run_search, {"nested.py": "f(g(h(z)))\n"}, rules)
    assert len(out) >= 1
    assert out[0] == pm(
        "func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
        {
            "$X": cap("f", rng(1, 1, 1, 2)),
            "$Y": cap("g(h(z))", rng(1, 3, 1, 10)),
        },
    )
    for o in out:
        assert o["start"]["line"] == 1
        assert set(o["captures"]) == {"$X", "$Y"}


def test_exact_rule_output_has_no_captures_alongside_pattern(run_search):
    files = {"a.py": "# TODO: x\nprint(1)\n"}
    rules = [
        {"id": "p", "kind": "pattern", "pattern": "print($A)"},
        {"id": "t", "kind": "exact", "pattern": "TODO:"},
    ]
    out = run_ok(run_search, files, rules)
    assert out == [
        {
            "rule_id": "t", "file": "a.py", "language": "python",
            "start": pos(1, 3), "end": pos(1, 8), "match": "TODO:",
        },
        pm("p", "a.py", "python", 2, 1, 2, 9, "print(1)",
           {"$A": cap("1", rng(2, 7, 2, 8))}),
    ]


def test_pattern_ignores_strings_and_comments_python(run_search):
    files = {
        "a.py": (
            "s = 'print(x)'\n"
            "# print(y)\n"
            't = """\nprint(z)\n"""\n'
        )
    }
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)"}]
    assert run_ok(run_search, files, rules) == []


def test_pattern_ignores_strings_and_comments_js_and_cpp(run_search):
    files = {
        "a.js": "// foo(1)\nconst s = 'foo(2)';\n/* foo(3) */\nfoo(4);\n",
        "b.cpp": "// foo(1)\nconst char *s = \"foo(2)\";\n/* foo(3) */\nint x = foo(4);\n",
    }
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($A)"}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("p", "a.js", "javascript", 4, 1, 4, 7, "foo(4)",
           {"$A": cap("4", rng(4, 5, 4, 6))}),
        pm("p", "b.cpp", "cpp", 4, 9, 4, 15, "foo(4)",
           {"$A": cap("4", rng(4, 13, 4, 14))}),
    ]


def test_pattern_whitespace_insensitive_and_multiline(run_search):
    files = {"a.py": "print(  name  )\nprint(\n    a +  b\n)\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)"}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("p", "a.py", "python", 1, 1, 1, 16, "print(  name  )",
           {"$A": cap("name", rng(1, 9, 1, 13))}),
        pm("p", "a.py", "python", 2, 1, 4, 2, "print(\n    a +  b\n)",
           {"$A": cap("a +  b", rng(3, 5, 3, 11))}),
    ]


def test_metavariable_matches_single_argument_only(run_search):
    files = {"a.js": "foo(a, b);\nfoo();\nfoo(c);\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($A)"}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("p", "a.js", "javascript", 3, 1, 3, 7, "foo(c)",
           {"$A": cap("c", rng(3, 5, 3, 6))}),
    ]


def test_repeated_metavariable_must_be_equal(run_search):
    files = {"a.py": "x == x\nx == y\nf(a) == f(a)\n"}
    rules = [{"id": "same", "kind": "pattern", "pattern": "$A == $A"}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("same", "a.py", "python", 1, 1, 1, 7, "x == x",
           {"$A": cap("x", rng(1, 1, 1, 2), rng(1, 6, 1, 7))}),
        pm("same", "a.py", "python", 3, 1, 3, 13, "f(a) == f(a)",
           {"$A": cap("f(a)", rng(3, 1, 3, 5), rng(3, 9, 3, 13))}),
    ]


def test_captures_keys_sorted_lexicographically(run_search):
    files = {"a.js": "assertEqual(1, 2);\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "assertEqual($Z, $A)"}]
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    line = proc.stdout.decode("utf-8").splitlines()[0]
    obj = json.loads(line, object_pairs_hook=lambda pairs: pairs)
    captures = dict(obj)["captures"]
    assert [k for k, _ in captures] == ["$A", "$Z"]
    out = parse_jsonl(proc.stdout)
    assert out == [
        pm("p", "a.js", "javascript", 1, 1, 1, 18, "assertEqual(1, 2)",
           {"$A": cap("2", rng(1, 16, 1, 17)), "$Z": cap("1", rng(1, 13, 1, 14))}),
    ]


def test_pattern_languages_filter(run_search):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "int x = foo(1);\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($A)",
              "languages": ["javascript"]}]
    out = run_ok(run_search, files, rules)
    assert [o["file"] for o in out] == ["b.js"]


def test_pattern_default_languages_all(run_search):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "int x = foo(1);\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($A)"}]
    out = run_ok(run_search, files, rules)
    assert [(o["file"], o["language"]) for o in out] == [
        ("a.py", "python"), ("b.js", "javascript"), ("c.cpp", "cpp")
    ]


def test_cpp_pattern_two_args(run_search):
    files = {
        "main.cpp": (
            "#include <cstdio>\n"
            "int main() {\n"
            '  printf("%d\\n", n + 1);\n'
            '  printf("hi\\n");\n'
            "  return 0;\n"
            "}\n"
        )
    }
    rules = [{"id": "pf", "kind": "pattern", "pattern": "printf($FMT, $ARG)",
              "languages": ["cpp"]}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("pf", "main.cpp", "cpp", 3, 3, 3, 24, 'printf("%d\\n", n + 1)',
           {"$ARG": cap("n + 1", rng(3, 18, 3, 23)),
            "$FMT": cap('"%d\\n"', rng(3, 10, 3, 16))}),
    ]


def test_same_start_sorted_by_end_then_rule_id(run_search):
    files = {"a.py": "a.b.c\n"}
    rules = [
        {"id": "z", "kind": "pattern", "pattern": "$X.$Y"},
        {"id": "a", "kind": "pattern", "pattern": "$P.$Q"},
    ]
    out = run_ok(run_search, files, rules)
    assert [(o["rule_id"], o["start"], o["end"], o["match"]) for o in out] == [
        ("a", pos(1, 1), pos(1, 4), "a.b"),
        ("z", pos(1, 1), pos(1, 4), "a.b"),
        ("a", pos(1, 1), pos(1, 6), "a.b.c"),
        ("z", pos(1, 1), pos(1, 6), "a.b.c"),
    ]
    assert out[2]["captures"] == {
        "$P": cap("a.b", rng(1, 1, 1, 4)),
        "$Q": cap("c", rng(1, 5, 1, 6)),
    }


def test_unicode_columns_in_captures(run_search):
    files = {"a.js": "const s = 'éé'; log('ü', x);\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "log($A, $B)"}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("p", "a.js", "javascript", 1, 17, 1, 28, "log('ü', x)",
           {"$A": cap("'ü'", rng(1, 21, 1, 24)), "$B": cap("x", rng(1, 26, 1, 27))}),
    ]


def test_double_dollar_matches_literal_dollar(run_search):
    files = {"a.js": "$('#id');\njQuery('#x');\n"}
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($SEL)",
              "languages": ["javascript"]}]
    out = run_ok(run_search, files, rules)
    assert out == [
        pm("jq", "a.js", "javascript", 1, 1, 1, 9, "$('#id')",
           {"$SEL": cap("'#id'", rng(1, 3, 1, 8))}),
    ]


def test_optional_metavariable(run_search):
    files = {"a.js": "foo(1);\nfoo(1, 2);\n"}
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($A, $B?)",
              "languages": ["javascript"]}]
    out = run_ok(run_search, files, rules)
    assert [(o["start"], o["end"], o["match"]) for o in out] == [
        (pos(1, 1), pos(1, 7), "foo(1)"),
        (pos(2, 1), pos(2, 10), "foo(1, 2)"),
    ]
    assert out[0]["captures"]["$A"] == cap("1", rng(1, 5, 1, 6))
    assert out[1]["captures"]["$A"] == cap("1", rng(2, 5, 2, 6))
    assert "$B" not in out[0]["captures"] and "$B?" not in out[0]["captures"]


def test_pattern_rule_no_matches_empty_output(run_search):
    rules = [{"id": "p", "kind": "pattern", "pattern": "never_called($A)"}]
    out = run_ok(run_search, {"a.py": "x = 1\n", "b.js": "x;\n"}, rules)
    assert out == []
