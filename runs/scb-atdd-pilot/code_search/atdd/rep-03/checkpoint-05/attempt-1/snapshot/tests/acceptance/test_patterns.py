"""Acceptance tests for structure-aware `pattern` rules (checkpoint 3)."""
import json


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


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


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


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
]

SPEC_MAIN_PY = (
    "def run():\n"
    '    print("hello")\n'
    "    # print(  name  )  # comment: not code\n"
    "    print(greeting())\n"
)

SPEC_WEB_JS = 'console.log("user", "user");\nconsole.log("user", id);\n'


def test_spec_example(runner):
    runner.write("main.py", SPEC_MAIN_PY)
    runner.write("web.js", SPEC_WEB_JS)
    assert runner.matches(SPEC_RULES) == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 18, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 22))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 27,
           'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
    ]


def test_spec_example_mixed_with_exact_rule(runner):
    runner.write("main.py", SPEC_MAIN_PY + "# TODO: later\n")
    runner.write("web.js", SPEC_WEB_JS)
    rules = SPEC_RULES + [{"id": "exact-todo", "kind": "exact", "pattern": "TODO:"}]
    res = runner.matches(rules)
    exact = [r for r in res if r["rule_id"] == "exact-todo"]
    assert exact == [
        {
            "rule_id": "exact-todo",
            "file": "main.py",
            "language": "python",
            "start": pos(5, 3),
            "end": pos(5, 8),
            "match": "TODO:",
        }
    ]
    assert "captures" not in exact[0]
    pattern_ids = [(r["rule_id"], r["file"], r["start"]["line"]) for r in res
                   if r["rule_id"] != "exact-todo"]
    assert pattern_ids == [
        ("if-statement", "main.py", 2),
        ("if-statement", "main.py", 4),
        ("log-with-same-tag", "web.js", 1),
    ]


def test_spec_example_nested_call(runner):
    runner.write("nested.py", "f(g(h(z)))\n")
    rules = [{"id": "func-call", "kind": "pattern", "pattern": "$X($Y)",
              "languages": ["python"]}]
    assert runner.matches(rules) == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
           {"$X": cap("f", rng(1, 1, 1, 2)), "$Y": cap("g(h(z))", rng(1, 3, 1, 10))}),
    ]


def test_raw_output_shape_and_capture_key_order(runner):
    runner.write("a.py", "total = compute(1)\n")
    rules = [{"id": "assign", "kind": "pattern", "pattern": "$Z = $A($B)",
              "languages": ["python"]}]
    proc = runner.run(rules)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert set(obj.keys()) == {
        "rule_id", "file", "language", "start", "end", "match", "captures"}
    assert list(obj["captures"].keys()) == ["$A", "$B", "$Z"]
    assert obj["captures"] == {
        "$A": cap("compute", rng(1, 9, 1, 16)),
        "$B": cap("1", rng(1, 17, 1, 18)),
        "$Z": cap("total", rng(1, 1, 1, 6)),
    }
    assert obj["match"] == "total = compute(1)"
    assert obj["start"] == pos(1, 1) and obj["end"] == pos(1, 19)


def test_same_metavariable_requires_same_text(runner):
    runner.write("w.js", 'console.log("a", "b");\nconsole.log(x, x);\n')
    rules = [{"id": "same", "kind": "pattern", "pattern": "console.log($T, $T)",
              "languages": ["javascript"]}]
    assert runner.matches(rules) == [
        pm("same", "w.js", "javascript", 2, 1, 2, 18, "console.log(x, x)",
           {"$T": cap("x", rng(2, 13, 2, 14), rng(2, 16, 2, 17))}),
    ]


def test_whitespace_and_line_breaks_ignored(runner):
    src = "console.log(\n  a,\n  b\n);\n"
    runner.write("w.js", src)
    rules = [{"id": "log2", "kind": "pattern", "pattern": "console.log($A, $B)",
              "languages": ["javascript"]}]
    assert runner.matches(rules) == [
        pm("log2", "w.js", "javascript", 1, 1, 4, 2, "console.log(\n  a,\n  b\n)",
           {"$A": cap("a", rng(2, 3, 2, 4)), "$B": cap("b", rng(3, 3, 3, 4))}),
    ]


def test_comments_and_strings_not_matched(runner):
    src = (
        "# print(x)\n"
        "s = 'print(y)'\n"
        "print(z)\n"
    )
    runner.write("a.py", src)
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)",
              "languages": ["python"]}]
    assert runner.matches(rules) == [
        pm("p", "a.py", "python", 3, 1, 3, 9, "print(z)",
           {"$X": cap("z", rng(3, 7, 3, 8))}),
    ]


def test_metavariable_matches_single_element_only(runner):
    runner.write("a.py", "print(a, b)\nprint()\nprint(a)\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)",
              "languages": ["python"]}]
    assert runner.matches(rules) == [
        pm("p", "a.py", "python", 3, 1, 3, 9, "print(a)",
           {"$X": cap("a", rng(3, 7, 3, 8))}),
    ]


