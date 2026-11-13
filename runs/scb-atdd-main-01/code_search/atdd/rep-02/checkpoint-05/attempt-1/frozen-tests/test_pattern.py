"""Acceptance tests for checkpoint 3: structure-aware `pattern` rules."""

import json
import subprocess
import sys
from pathlib import Path

PROG = Path(__file__).resolve().parents[2] / "code_search.py"


def run(root, rules, tmp_path, extra=()):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROG), str(root), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=50,
    )


def parse(proc):
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def make_tree(tmp_path, files):
    root = tmp_path / "repo"
    root.mkdir()
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
    return root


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


def prule(rule_id, pattern, langs=None):
    r = {"id": rule_id, "kind": "pattern", "pattern": pattern}
    if langs is not None:
        r["languages"] = langs
    return r


def key(r):
    return json.dumps(r, sort_keys=True)


def run_ok(tmp_path, files, rules):
    root = make_tree(tmp_path, files)
    proc = run(root, rules, tmp_path)
    assert proc.returncode == 0, proc.stderr
    return parse(proc), proc


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

SPEC_MAIN_PY = (
    "def run():\n"
    '    print("hello")\n'
    "    # print(  name  )  # comment: not code\n"
    "    print(greeting())\n"
)
SPEC_WEB_JS = 'console.log("user", "user");\nconsole.log("user", id);\n'


def test_spec_example_pattern_rules(tmp_path):
    rules = [
        prule("if-statement", "print($GREETING)", ["python"]),
        prule("log-with-same-tag", "console.log($TAG, $TAG)", ["javascript"]),
    ]
    got, _ = run_ok(tmp_path, {"main.py": SPEC_MAIN_PY, "web.js": SPEC_WEB_JS}, rules)
    # The spec sample output gives end columns that contradict its own text
    # lengths (e.g. the 14-char 'print("hello")' at col 5 "ending" at col 18).
    # End columns here are exclusive, as in the nested-call example and all
    # earlier checkpoints.
    assert got == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28,
           'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
    ]


def test_spec_example_mixed_with_exact_rule(tmp_path):
    # The spec sample lists an exact match whose location does not exist in
    # the sample file; here a real TODO: is placed so the exact rule matches.
    main = SPEC_MAIN_PY + "    # TODO: later\n"
    rules = [
        prule("if-statement", "print($GREETING)", ["python"]),
        prule("log-with-same-tag", "console.log($TAG, $TAG)", ["javascript"]),
        {"id": "exact-todo", "kind": "exact", "pattern": "TODO:"},
    ]
    got, _ = run_ok(tmp_path, {"main.py": main, "web.js": SPEC_WEB_JS}, rules)
    expected = [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28,
           'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
        {
            "rule_id": "exact-todo",
            "file": "main.py",
            "language": "python",
            "start": pos(5, 7),
            "end": pos(5, 12),
            "match": "TODO:",
        },
    ]
    assert sorted(map(key, got)) == sorted(map(key, expected))
    # Exact matches keep their previous shape: no "captures" key.
    exact = [r for r in got if r["rule_id"] == "exact-todo"]
    assert exact and all("captures" not in r for r in exact)


def test_spec_example_nested_calls_outermost_only(tmp_path):
    got, _ = run_ok(tmp_path, {"nested.py": "f(g(h(z)))\n"},
                    [prule("func-call", "$X($Y)", ["python"])])
    assert got == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
           {"$X": cap("f", rng(1, 1, 1, 2)), "$Y": cap("g(h(z))", rng(1, 3, 1, 10))}),
    ]


# --------------------------------------------------------------------------
# Matching semantics
# --------------------------------------------------------------------------

def test_comments_and_strings_not_matched_python(tmp_path):
    src = (
        "# print(a)\n"
        's = "print(b)"\n'
        "t = '''\nprint(c)\n'''\n"
        "print(d)\n"
    )
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("p", "print($X)")])
    assert got == [
        pm("p", "a.py", "python", 6, 1, 6, 9, "print(d)", {"$X": cap("d", rng(6, 7, 6, 8))}),
    ]


def test_comments_and_strings_not_matched_javascript(tmp_path):
    src = (
        "// console.log(a, a);\n"
        "/* console.log(b, b); */\n"
        "const s = 'console.log(c, c)';\n"
        "console.log(d, d);\n"
    )
    got, _ = run_ok(tmp_path, {"a.js": src}, [prule("j", "console.log($T, $T)")])
    assert got == [
        pm("j", "a.js", "javascript", 4, 1, 4, 18, "console.log(d, d)",
           {"$T": cap("d", rng(4, 13, 4, 14), rng(4, 16, 4, 17))}),
    ]


