"""Acceptance tests for structure-aware `kind: "pattern"` rules (checkpoint 3)."""
import json

from conftest import parse_jsonl


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def ok(proc):
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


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


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

SPEC_RULES = [
    {"id": "if-statement", "kind": "pattern", "pattern": "print($GREETING)", "languages": ["python"]},
    {"id": "log-with-same-tag", "kind": "pattern", "pattern": "console.log($TAG, $TAG)",
     "languages": ["javascript"]},
    {"id": "exact-todo", "kind": "exact", "pattern": "TODO:"},
]

SPEC_FILES = {
    "main.py": 'def run():\n    print("hello")\n    # print(  name  )  # comment: not code\n'
               "    print(greeting())\n",
    "web.js": 'console.log("user", "user");\nconsole.log("user", id);\n',
}


def test_spec_example(runner):
    # The spec's main.py contains no "TODO:" literally; add one in a comment to
    # also exercise the exact rule next to the pattern rules.
    files = dict(SPEC_FILES)
    files["main.py"] = files["main.py"].replace("# print(  name  )", "# TODO: print(  name  )")
    got = ok(runner.search(files, SPEC_RULES))
    assert got == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": {"text": '"hello"', "ranges": [rng(2, 11, 2, 18)]}}),
        {"rule_id": "exact-todo", "file": "main.py", "language": "python",
         "start": pos(3, 7), "end": pos(3, 12), "match": "TODO:"},
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": {"text": "greeting()", "ranges": [rng(4, 11, 4, 21)]}}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28, 'console.log("user", "user")',
           {"$TAG": {"text": '"user"', "ranges": [rng(1, 13, 1, 19), rng(1, 21, 1, 27)]}}),
    ]


def test_spec_example_pattern_matches_verbatim(runner):
    """Checks the spec example's pattern matches without depending on exact end columns."""
    got = ok(runner.search(SPEC_FILES, SPEC_RULES))
    summary = [(o["rule_id"], o["file"], o["start"]["line"], o["start"]["col"], o["match"]) for o in got]
    assert summary == [
        ("if-statement", "main.py", 2, 5, 'print("hello")'),
        ("if-statement", "main.py", 4, 5, "print(greeting())"),
        ("log-with-same-tag", "web.js", 1, 1, 'console.log("user", "user")'),
    ]
    assert got[0]["captures"]["$GREETING"]["text"] == '"hello"'
    assert got[0]["captures"]["$GREETING"]["ranges"][0]["start"] == pos(2, 11)
    assert got[1]["captures"]["$GREETING"]["text"] == "greeting()"
    assert got[1]["captures"]["$GREETING"]["ranges"][0]["start"] == pos(4, 11)
    tag = got[2]["captures"]["$TAG"]
    assert tag["text"] == '"user"'
    assert [r["start"] for r in tag["ranges"]] == [pos(1, 13), pos(1, 21)]


def test_nested_call_example_reports_outermost_match(runner):
    rules = [{"id": "func-call", "kind": "pattern", "pattern": "$X($Y)", "languages": ["python"]}]
    got = ok(runner.search({"nested.py": "f(g(h(z)))\n"}, rules))
    assert got == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))", {
            "$X": {"text": "f", "ranges": [rng(1, 1, 1, 2)]},
            "$Y": {"text": "g(h(z))", "ranges": [rng(1, 3, 1, 10)]},
        }),
    ]


# --------------------------------------------------------------------------
# Structural semantics
# --------------------------------------------------------------------------

def test_comments_and_strings_are_not_code(runner):
    src = (
        "# print(a)\n"
        "s = 'print(b)'\n"
        't = """\nprint(c)\n"""\n'
        "print(d)\n"
    )
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert [(o["start"], o["match"]) for o in got] == [(pos(6, 1), "print(d)")]


def test_whitespace_and_newlines_are_insignificant(runner):
    src = "print(  name  )\nprint(\n    other\n)\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert got == [
        pm("p", "x.py", "python", 1, 1, 1, 16, "print(  name  )",
           {"$X": {"text": "name", "ranges": [rng(1, 9, 1, 13)]}}),
        pm("p", "x.py", "python", 2, 1, 4, 2, "print(\n    other\n)",
           {"$X": {"text": "other", "ranges": [rng(3, 5, 3, 10)]}}),
    ]


