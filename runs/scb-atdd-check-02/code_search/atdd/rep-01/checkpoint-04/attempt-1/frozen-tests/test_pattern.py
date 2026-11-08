"""Acceptance tests for structure-aware `kind: "pattern"` rules."""
import json


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def pm(rule_id, file, lang, sl, sc, el, ec, text, captures):
    return {"rule_id": rule_id, "file": file, "language": lang,
            "start": pos(sl, sc), "end": pos(el, ec),
            "match": text, "captures": captures}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def prule(rule_id, pattern, langs=None):
    r = {"id": rule_id, "kind": "pattern", "pattern": pattern}
    if langs is not None:
        r["languages"] = langs
    return r


# Note: the specification's example output lists some end columns off by one
# (e.g. a 14-character `print("hello")` starting at col 5 ending at col 18).
# Every other coordinate in the spec (exact matches, the nested-call example)
# uses exclusive end columns, so the expectations below follow that convention.
MAIN_PY = (
    'def run():\n'
    '    print("hello")\n'
    '    # print(  name  )  # comment: not code\n'
    '    print(greeting())\n'
)
WEB_JS = (
    'console.log("user", "user");\n'
    'console.log("user", id);\n'
)


def test_spec_example_python_print(runner):
    runner.write("main.py", MAIN_PY)
    res = runner.matches([prule("if-statement", "print($GREETING)", ["python"])])
    assert res == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
    ]


def test_spec_example_js_repeated_metavariable(runner):
    runner.write("web.js", WEB_JS)
    res = runner.matches([prule("log-with-same-tag", "console.log($TAG, $TAG)",
                                ["javascript"])])
    assert res == [
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28,
           'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
    ]


def test_spec_example_combined_with_exact_rule(runner):
    runner.write("main.py", MAIN_PY.replace("# print(", "# TODO: print("))
    runner.write("web.js", WEB_JS)
    rules = [
        prule("if-statement", "print($GREETING)", ["python"]),
        prule("log-with-same-tag", "console.log($TAG, $TAG)", ["javascript"]),
        {"id": "exact-todo", "kind": "exact", "pattern": "TODO:"},
    ]
    res = runner.matches(rules)
    key = lambda r: json.dumps(r, sort_keys=True)
    expected = [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28,
           'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
        {"rule_id": "exact-todo", "file": "main.py", "language": "python",
         "start": pos(3, 7), "end": pos(3, 12), "match": "TODO:"},
    ]
    assert sorted(res, key=key) == sorted(expected, key=key)
    # exact matches keep their previous shape (no captures key)
    for r in res:
        if r["rule_id"] == "exact-todo":
            assert "captures" not in r
        else:
            assert set(r) == {"rule_id", "file", "language", "start", "end",
                              "match", "captures"}


def test_spec_example_nested_call(runner):
    runner.write("nested.py", "f(g(h(z)))\n")
    res = runner.matches([prule("func-call", "$X($Y)", ["python"])])
    assert res == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
           {"$X": cap("f", rng(1, 1, 1, 2)),
            "$Y": cap("g(h(z))", rng(1, 3, 1, 10))}),
    ]


def test_captures_keys_serialized_sorted(runner):
    runner.write("a.py", "foo(1, 2)\n")
    proc = runner.run([prule("r", "foo($Z, $A)", ["python"])])
    assert proc.returncode == 0, proc.stderr
    line = proc.stdout.strip()
    assert line.index('"$A"') < line.index('"$Z"')
    obj = json.loads(line)
    assert obj["captures"] == {"$A": cap("2", rng(1, 8, 1, 9)),
                               "$Z": cap("1", rng(1, 5, 1, 6))}


def test_repeated_metavariable_must_match_same_text(runner):
    runner.write("a.js", "console.log(a, b);\nconsole.log(x, x);\n")
    res = runner.matches([prule("r", "console.log($T, $T)", ["javascript"])])
    assert [r["match"] for r in res] == ["console.log(x, x)"]
    assert res[0]["start"] == pos(2, 1)


def test_whitespace_insensitive_match_reports_source_text(runner):
    runner.write("a.py", "x = 1\nprint(  x  )\n")
    res = runner.matches([prule("r", "print($A)", ["python"])])
    assert res == [
        pm("r", "a.py", "python", 2, 1, 2, 13, "print(  x  )",
           {"$A": cap("x", rng(2, 9, 2, 10))}),
    ]


def test_multiline_match(runner):
    runner.write("a.py", "print(\n    value\n)\n")
    res = runner.matches([prule("r", "print($A)", ["python"])])
    assert res == [
        pm("r", "a.py", "python", 1, 1, 3, 2, "print(\n    value\n)",
           {"$A": cap("value", rng(2, 5, 2, 10))}),
    ]


def test_argument_count_must_match(runner):
    runner.write("a.py", "print(a, b)\nprint()\nprint(c)\n")
    res = runner.matches([prule("r", "print($A)", ["python"])])
    assert [r["match"] for r in res] == ["print(c)"]


def test_strings_and_comments_not_matched(runner):
    runner.write("a.py", 's = "print(x)"\n# print(y)\n')
    runner.write("b.js", "const s = 'eval(x)'; // eval(y)\n/* eval(z) */\n")
    runner.write("c.cpp", "// free(p)\nconst char *s = \"free(q)\";\n/* free(r) */\n")
    res = runner.matches([prule("p", "print($A)"), prule("e", "eval($A)"),
                          prule("f", "free($A)")])
    assert res == []