def test_repeated_metavariable_requires_same_text(tmp_path):
    src = "if x == x:\n    pass\nif x == y:\n    pass\nif foo(1) == foo(1):\n    pass\n"
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("same", "$A == $A", ["python"])])
    assert got == [
        pm("same", "a.py", "python", 1, 4, 1, 10, "x == x",
           {"$A": cap("x", rng(1, 4, 1, 5), rng(1, 9, 1, 10))}),
        pm("same", "a.py", "python", 5, 4, 5, 20, "foo(1) == foo(1)",
           {"$A": cap("foo(1)", rng(5, 4, 5, 10), rng(5, 14, 5, 20))}),
    ]


def test_same_tag_rejects_different_args(tmp_path):
    got, _ = run_ok(tmp_path, {"web.js": 'console.log("user", id);\n'},
                    [prule("t", "console.log($TAG, $TAG)", ["javascript"])])
    assert got == []


def test_metavariable_matches_single_argument_only(tmp_path):
    src = "print(a, b)\nprint()\nprint(c)\n"
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("p", "print($X)", ["python"])])
    assert got == [
        pm("p", "a.py", "python", 3, 1, 3, 9, "print(c)", {"$X": cap("c", rng(3, 7, 3, 8))}),
    ]


def test_whitespace_insensitive_match(tmp_path):
    src = 'print(   "x"   )\n'
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("p", "print($X)", ["python"])])
    assert got == [
        pm("p", "a.py", "python", 1, 1, 1, 17, 'print(   "x"   )',
           {"$X": cap('"x"', rng(1, 10, 1, 13))}),
    ]


def test_multiline_match(tmp_path):
    src = "foo(\n    alpha,\n    beta,\n)\n"
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("f", "foo($A, $B)", ["python"])])
    assert got == [
        pm("f", "a.py", "python", 1, 1, 4, 2, "foo(\n    alpha,\n    beta,\n)",
           {"$A": cap("alpha", rng(2, 5, 2, 10)), "$B": cap("beta", rng(3, 5, 3, 9))}),
    ]


def test_literal_callee_must_match(tmp_path):
    src = "print(a)\npprint(b)\nlog.print(c)\n"
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("p", "print($X)", ["python"])])
    assert [(r["start"]["line"], r["match"]) for r in got] == [(1, "print(a)")]


def test_cpp_pattern(tmp_path):
    src = (
        "#include <cstdio>\n"
        "int main() {\n"
        '  printf("%d\\n", n);\n'
        "  // printf(\"%d\", m);\n"
        "  return 0;\n"
        "}\n"
    )
    got, _ = run_ok(tmp_path, {"m.cpp": src}, [prule("pf", "printf($FMT, $V)", ["cpp"])])
    assert got == [
        pm("pf", "m.cpp", "cpp", 3, 3, 3, 20, 'printf("%d\\n", n)',
           {"$FMT": cap('"%d\\n"', rng(3, 10, 3, 16)), "$V": cap("n", rng(3, 18, 3, 19))}),
    ]


def test_language_filtering(tmp_path):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "int x = foo(1);\n"}
    got, _ = run_ok(tmp_path, files, [prule("f", "foo($X)", ["javascript"])])
    assert got == [
        pm("f", "b.js", "javascript", 1, 1, 1, 7, "foo(1)", {"$X": cap("1", rng(1, 5, 1, 6))}),
    ]


def test_default_languages_all_three(tmp_path):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "int x = foo(1);\n"}
    got, _ = run_ok(tmp_path, files, [prule("f", "foo($X)")])
    assert got == [
        pm("f", "a.py", "python", 1, 1, 1, 7, "foo(1)", {"$X": cap("1", rng(1, 5, 1, 6))}),
        pm("f", "b.js", "javascript", 1, 1, 1, 7, "foo(1)", {"$X": cap("1", rng(1, 5, 1, 6))}),
        pm("f", "c.cpp", "cpp", 1, 9, 1, 15, "foo(1)", {"$X": cap("1", rng(1, 13, 1, 14))}),
    ]


def test_double_dollar_matches_literal_dollar(tmp_path):
    src = '$("div");\njQuery("span");\n'
    got, _ = run_ok(tmp_path, {"a.js": src}, [prule("jq", "$$($SEL)", ["javascript"])])
    assert got == [
        pm("jq", "a.js", "javascript", 1, 1, 1, 9, '$("div")',
           {"$SEL": cap('"div"', rng(1, 3, 1, 8))}),
    ]


def test_optional_metavariable(tmp_path):
    src = "def f():\n    return\n\ndef g():\n    return 5\n"
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("r", "return $X?", ["python"])])
    spans = [(r["start"], r["end"], r["match"]) for r in got]
    assert spans == [
        (pos(2, 5), pos(2, 11), "return"),
        (pos(5, 5), pos(5, 13), "return 5"),
    ]