def test_repeated_metavariable_must_bind_same_text(runner):
    src = "foo(a, a)\nfoo(a, b)\nfoo(x + 1, x + 1)\n"
    rules = [{"id": "same", "kind": "pattern", "pattern": "foo($A, $A)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert [o["match"] for o in got] == ["foo(a, a)", "foo(x + 1, x + 1)"]
    assert got[1]["captures"] == {
        "$A": {"text": "x + 1", "ranges": [rng(3, 5, 3, 10), rng(3, 12, 3, 17)]}
    }


def test_argument_count_must_match(runner):
    src = "foo()\nfoo(1)\nfoo(1, 2)\n"
    rules = [{"id": "one", "kind": "pattern", "pattern": "foo($A)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert [o["match"] for o in got] == ["foo(1)"]


def test_literal_parts_of_pattern_must_match(runner):
    src = "print(1)\npprint(2)\nlog(3)\nobj.print(4)\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert [o["match"] for o in got] == ["print(1)"]


def test_pattern_without_metavariables_has_empty_captures(runner):
    src = "x = compute(1)\ny = compute(2)\n"
    rules = [{"id": "c", "kind": "pattern", "pattern": "compute(1)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert got == [pm("c", "x.py", "python", 1, 5, 1, 15, "compute(1)", {})]


def test_metavariable_matches_whole_expression_not_fragment(runner):
    src = "foo(a.b(c))\n"
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($X)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert len(got) == 1
    assert got[0]["captures"]["$X"]["text"] == "a.b(c)"


def test_assignment_pattern_python(runner):
    src = "x = 1\nif True:\n    total = a + b\n"
    rules = [{"id": "asg", "kind": "pattern", "pattern": "$LHS = $RHS", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert [(o["start"], o["match"]) for o in got] == [(pos(1, 1), "x = 1"), (pos(3, 5), "total = a + b")]
    assert got[1]["captures"] == {
        "$LHS": {"text": "total", "ranges": [rng(3, 5, 3, 10)]},
        "$RHS": {"text": "a + b", "ranges": [rng(3, 13, 3, 18)]},
    }


# --------------------------------------------------------------------------
# Multiple languages
# --------------------------------------------------------------------------

def test_javascript_pattern_ignores_comments_and_strings(runner):
    src = (
        "// console.log(a, a);\n"
        "/* console.log(b, b); */\n"
        "const s = \"console.log(c, c)\";\n"
        "console.log(d, d);\n"
    )
    rules = [{"id": "j", "kind": "pattern", "pattern": "console.log($T, $T)", "languages": ["javascript"]}]
    got = ok(runner.search({"w.js": src}, rules))
    assert got == [
        pm("j", "w.js", "javascript", 4, 1, 4, 18, "console.log(d, d)",
           {"$T": {"text": "d", "ranges": [rng(4, 13, 4, 14), rng(4, 16, 4, 17)]}}),
    ]


def test_cpp_pattern(runner):
    src = (
        "#include <cstdlib>\n"
        "int main() {\n"
        "    // free(p);\n"
        "    char *p = (char *)malloc(10);\n"
        "    free(p);\n"
        "    return 0;\n"
        "}\n"
    )
    rules = [{"id": "free", "kind": "pattern", "pattern": "free($PTR)", "languages": ["cpp"]}]
    got = ok(runner.search({"m.cpp": src}, rules))
    assert got == [
        pm("free", "m.cpp", "cpp", 5, 5, 5, 12, "free(p)",
           {"$PTR": {"text": "p", "ranges": [rng(5, 10, 5, 11)]}}),
    ]


def test_pattern_rule_languages_filter(runner):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "void f() { foo(1); }\n"}
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($X)", "languages": ["javascript"]}]
    got = ok(runner.search(files, rules))
    assert [(o["file"], o["language"]) for o in got] == [("b.js", "javascript")]


def test_pattern_rule_default_applies_to_all_languages(runner):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "void f() { foo(1); }\n"}
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($X)"}]
    got = ok(runner.search(files, rules))
    assert [(o["file"], o["language"], o["match"]) for o in got] == [
        ("a.py", "python", "foo(1)"),
        ("b.js", "javascript", "foo(1)"),
        ("c.cpp", "cpp", "foo(1)"),
    ]
    for o in got:
        assert o["captures"]["$X"]["text"] == "1"


# --------------------------------------------------------------------------
# Special metavariable syntax
# --------------------------------------------------------------------------

def test_double_dollar_matches_literal_dollar(runner):
    src = '$("a");\njQuery("b");\n'
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($SEL)", "languages": ["javascript"]}]
    got = ok(runner.search({"w.js": src}, rules))
    assert got == [
        pm("jq", "w.js", "javascript", 1, 1, 1, 7, '$("a")',
           {"$SEL": {"text": '"a"', "ranges": [rng(1, 3, 1, 6)]}}),
    ]


def test_optional_metavariable_matches_when_absent_or_present(runner):
    src = "foo()\nfoo(1)\nbar()\n"
    rules = [{"id": "o", "kind": "pattern", "pattern": "foo($A?)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert [(o["start"], o["match"]) for o in got] == [(pos(1, 1), "foo()"), (pos(2, 1), "foo(1)")]
    present = got[1]["captures"]
    assert len(present) == 1
    (only,) = present.values()
    assert only == {"text": "1", "ranges": [rng(2, 5, 2, 6)]}


# --------------------------------------------------------------------------
# Output format and ordering
# --------------------------------------------------------------------------

def test_captures_keys_serialized_lexicographically(runner):
    src = "pair(1, 2)\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "pair($ZED, $ALPHA)", "languages": ["python"]}]
    proc = runner.search({"x.py": src}, rules)
    assert proc.returncode == 0, proc.stderr
    line = proc.stdout.splitlines()[0]
    obj = json.loads(line)
    assert list(obj["captures"].keys()) == ["$ALPHA", "$ZED"]
    assert line.index('"$ALPHA"') < line.index('"$ZED"')
    assert obj["captures"]["$ALPHA"]["text"] == "2"
    assert obj["captures"]["$ZED"]["text"] == "1"


def test_pattern_output_has_exactly_specified_keys(runner):
    rules = [
        {"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]},
        {"id": "e", "kind": "exact", "pattern": "print"},
    ]
    got = ok(runner.search({"x.py": "print(1)\n"}, rules))
    assert len(got) == 2
    by_kind = {o["rule_id"]: o for o in got}
    assert set(by_kind["p"]) == {"rule_id", "file", "language", "start", "end", "match", "captures"}
    assert set(by_kind["p"]["captures"]["$X"]) == {"text", "ranges"}
    assert set(by_kind["e"]) == {"rule_id", "file", "language", "start", "end", "match"}


def test_same_start_sorted_by_end_then_rule_id(runner):
    src = "a.b()\n"
    rules = [
        {"id": "a-call", "kind": "pattern", "pattern": "$F()", "languages": ["python"]},
        {"id": "z-attr", "kind": "pattern", "pattern": "$O.$M", "languages": ["python"]},
        {"id": "m-call", "kind": "pattern", "pattern": "$F()", "languages": ["python"]},
    ]
    got = ok(runner.search({"x.py": src}, rules))
    assert [(o["rule_id"], o["end"]) for o in got] == [
        ("z-attr", pos(1, 4)),
        ("a-call", pos(1, 6)),
        ("m-call", pos(1, 6)),
    ]


def test_unicode_columns_in_pattern_matches(runner):
    src = 'x = "é"; print("café")\n'
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($S)", "languages": ["python"]}]
    got = ok(runner.search({"x.py": src}, rules))
    assert got == [
        pm("p", "x.py", "python", 1, 10, 1, 23, 'print("café")',
           {"$S": {"text": '"café"', "ranges": [rng(1, 16, 1, 22)]}}),
    ]


def test_pattern_and_exact_rules_interleave_by_position(runner):
    src = "foo(1)\nbar = 2\nfoo(3)\n"
    rules = [
        {"id": "call", "kind": "pattern", "pattern": "foo($N)", "languages": ["python"]},
        {"id": "bar", "kind": "exact", "pattern": "bar"},
    ]
    got = ok(runner.search({"x.py": src}, rules))
    assert [(o["rule_id"], o["start"]["line"]) for o in got] == [("call", 1), ("bar", 2), ("call", 3)]