def test_cpp_pattern(runner):
    src = "#include <cstdlib>\nvoid f(char *buf) {\n    free(buf);\n}\n"
    runner.write("m.cpp", src)
    res = runner.matches([prule("free", "free($P)", ["cpp"])])
    assert res == [
        pm("free", "m.cpp", "cpp", 3, 5, 3, 14, "free(buf)",
           {"$P": cap("buf", rng(3, 10, 3, 13))}),
    ]


def test_binary_expression_pattern(runner):
    runner.write("a.js", "let z = foo + bar;\nlet w = foo - bar;\n")
    res = runner.matches([prule("r", "$L + $R", ["javascript"])])
    assert res == [
        pm("r", "a.js", "javascript", 1, 9, 1, 18, "foo + bar",
           {"$L": cap("foo", rng(1, 9, 1, 12)),
            "$R": cap("bar", rng(1, 15, 1, 18))}),
    ]


def test_pattern_languages_filter(runner):
    runner.write("a.py", "foo(1)\n")
    runner.write("b.js", "foo(1);\n")
    runner.write("c.cc", "int x = foo(1);\n")
    res = runner.matches([prule("r", "foo($A)", ["javascript"])])
    assert [(r["file"], r["language"]) for r in res] == [("b.js", "javascript")]


def test_pattern_default_languages_all(runner):
    runner.write("a.py", "foo(1)\n")
    runner.write("b.js", "foo(1);\n")
    runner.write("c.cc", "int x = foo(1);\n")
    res = runner.matches([prule("r", "foo($A)")])
    assert [(r["file"], r["language"], r["match"]) for r in res] == [
        ("a.py", "python", "foo(1)"),
        ("b.js", "javascript", "foo(1)"),
        ("c.cc", "cpp", "foo(1)"),
    ]


def test_pattern_without_metavariables_has_empty_captures(runner):
    runner.write("a.py", "x = 1\nfoo()\n")
    res = runner.matches([prule("r", "foo()", ["python"])])
    assert res == [pm("r", "a.py", "python", 2, 1, 2, 6, "foo()", {})]


def test_double_dollar_matches_literal_dollar(runner):
    runner.write("a.js", "$('#id');\njQuery('#id');\n")
    res = runner.matches([prule("r", "$$($SEL)", ["javascript"])])
    assert res == [
        pm("r", "a.js", "javascript", 1, 1, 1, 9, "$('#id')",
           {"$SEL": cap("'#id'", rng(1, 3, 1, 8))}),
    ]


def test_optional_metavariable(runner):
    runner.write("a.py", "foo(1, 2)\nfoo(3)\n")
    res = runner.matches([prule("r", "foo($A, $B?)", ["python"])])
    assert len(res) == 2
    first, second = res
    assert first["match"] == "foo(1, 2)"
    assert first["captures"] == {"$A": cap("1", rng(1, 5, 1, 6)),
                                 "$B": cap("2", rng(1, 8, 1, 9))}
    assert second["match"] == "foo(3)"
    assert second["start"] == pos(2, 1) and second["end"] == pos(2, 7)
    assert second["captures"]["$A"] == cap("3", rng(2, 5, 2, 6))
    assert "$B" not in second["captures"]


def test_unicode_columns_in_pattern_match(runner):
    runner.write("a.py", 's = "é"; print("ü")\n')
    res = runner.matches([prule("r", "print($A)", ["python"])])
    assert res == [
        pm("r", "a.py", "python", 1, 10, 1, 20, 'print("ü")',
           {"$A": cap('"ü"', rng(1, 16, 1, 19))}),
    ]


def test_same_start_sorted_by_end_then_rule_id(runner):
    runner.write("a.py", "obj.method(arg)\n")
    rules = [
        prule("z-call", "$O.$M($A)", ["python"]),
        prule("b-attr", "$O.$M", ["python"]),
        prule("a-attr", "$O.$M", ["python"]),
    ]
    res = runner.matches(rules)
    assert [(r["rule_id"], r["match"]) for r in res] == [
        ("a-attr", "obj.method"),
        ("b-attr", "obj.method"),
        ("z-call", "obj.method(arg)"),
    ]
    assert res[2]["captures"] == {
        "$A": cap("arg", rng(1, 12, 1, 15)),
        "$M": cap("method", rng(1, 5, 1, 11)),
        "$O": cap("obj", rng(1, 1, 1, 4)),
    }


def test_matches_ordered_by_position_within_file(runner):
    runner.write("a.js", "bar(1);\nfoo(2); foo(3);\n")
    res = runner.matches([prule("r", "foo($A)", ["javascript"])])
    assert [(r["start"], r["captures"]["$A"]["text"]) for r in res] == [
        (pos(2, 1), "2"), (pos(2, 9), "3"),
    ]


def test_output_is_deterministic(runner):
    runner.write("x/a.py", "print(1)\nprint(2)\n")
    runner.write("y/b.js", "console.log(a, a);\n")
    rules = [prule("p", "print($A)"), prule("c", "console.log($T, $T)")]
    first = runner.run(rules)
    second = runner.run(rules)
    assert first.returncode == 0
    assert first.stdout == second.stdout
    assert first.stdout.count("\n") == 3


def test_keywords_and_member_calls_are_not_bare_calls(runner):
    runner.write("a.js", "if (x) { obj.foo(1); }\nfoo(2);\n")
    res = runner.matches([prule("r", "foo($A)", ["javascript"]),
                          prule("c", "$X($Y)", ["javascript"])])
    assert [(r["rule_id"], r["match"]) for r in res] == [
        ("c", "obj.foo(1)"), ("c", "foo(2)"), ("r", "foo(2)"),
    ]


def test_js_regex_and_template_literals_not_matched(runner):
    runner.write("a.js", "const r = /foo(x)/; const t = `foo(${y})`;\n")
    res = runner.matches([prule("r", "foo($A)", ["javascript"])])
    assert res == []