def test_unicode_columns(tmp_path):
    src = 's = "日本語"; print(s)\n'
    got, _ = run_ok(tmp_path, {"a.py": src}, [prule("p", "print($X)", ["python"])])
    assert got == [
        pm("p", "a.py", "python", 1, 12, 1, 20, "print(s)", {"$X": cap("s", rng(1, 18, 1, 19))}),
    ]


def test_encoding_option_applies_to_patterns(tmp_path):
    root = make_tree(tmp_path, {"a.py": '# é\nprint("é")\n'.encode("latin-1")})
    proc = run(root, [prule("p", "print($X)", ["python"])], tmp_path,
               extra=("--encoding", "latin-1"))
    assert proc.returncode == 0, proc.stderr
    assert parse(proc) == [
        pm("p", "a.py", "python", 2, 1, 2, 11, 'print("é")', {"$X": cap('"é"', rng(2, 7, 2, 10))}),
    ]


# --------------------------------------------------------------------------
# Normalization / ordering
# --------------------------------------------------------------------------

def test_captures_keys_sorted_lexicographically(tmp_path):
    root = make_tree(tmp_path, {"a.py": "x = b + a\n"})
    proc = run(root, [prule("add", "$Z + $A", ["python"])], tmp_path)
    assert proc.returncode == 0, proc.stderr
    got = parse(proc)
    assert got == [
        pm("add", "a.py", "python", 1, 5, 1, 10, "b + a",
           {"$A": cap("a", rng(1, 9, 1, 10)), "$Z": cap("b", rng(1, 5, 1, 6))}),
    ]
    assert list(got[0]["captures"].keys()) == ["$A", "$Z"]
    line = proc.stdout.decode("utf-8").splitlines()[0]
    assert line.index('"$A"') < line.index('"$Z"')


def test_same_start_sorted_by_end_then_rule_id(tmp_path):
    # Checkpoint 4 redefines output ordering as file, start.line, start.col, rule_id
    # (end is no longer a key before rule_id), so same-start matches sort by rule_id.
    rules = [
        prule("a-call", "$O.$M($ARG)", ["python"]),
        prule("z-attr", "$O.$M", ["python"]),
        prule("m-attr", "$P.$Q", ["python"]),
    ]
    got, _ = run_ok(tmp_path, {"a.py": "obj.meth(1)\n"}, rules)
    assert got == [
        pm("a-call", "a.py", "python", 1, 1, 1, 12, "obj.meth(1)",
           {"$ARG": cap("1", rng(1, 10, 1, 11)), "$M": cap("meth", rng(1, 5, 1, 9)),
            "$O": cap("obj", rng(1, 1, 1, 4))}),
        pm("m-attr", "a.py", "python", 1, 1, 1, 9, "obj.meth",
           {"$P": cap("obj", rng(1, 1, 1, 4)), "$Q": cap("meth", rng(1, 5, 1, 9))}),
        pm("z-attr", "a.py", "python", 1, 1, 1, 9, "obj.meth",
           {"$M": cap("meth", rng(1, 5, 1, 9)), "$O": cap("obj", rng(1, 1, 1, 4))}),
    ]


def test_ordering_by_file_then_position(tmp_path):
    files = {
        "b.py": "foo(2)\n",
        "a.py": "x = 1\nfoo(1)\n  foo(3)\n",
        "sub/c.py": "foo(4)\n",
    }
    got, _ = run_ok(tmp_path, files, [prule("f", "foo($X)", ["python"])])
    assert [(r["file"], r["start"]["line"], r["start"]["col"]) for r in got] == [
        ("a.py", 2, 1),
        ("a.py", 3, 3),
        ("b.py", 1, 1),
        ("sub/c.py", 1, 1),
    ]


def test_no_pattern_matches_empty_output(tmp_path):
    got, proc = run_ok(tmp_path, {"a.py": "x = 1\n"}, [prule("f", "foo($X)")])
    assert got == []
    assert proc.stdout == b""


def test_exact_and_regex_still_work_alongside_pattern(tmp_path):
    rules = [
        prule("f", "foo($X)", ["python"]),
        {"id": "e", "kind": "exact", "pattern": "foo"},
        {"id": "r", "kind": "regex", "pattern": "\\d"},
    ]
    got, _ = run_ok(tmp_path, {"a.py": "foo(7)\n"}, rules)
    expected = [
        pm("f", "a.py", "python", 1, 1, 1, 7, "foo(7)", {"$X": cap("7", rng(1, 5, 1, 6))}),
        {"rule_id": "e", "file": "a.py", "language": "python",
         "start": pos(1, 1), "end": pos(1, 4), "match": "foo"},
        {"rule_id": "r", "file": "a.py", "language": "python",
         "start": pos(1, 5), "end": pos(1, 6), "match": "7"},
    ]
    assert sorted(map(key, got)) == sorted(map(key, expected))
    assert got[-1]["rule_id"] == "r"