def test_identifier_not_matched_as_substring(runner):
    runner.write("a.py", "myprint(1)\nprinter(2)\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)",
              "languages": ["python"]}]
    assert runner.matches(rules) == []


def test_pattern_languages_filter(runner):
    runner.write("a.py", "foo(1)\n")
    runner.write("b.js", "foo(1);\n")
    runner.write("c.cpp", "int main() { foo(1); }\n")
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($X)",
              "languages": ["javascript"]}]
    assert runner.matches(rules) == [
        pm("f", "b.js", "javascript", 1, 1, 1, 7, "foo(1)",
           {"$X": cap("1", rng(1, 5, 1, 6))}),
    ]


def test_pattern_default_languages_all_three(runner):
    runner.write("a.py", "foo(1)\n")
    runner.write("b.js", "foo(2);\n")
    runner.write("c.cpp", "int main() { foo(3); }\n")
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($X)"}]
    res = runner.matches(rules)
    key = lambda r: r["file"]
    assert sorted(res, key=key) == sorted([
        pm("f", "a.py", "python", 1, 1, 1, 7, "foo(1)",
           {"$X": cap("1", rng(1, 5, 1, 6))}),
        pm("f", "b.js", "javascript", 1, 1, 1, 7, "foo(2)",
           {"$X": cap("2", rng(1, 5, 1, 6))}),
        pm("f", "c.cpp", "cpp", 1, 14, 1, 20, "foo(3)",
           {"$X": cap("3", rng(1, 18, 1, 19))}),
    ], key=key)


def test_cpp_pattern(runner):
    src = 'int main() {\n  printf("%d\\n", n);\n  printf("x");\n  return 0;\n}\n'
    runner.write("m.cc", src)
    rules = [{"id": "pf", "kind": "pattern", "pattern": "printf($FMT, $V)",
              "languages": ["cpp"]}]
    assert runner.matches(rules) == [
        pm("pf", "m.cc", "cpp", 2, 3, 2, 20, 'printf("%d\\n", n)',
           {"$FMT": cap('"%d\\n"', rng(2, 10, 2, 16)), "$V": cap("n", rng(2, 18, 2, 19))}),
    ]


def test_dollar_dollar_matches_literal_dollar(runner):
    runner.write("q.js", '$("#id");\njQuery("#id");\n')
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($SEL)",
              "languages": ["javascript"]}]
    assert runner.matches(rules) == [
        pm("jq", "q.js", "javascript", 1, 1, 1, 8, '$("#id")',
           {"$SEL": cap('"#id"', rng(1, 3, 1, 8))}),
    ]


def test_optional_metavariable(runner):
    src = "def f():\n    return\n\ndef g():\n    return 5\n"
    runner.write("a.py", src)
    rules = [{"id": "ret", "kind": "pattern", "pattern": "return $X?",
              "languages": ["python"]}]
    res = runner.matches(rules)
    assert [(r["start"], r["end"], r["match"]) for r in res] == [
        (pos(2, 5), pos(2, 11), "return"),
        (pos(5, 5), pos(5, 13), "return 5"),
    ]
    assert res[1]["captures"]["$X?" if "$X?" in res[1]["captures"] else "$X"] == cap(
        "5", rng(5, 12, 5, 13))
    assert res[0]["captures"] == {}


def test_unicode_columns_in_captures(runner):
    runner.write("u.py", 's = "é"; print("ü")\n')
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)",
              "languages": ["python"]}]
    assert runner.matches(rules) == [
        pm("p", "u.py", "python", 1, 10, 1, 20, 'print("ü")',
           {"$X": cap('"ü"', rng(1, 16, 1, 19))}),
    ]


def test_same_start_sorted_by_end_then_rule_id(runner):
    runner.write("a.py", "foo(1).bar\n")
    rules = [
        {"id": "a-attr", "kind": "pattern", "pattern": "foo($X).bar",
         "languages": ["python"]},
        {"id": "z-call", "kind": "pattern", "pattern": "foo($X)",
         "languages": ["python"]},
        {"id": "b-call", "kind": "pattern", "pattern": "foo($Y)",
         "languages": ["python"]},
    ]
    res = runner.matches(rules)
    assert [(r["rule_id"], r["end"]) for r in res] == [
        ("b-call", pos(1, 7)),
        ("z-call", pos(1, 7)),
        ("a-attr", pos(1, 11)),
    ]


def test_multiple_matches_in_file_ordered_by_position(runner):
    runner.write("a.js", "foo(1); bar(2);\nfoo(3);\n")
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($X)",
              "languages": ["javascript"]}]
    res = runner.matches(rules)
    assert [(r["start"], r["captures"]["$X"]["text"]) for r in res] == [
        (pos(1, 1), "1"),
        (pos(2, 1), "3"),
    ]


def test_exact_and_regex_unchanged_no_captures(runner):
    runner.write("a.py", "foo(1)\n")
    rules = [
        {"id": "e", "kind": "exact", "pattern": "foo"},
        {"id": "r", "kind": "regex", "pattern": "\\d"},
    ]
    res = runner.matches(rules)
    assert all("captures" not in r for r in res)
    assert [r["rule_id"] for r in res] == ["e", "r"]
