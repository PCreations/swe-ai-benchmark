"""Acceptance tests for checkpoint 3: structure-aware `pattern` rules with metavariables."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def write(base, rel, content, encoding="utf-8"):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content.encode(encoding) if isinstance(content, str) else content)
    return p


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


def search(tmp_path, files, rules, extra_args=()):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    for rel, content in files.items():
        write(repo, rel, content)
    return parse(run(repo, rules, tmp_path, extra_args))


# ---------------------------------------------------------------- spec examples

SPEC_MAIN = (
    "def run():\n"
    '    print("hello")\n'
    "    # print(  name  )  # comment: not code\n"
    "    print(greeting())\n"
)
SPEC_WEB = 'console.log("user", "user");\nconsole.log("user", id);\n'


def test_spec_example_pattern_rules(tmp_path):
    # NOTE: the spec's example output contains off-by-one typos (end col 18 for the
    # 14-char `print("hello")` at col 5, end 27 for the 27-char console.log call at col 1,
    # and end 22 for the 10-char `greeting()` at col 11). Expected values below use the
    # exclusive-end convention used consistently by every other example and test.
    rules = [
        {"id": "if-statement", "kind": "pattern", "pattern": "print($GREETING)", "languages": ["python"]},
        {"id": "log-with-same-tag", "kind": "pattern", "pattern": "console.log($TAG, $TAG)",
         "languages": ["javascript"]},
    ]
    got = search(tmp_path, {"main.py": SPEC_MAIN, "web.js": SPEC_WEB}, rules)
    assert got == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28, 'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
    ]


def test_spec_example_mixed_with_exact_rule(tmp_path):
    main = SPEC_MAIN + "    # TODO: later\n"
    rules = [
        {"id": "if-statement", "kind": "pattern", "pattern": "print($GREETING)", "languages": ["python"]},
        {"id": "log-with-same-tag", "kind": "pattern", "pattern": "console.log($TAG, $TAG)",
         "languages": ["javascript"]},
        {"id": "exact-todo", "kind": "exact", "pattern": "TODO:"},
    ]
    got = search(tmp_path, {"main.py": main, "web.js": SPEC_WEB}, rules)
    exact = [r for r in got if r["rule_id"] == "exact-todo"]
    assert exact == [{
        "rule_id": "exact-todo", "file": "main.py", "language": "python",
        "start": pos(5, 7), "end": pos(5, 12), "match": "TODO:",
    }]
    assert "captures" not in exact[0]
    patterns = sorted((r["rule_id"], r["file"], r["start"]["line"]) for r in got if r["rule_id"] != "exact-todo")
    assert patterns == [
        ("if-statement", "main.py", 2),
        ("if-statement", "main.py", 4),
        ("log-with-same-tag", "web.js", 1),
    ]


def test_spec_example_nested_reports_outermost(tmp_path):
    rules = [{"id": "func-call", "kind": "pattern", "pattern": "$X($Y)", "languages": ["python"]}]
    got = search(tmp_path, {"nested.py": "f(g(h(z)))\n"}, rules)
    assert got == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
           {"$X": cap("f", rng(1, 1, 1, 2)), "$Y": cap("g(h(z))", rng(1, 3, 1, 10))}),
    ]


# ---------------------------------------------------------------- matching semantics

def test_pattern_ignores_comments_and_strings_python(tmp_path):
    src = (
        "# print(a)\n"
        's = "print(b)"\n'
        "t = '''\nprint(c)\n'''\n"
        "print(d)\n"
    )
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert got == [pm("p", "a.py", "python", 6, 1, 6, 9, "print(d)", {"$A": cap("d", rng(6, 7, 6, 8))})]


def test_pattern_ignores_comments_and_strings_javascript(tmp_path):
    src = (
        "// foo(1)\n"
        "/* foo(2) */\n"
        'var s = "foo(3)";\n'
        "var t = `foo(4)`;\n"
        "foo(5);\n"
    )
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($N)", "languages": ["javascript"]}]
    got = search(tmp_path, {"a.js": src}, rules)
    assert got == [pm("f", "a.js", "javascript", 5, 1, 5, 7, "foo(5)", {"$N": cap("5", rng(5, 5, 5, 6))})]


def test_pattern_is_whitespace_insensitive_and_spans_lines(tmp_path):
    src = "print(  x  )\nprint(\n    y\n)\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert got == [
        pm("p", "a.py", "python", 1, 1, 1, 13, "print(  x  )", {"$A": cap("x", rng(1, 9, 1, 10))}),
        pm("p", "a.py", "python", 2, 1, 4, 2, "print(\n    y\n)", {"$A": cap("y", rng(3, 5, 3, 6))}),
    ]


def test_metavariable_does_not_match_wrong_arity(tmp_path):
    src = "print()\nprint(a, b)\nprint(c)\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert [r["match"] for r in got] == ["print(c)"]


def test_repeated_metavariable_must_match_same_text(tmp_path):
    src = "x = a + a\ny = a + b\nz = foo() + foo()\n"
    rules = [{"id": "dbl", "kind": "pattern", "pattern": "$E + $E", "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert got == [
        pm("dbl", "a.py", "python", 1, 5, 1, 10, "a + a",
           {"$E": cap("a", rng(1, 5, 1, 6), rng(1, 9, 1, 10))}),
        pm("dbl", "a.py", "python", 3, 5, 3, 18, "foo() + foo()",
           {"$E": cap("foo()", rng(3, 5, 3, 10), rng(3, 13, 3, 18))}),
    ]


def test_spec_js_repeated_tag_non_matching_line(tmp_path):
    rules = [{"id": "t", "kind": "pattern", "pattern": "console.log($TAG, $TAG)"}]
    got = search(tmp_path, {"web.js": 'console.log("user", id);\nconsole.log(id, id);\n'}, rules)
    assert got == [
        pm("t", "web.js", "javascript", 2, 1, 2, 20, "console.log(id, id)",
           {"$TAG": cap("id", rng(2, 13, 2, 15), rng(2, 17, 2, 19))}),
    ]


def test_multiple_metavariables_and_captures_key_order(tmp_path):
    src = "total = compute(a, b)\n"
    rules = [{"id": "asg", "kind": "pattern", "pattern": "$Z = $F($B, $A)", "languages": ["python"]}]
    repo = tmp_path / "repo"
    write(repo, "a.py", src)
    proc = run(repo, rules, tmp_path)
    got = parse(proc)
    assert got == [
        pm("asg", "a.py", "python", 1, 1, 1, 22, "total = compute(a, b)", {
            "$A": cap("b", rng(1, 20, 1, 21)),
            "$B": cap("a", rng(1, 17, 1, 18)),
            "$F": cap("compute", rng(1, 9, 1, 16)),
            "$Z": cap("total", rng(1, 1, 1, 6)),
        }),
    ]
    line = proc.stdout.decode("utf-8").splitlines()[0]
    keys = list(json.loads(line, object_pairs_hook=lambda pairs: pairs)[-1][1])
    assert [k for k, _ in keys] == ["$A", "$B", "$F", "$Z"]


def test_pattern_without_metavariables_has_empty_captures(tmp_path):
    src = 'print("hi")\nprint("ho")\n'
    rules = [{"id": "lit", "kind": "pattern", "pattern": 'print("hi")', "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert got == [pm("lit", "a.py", "python", 1, 1, 1, 12, 'print("hi")', {})]


def test_metavariable_captures_complex_expression(tmp_path):
    src = "result = x * (y + 2)\n"
    rules = [{"id": "asg", "kind": "pattern", "pattern": "$L = $R", "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert got == [
        pm("asg", "a.py", "python", 1, 1, 1, 21, "result = x * (y + 2)", {
            "$L": cap("result", rng(1, 1, 1, 7)),
            "$R": cap("x * (y + 2)", rng(1, 10, 1, 21)),
        }),
    ]


def test_method_call_pattern_javascript(tmp_path):
    src = "obj.send(msg);\nother.send(x);\nobj.recv(y);\n"
    rules = [{"id": "send", "kind": "pattern", "pattern": "$O.send($M)", "languages": ["javascript"]}]
    got = search(tmp_path, {"a.js": src}, rules)
    assert got == [
        pm("send", "a.js", "javascript", 1, 1, 1, 14, "obj.send(msg)",
           {"$M": cap("msg", rng(1, 10, 1, 13)), "$O": cap("obj", rng(1, 1, 1, 4))}),
        pm("send", "a.js", "javascript", 2, 1, 2, 14, "other.send(x)",
           {"$M": cap("x", rng(2, 12, 2, 13)), "$O": cap("other", rng(2, 1, 2, 6))}),
    ]


def test_cpp_pattern(tmp_path):
    src = (
        "#include <cstdio>\n"
        "int main() {\n"
        "  // printf(\"a\", 1);\n"
        "  printf(\"%d\\n\", count);\n"
        "  printf(\"x\");\n"
        "  return 0;\n"
        "}\n"
    )
    rules = [{"id": "pf", "kind": "pattern", "pattern": "printf($FMT, $ARG)", "languages": ["cpp"]}]
    got = search(tmp_path, {"main.cpp": src}, rules)
    assert got == [
        pm("pf", "main.cpp", "cpp", 4, 3, 4, 24, 'printf("%d\\n", count)', {
            "$ARG": cap("count", rng(4, 18, 4, 23)),
            "$FMT": cap('"%d\\n"', rng(4, 10, 4, 16)),
        }),
    ]


def test_pattern_respects_languages(tmp_path):
    files = {"a.py": "foo(1)\n", "b.js": "foo(2);\n", "c.cpp": "void f() { foo(3); }\n"}
    rules = [{"id": "foo", "kind": "pattern", "pattern": "foo($X)", "languages": ["javascript"]}]
    got = search(tmp_path, files, rules)
    assert [(r["file"], r["match"]) for r in got] == [("b.js", "foo(2)")]


def test_pattern_default_languages_all_three(tmp_path):
    files = {"a.py": "foo(1)\n", "b.js": "foo(2);\n", "c.cpp": "void f() { foo(3); }\n"}
    rules = [{"id": "foo", "kind": "pattern", "pattern": "foo($X)"}]
    got = search(tmp_path, files, rules)
    assert got == [
        pm("foo", "a.py", "python", 1, 1, 1, 7, "foo(1)", {"$X": cap("1", rng(1, 5, 1, 6))}),
        pm("foo", "b.js", "javascript", 1, 1, 1, 7, "foo(2)", {"$X": cap("2", rng(1, 5, 1, 6))}),
        pm("foo", "c.cpp", "cpp", 1, 12, 1, 18, "foo(3)", {"$X": cap("3", rng(1, 16, 1, 17))}),
    ]


def test_unicode_columns_in_pattern_matches(tmp_path):
    src = 'é = 1; print("héllo")\n'
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($S)", "languages": ["python"]}]
    got = search(tmp_path, {"u.py": src}, rules)
    assert got == [
        pm("p", "u.py", "python", 1, 8, 1, 22, 'print("héllo")', {"$S": cap('"héllo"', rng(1, 14, 1, 21))}),
    ]


def test_optional_metavariable(tmp_path):
    src = "f()\nf(x)\nf(x, y)\n"
    rules = [{"id": "opt", "kind": "pattern", "pattern": "f($A?)", "languages": ["python"]}]
    got = search(tmp_path, {"a.py": src}, rules)
    assert len(got) == 2
    assert got[0]["match"] == "f()"
    assert got[0]["start"] == pos(1, 1) and got[0]["end"] == pos(1, 4)
    assert "$A" not in got[0]["captures"]
    assert got[1]["match"] == "f(x)"
    assert got[1]["start"] == pos(2, 1) and got[1]["end"] == pos(2, 5)
    captured = list(got[1]["captures"].values())
    assert captured == [cap("x", rng(2, 3, 2, 4))]


def test_double_dollar_matches_literal_dollar(tmp_path):
    src = '$("#id");\njq("#id");\n'
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($SEL)", "languages": ["javascript"]}]
    got = search(tmp_path, {"a.js": src}, rules)
    assert got == [
        pm("jq", "a.js", "javascript", 1, 1, 1, 9, '$("#id")', {"$SEL": cap('"#id"', rng(1, 3, 1, 8))}),
    ]


# ---------------------------------------------------------------- ordering

def test_same_start_sorted_by_end_then_rule_id(tmp_path):
    src = "f(a)(b)\n"
    rules = [
        {"id": "z-short", "kind": "pattern", "pattern": "$F(a)", "languages": ["python"]},
        {"id": "a-long", "kind": "pattern", "pattern": "$G(b)", "languages": ["python"]},
        {"id": "m-short", "kind": "pattern", "pattern": "f($H)", "languages": ["python"]},
    ]
    got = search(tmp_path, {"a.py": src}, rules)
    assert [(r["rule_id"], r["start"], r["end"]) for r in got] == [
        ("m-short", pos(1, 1), pos(1, 5)),
        ("z-short", pos(1, 1), pos(1, 5)),
        ("a-long", pos(1, 1), pos(1, 8)),
    ]


def test_matches_ordered_by_file_then_position(tmp_path):
    files = {
        "b.py": "g(1)\nfoo(2)\n",
        "a.py": "x = 1\nfoo(3); foo(4)\n",
    }
    rules = [{"id": "foo", "kind": "pattern", "pattern": "foo($X)", "languages": ["python"]}]
    got = search(tmp_path, files, rules)
    assert [(r["file"], r["start"]["line"], r["start"]["col"], r["match"]) for r in got] == [
        ("a.py", 2, 1, "foo(3)"),
        ("a.py", 2, 9, "foo(4)"),
        ("b.py", 2, 1, "foo(2)"),
    ]


def test_pattern_output_has_exactly_required_keys(tmp_path):
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)"}]
    got = search(tmp_path, {"a.py": "print(1)\n"}, rules)
    assert len(got) == 1
    assert set(got[0]) == {"rule_id", "file", "language", "start", "end", "match", "captures"}
    assert set(got[0]["captures"]["$A"]) == {"text", "ranges"}


def test_existing_exact_and_regex_rules_still_work_alongside_pattern(tmp_path):
    rules = [
        {"id": "ex", "kind": "exact", "pattern": "foo"},
        {"id": "rx", "kind": "regex", "pattern": "b[a-z]r"},
        {"id": "pt", "kind": "pattern", "pattern": "foo($X)", "languages": ["python"]},
    ]
    got = search(tmp_path, {"a.py": "# foo\nfoo(bar)\n"}, rules)
    by_rule = {}
    for r in got:
        by_rule.setdefault(r["rule_id"], []).append(r)
    assert [(r["start"], r["end"]) for r in by_rule["ex"]] == [(pos(1, 3), pos(1, 6)), (pos(2, 1), pos(2, 4))]
    assert [(r["start"], r["end"]) for r in by_rule["rx"]] == [(pos(2, 5), pos(2, 8))]
    assert by_rule["pt"] == [
        pm("pt", "a.py", "python", 2, 1, 2, 9, "foo(bar)", {"$X": cap("bar", rng(2, 5, 2, 8))}),
    ]
    for r in by_rule["ex"] + by_rule["rx"]:
        assert "captures" not in r
