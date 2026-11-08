"""Acceptance tests for structure-aware `kind: "pattern"` rules (checkpoint 3)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"


def run(tmp_path, files, rules, extra_args=()):
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        cwd=str(tmp_path),
        timeout=120,
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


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


def pat(rule_id, pattern, languages=None):
    r = {"id": rule_id, "kind": "pattern", "pattern": pattern}
    if languages is not None:
        r["languages"] = languages
    return r


# ---------------------------------------------------------------- spec examples

SPEC_MAIN_PY = (
    "def run():\n"
    '    print("hello")\n'
    "    # print(  name  )  # comment: not code\n"
    "    print(greeting())\n"
)
SPEC_WEB_JS = 'console.log("user", "user");\nconsole.log("user", id);\n'


def test_spec_example_pattern_rules(tmp_path):
    rules = [
        pat("if-statement", "print($GREETING)", ["python"]),
        pat("log-with-same-tag", "console.log($TAG, $TAG)", ["javascript"]),
    ]
    got = parse(run(tmp_path, {"main.py": SPEC_MAIN_PY, "web.js": SPEC_WEB_JS}, rules))
    assert got == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 18, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 22))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 27, 'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
    ]


def test_spec_example_raw_output_line(tmp_path):
    rules = [pat("log-with-same-tag", "console.log($TAG, $TAG)", ["javascript"])]
    proc = run(tmp_path, {"web.js": SPEC_WEB_JS}, rules)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    lines = proc.stdout.decode("utf-8").splitlines()
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert list(obj.keys()) == ["rule_id", "file", "language", "start", "end", "match", "captures"]
    assert list(obj["captures"]["$TAG"].keys()) == ["text", "ranges"]


def test_spec_example_nested_calls_reports_outermost(tmp_path):
    rules = [pat("func-call", "$X($Y)", ["python"])]
    got = parse(run(tmp_path, {"nested.py": "f(g(h(z)))\n"}, rules))
    assert got == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
           {"$X": cap("f", rng(1, 1, 1, 2)), "$Y": cap("g(h(z))", rng(1, 3, 1, 10))}),
    ]


def test_mixed_with_exact_rule_exact_has_no_captures(tmp_path):
    files = {"main.py": 'print("TODO: x")\n'}
    rules = [
        pat("p", "print($A)", ["python"]),
        {"id": "e", "kind": "exact", "pattern": "TODO:"},
    ]
    got = parse(run(tmp_path, files, rules))
    assert got == [
        pm("p", "main.py", "python", 1, 1, 1, 17, 'print("TODO: x")',
           {"$A": cap('"TODO: x"', rng(1, 7, 1, 17))}),
        {"rule_id": "e", "file": "main.py", "language": "python",
         "start": pos(1, 8), "end": pos(1, 13), "match": "TODO:"},
    ]


# ---------------------------------------------------------------- structure awareness

def test_python_comments_and_strings_not_matched(tmp_path):
    src = (
        "# print(a)\n"
        "s = 'print(b)'\n"
        't = """\n'
        "print(c)\n"
        '"""\n'
        "print(d)\n"
    )
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "print($X)", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 6, 1, 6, 9, "print(d)", {"$X": cap("d", rng(6, 7, 6, 8))}),
    ]


def test_js_comments_and_strings_not_matched(tmp_path):
    src = (
        "// foo(1)\n"
        "/* foo(2) */\n"
        "var s = 'foo(3)';\n"
        "var t = `foo(4)`;\n"
        "foo(5);\n"
    )
    got = parse(run(tmp_path, {"a.js": src}, [pat("p", "foo($X)", ["javascript"])]))
    assert got == [
        pm("p", "a.js", "javascript", 5, 1, 5, 7, "foo(5)", {"$X": cap("5", rng(5, 5, 5, 6))}),
    ]


def test_cpp_comments_and_strings_not_matched(tmp_path):
    src = (
        "// printf(\"a\", 1);\n"
        "/* printf(\"b\", 2); */\n"
        "const char *s = \"printf(x, y)\";\n"
        "int main() {\n"
        "  printf(\"%d\", n);\n"
        "  return 0;\n"
        "}\n"
    )
    got = parse(run(tmp_path, {"m.cpp": src}, [pat("p", "printf($FMT, $ARG)", ["cpp"])]))
    assert got == [
        pm("p", "m.cpp", "cpp", 5, 3, 5, 18, 'printf("%d", n)',
           {"$ARG": cap("n", rng(5, 16, 5, 17)), "$FMT": cap('"%d"', rng(5, 10, 5, 14))}),
    ]


def test_whitespace_insensitive_and_match_is_source_text(tmp_path):
    src = "print(  name  )\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "print($X)", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 1, 1, 1, 16, "print(  name  )", {"$X": cap("name", rng(1, 9, 1, 13))}),
    ]


def test_multiline_match(tmp_path):
    src = "foo(\n    a +\n    b\n)\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "foo($X)", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 1, 1, 4, 2, src[:-1], {"$X": cap("a +\n    b", rng(2, 5, 3, 6))}),
    ]


def test_metavariable_matches_single_argument_only(tmp_path):
    src = "foo(a, b)\nfoo()\nfoo(c)\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "foo($X)", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 3, 1, 3, 7, "foo(c)", {"$X": cap("c", rng(3, 5, 3, 6))}),
    ]


def test_literal_parts_must_match(tmp_path):
    src = "bar(1)\nfoo(1)\nfoox(1)\n"
    got = parse(run(tmp_path, {"a.js": src}, [pat("p", "foo($X)", ["javascript"])]))
    assert [(r["start"]["line"], r["match"]) for r in got] == [(2, "foo(1)")]


def test_call_inside_larger_expression(tmp_path):
    src = "x = foo(1) + 2\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "foo($A)", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 1, 5, 1, 11, "foo(1)", {"$A": cap("1", rng(1, 9, 1, 10))}),
    ]


def test_python_assignment_pattern(tmp_path):
    src = "a = b + 1\nc == d\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "$L = $R", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 1, 1, 1, 10, "a = b + 1",
           {"$L": cap("a", rng(1, 1, 1, 2)), "$R": cap("b + 1", rng(1, 5, 1, 10))}),
    ]


def test_python_return_statement_pattern(tmp_path):
    src = "def f():\n    return None\n\ndef g():\n    return x\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "return None", ["python"])]))
    assert [(r["start"], r["end"], r["match"], r["captures"]) for r in got] == [
        (pos(2, 5), pos(2, 16), "return None", {}),
    ]


# ---------------------------------------------------------------- metavariable binding

def test_repeated_metavariable_requires_same_text(tmp_path):
    src = "a.b == a.b\na == b\nx == x\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "$X == $X", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 1, 1, 1, 11, "a.b == a.b",
           {"$X": cap("a.b", rng(1, 1, 1, 4), rng(1, 8, 1, 11))}),
        pm("p", "a.py", "python", 3, 1, 3, 7, "x == x",
           {"$X": cap("x", rng(3, 1, 3, 2), rng(3, 6, 3, 7))}),
    ]


def test_captures_keys_sorted_lexicographically(tmp_path):
    src = "foo(1, 2)\n"
    rules = [pat("p", "foo($Z, $A)", ["javascript"])]
    proc = run(tmp_path, {"a.js": src}, rules)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    line = proc.stdout.decode("utf-8").splitlines()[0]
    obj = json.loads(line)
    assert list(obj["captures"].keys()) == ["$A", "$Z"]
    assert obj["captures"] == {"$A": cap("2", rng(1, 8, 1, 9)), "$Z": cap("1", rng(1, 5, 1, 6))}


def test_dollar_dollar_matches_literal_dollar_js(tmp_path):
    src = "$.ajax(url);\njQuery.ajax(url2);\n"
    got = parse(run(tmp_path, {"a.js": src}, [pat("p", "$$.ajax($U)", ["javascript"])]))
    assert got == [
        pm("p", "a.js", "javascript", 1, 1, 1, 12, "$.ajax(url)", {"$U": cap("url", rng(1, 8, 1, 11))}),
    ]


def test_optional_metavariable_matches_when_absent_and_present(tmp_path):
    src = "foo()\nbar()\nfoo(1)\n"
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "foo($X?)", ["python"])]))
    assert [(r["start"], r["end"], r["match"]) for r in got] == [
        (pos(1, 1), pos(1, 6), "foo()"),
        (pos(3, 1), pos(3, 7), "foo(1)"),
    ]
    assert got[0]["captures"] == {}


def test_unicode_columns_in_captures(tmp_path):
    src = 's = "é"; print("ü")\n'
    got = parse(run(tmp_path, {"a.py": src}, [pat("p", "print($X)", ["python"])]))
    assert got == [
        pm("p", "a.py", "python", 1, 10, 1, 20, 'print("ü")', {"$X": cap('"ü"', rng(1, 16, 1, 19))}),
    ]


# ---------------------------------------------------------------- languages & ordering

def test_pattern_language_filter(tmp_path):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "int x = foo(1);\n"}
    got = parse(run(tmp_path, files, [pat("p", "foo($X)", ["javascript"])]))
    assert [r["file"] for r in got] == ["b.js"]


def test_pattern_default_languages_all_three(tmp_path):
    files = {"a.py": "foo(1)\n", "b.js": "foo(1);\n", "c.cpp": "int x = foo(1);\n"}
    got = parse(run(tmp_path, files, [pat("p", "foo($X)")]))
    assert got == [
        pm("p", "a.py", "python", 1, 1, 1, 7, "foo(1)", {"$X": cap("1", rng(1, 5, 1, 6))}),
        pm("p", "b.js", "javascript", 1, 1, 1, 7, "foo(1)", {"$X": cap("1", rng(1, 5, 1, 6))}),
        pm("p", "c.cpp", "cpp", 1, 9, 1, 15, "foo(1)", {"$X": cap("1", rng(1, 13, 1, 14))}),
    ]


def test_same_start_sorted_by_end_then_rule_id(tmp_path):
    src = "g(1)(2)\n"
    rules = [
        pat("a-long", "$F(1)(2)", ["python"]),
        pat("z-short", "$F(1)", ["python"]),
        pat("b-long", "$G(1)(2)", ["python"]),
    ]
    got = parse(run(tmp_path, {"a.py": src}, rules))
    assert [(r["rule_id"], r["start"], r["end"]) for r in got] == [
        ("z-short", pos(1, 1), pos(1, 5)),
        ("a-long", pos(1, 1), pos(1, 8)),
        ("b-long", pos(1, 1), pos(1, 8)),
    ]


def test_multiple_matches_ordered_by_position(tmp_path):
    src = "foo(1); foo(2);\nfoo(3);\n"
    got = parse(run(tmp_path, {"x.js": src}, [pat("p", "foo($N)", ["javascript"])]))
    assert [(r["start"], r["captures"]["$N"]["text"]) for r in got] == [
        (pos(1, 1), "1"),
        (pos(1, 9), "2"),
        (pos(2, 1), "3"),
    ]
