"""Acceptance tests for checkpoint 3: structure-aware `pattern` rules with metavariables."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file)],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def lines_of(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    return out[:-1].split("\n")


def parse(proc):
    return [json.loads(line) for line in lines_of(proc)]


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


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


def only(results, rule_id):
    return [r for r in results if r["rule_id"] == rule_id]


# ---------------------------------------------------------------- spec examples
# Note: the specification's first example lists a few end columns that are
# inconsistent with its own capture ranges and with the nested example (all
# other positions use an exclusive, 1-based end column). The expectations below
# use the consistent exclusive-end convention.

SPEC_MAIN_PY = (
    "def run():\n"
    '    print("hello")\n'
    "    # print(  name  )  # comment: not code\n"
    "    print(greeting())\n"
)
SPEC_WEB_JS = 'console.log("user", "user");\nconsole.log("user", id);\n'
SPEC_RULES = [
    {"id": "if-statement", "kind": "pattern", "pattern": "print($GREETING)", "languages": ["python"]},
    {"id": "log-with-same-tag", "kind": "pattern", "pattern": "console.log($TAG, $TAG)", "languages": ["javascript"]},
]


def test_spec_example_pattern_matches(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN_PY)
    write(repo / "web.js", SPEC_WEB_JS)
    results = parse(run(repo, SPEC_RULES, tmp_path))
    assert results == [
        pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
           {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
        pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
           {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
        pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28, 'console.log("user", "user")',
           {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
    ]


def test_spec_example_exact_serialization(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN_PY)
    write(repo / "web.js", SPEC_WEB_JS)
    lines = lines_of(run(repo, SPEC_RULES, tmp_path))
    assert len(lines) == 3
    assert json.loads(lines[2]) == {
        "rule_id": "log-with-same-tag", "file": "web.js", "language": "javascript",
        "start": pos(1, 1), "end": pos(1, 28), "match": 'console.log("user", "user")',
        "captures": {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))},
    }
    # key order of the top-level object follows the documented schema
    obj = json.loads(lines[0])
    assert list(obj.keys()) == ["rule_id", "file", "language", "start", "end", "match", "captures"]


def test_spec_nested_expressions(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "nested.py", "f(g(h(z)))\n")
    rules = [{"id": "func-call", "kind": "pattern", "pattern": "$X($Y)", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))",
           {"$X": cap("f", rng(1, 1, 1, 2)), "$Y": cap("g(h(z))", rng(1, 3, 1, 10))}),
    ]


# ---------------------------------------------------------------- mixing with other kinds

def test_pattern_and_exact_rules_together(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# TODO: x\nprint(1)\n")
    rules = [
        {"id": "todo", "kind": "exact", "pattern": "TODO:"},
        {"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        {"rule_id": "todo", "file": "a.py", "language": "python",
         "start": pos(1, 3), "end": pos(1, 8), "match": "TODO:"},
        pm("p", "a.py", "python", 2, 1, 2, 9, "print(1)", {"$A": cap("1", rng(2, 7, 2, 8))}),
    ]


# ---------------------------------------------------------------- structural semantics

def test_no_match_in_comments_or_strings(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", '# print(x)\ns = "print(y)"\n')
    write(repo / "b.js", '// foo(x)\n/* foo(y) */\nconst s = "foo(z)";\n')
    write(repo / "c.cpp", '// foo(x)\n/* foo(y) */\nconst char* s = "foo(z)";\n')
    rules = [
        {"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"]},
        {"id": "f", "kind": "pattern", "pattern": "foo($A)", "languages": ["javascript", "cpp"]},
    ]
    assert parse(run(repo, rules, tmp_path)) == []


def test_identifier_must_match_whole_name(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "pprint(x)\nprinter(y)\nprint(z)\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($A)", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("p", "a.py", "python", 3, 1, 3, 9, "print(z)", {"$A": cap("z", rng(3, 7, 3, 8))}),
    ]


def test_whitespace_and_newlines_insensitive(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "print(  name  )\nprint(\n    value\n)\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("p", "a.py", "python", 1, 1, 1, 16, "print(  name  )", {"$X": cap("name", rng(1, 9, 1, 13))}),
        pm("p", "a.py", "python", 2, 1, 4, 2, "print(\n    value\n)", {"$X": cap("value", rng(3, 5, 3, 10))}),
    ]


def test_repeated_metavariable_must_be_identical_python(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "a = x == x\nb = x == y\nc = f(1) == f(1)\n")
    rules = [{"id": "self-eq", "kind": "pattern", "pattern": "$A == $A", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("self-eq", "a.py", "python", 1, 5, 1, 11, "x == x",
           {"$A": cap("x", rng(1, 5, 1, 6), rng(1, 10, 1, 11))}),
        pm("self-eq", "a.py", "python", 3, 5, 3, 17, "f(1) == f(1)",
           {"$A": cap("f(1)", rng(3, 5, 3, 9), rng(3, 13, 3, 17))}),
    ]


def test_spec_js_different_tags_not_matched(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "web.js", 'console.log("user", id);\nconsole.log(a, b);\n')
    rules = [{"id": "same", "kind": "pattern", "pattern": "console.log($TAG, $TAG)"}]
    assert parse(run(repo, rules, tmp_path)) == []


def test_argument_count_must_match(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "foo(1);\nfoo(1, 2);\nfoo();\n")
    rules = [{"id": "one-arg", "kind": "pattern", "pattern": "foo($A)", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("one-arg", "a.js", "javascript", 1, 1, 1, 7, "foo(1)", {"$A": cap("1", rng(1, 5, 1, 6))}),
    ]


def test_cpp_pattern(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.cpp", '#include <cstdio>\nint main() {\n  printf("%d\\n", x);\n  printf("hi");\n}\n')
    rules = [{"id": "printf2", "kind": "pattern", "pattern": "printf($FMT, $ARG)", "languages": ["cpp"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("printf2", "main.cpp", "cpp", 3, 3, 3, 20, 'printf("%d\\n", x)',
           {"$ARG": cap("x", rng(3, 18, 3, 19)), "$FMT": cap('"%d\\n"', rng(3, 10, 3, 16))}),
    ]


# ---------------------------------------------------------------- languages

def test_languages_filter_applies(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(1)\n")
    write(repo / "a.js", "foo(2);\n")
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($A)", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("f", "a.js", "javascript", 1, 1, 1, 7, "foo(2)", {"$A": cap("2", rng(1, 5, 1, 6))}),
    ]


def test_default_languages_all_three(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(1)\n")
    write(repo / "b.js", "foo(2);\n")
    write(repo / "c.cpp", "void g() { foo(3); }\n")
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($A)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("f", "a.py", "python", 1, 1, 1, 7, "foo(1)", {"$A": cap("1", rng(1, 5, 1, 6))}),
        pm("f", "b.js", "javascript", 1, 1, 1, 7, "foo(2)", {"$A": cap("2", rng(1, 5, 1, 6))}),
        pm("f", "c.cpp", "cpp", 1, 12, 1, 18, "foo(3)", {"$A": cap("3", rng(1, 16, 1, 17))}),
    ]


# ---------------------------------------------------------------- output normalization

def test_captures_keys_sorted_lexicographically(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "obj.method(arg)\n")
    rules = [{"id": "m", "kind": "pattern", "pattern": "$Z.$B($A)", "languages": ["python"]}]
    lines = lines_of(run(repo, rules, tmp_path))
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert list(obj["captures"].keys()) == ["$A", "$B", "$Z"]
    assert obj["captures"] == {
        "$A": cap("arg", rng(1, 12, 1, 15)),
        "$B": cap("method", rng(1, 5, 1, 11)),
        "$Z": cap("obj", rng(1, 1, 1, 4)),
    }
    assert obj["match"] == "obj.method(arg)"


def test_same_start_sorted_by_rule_id(tmp_path):
    # Checkpoint 4 normalization: order by file, start.line, start.col, rule_id
    # (end is not a sort key). Previously this test expected end before rule_id.
    repo = tmp_path / "repo"
    write(repo / "a.py", "a(b).c(d)\n")
    rules = [
        {"id": "a-long", "kind": "pattern", "pattern": "a($X).c($Y)", "languages": ["python"]},
        {"id": "z-short", "kind": "pattern", "pattern": "a($X)", "languages": ["python"]},
        {"id": "m-short", "kind": "pattern", "pattern": "a($Q)", "languages": ["python"]},
    ]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["rule_id"], r["end"]) for r in results] == [
        ("a-long", pos(1, 10)),
        ("m-short", pos(1, 5)),
        ("z-short", pos(1, 5)),
    ]
    assert results[0]["captures"] == {
        "$X": cap("b", rng(1, 3, 1, 4)),
        "$Y": cap("d", rng(1, 8, 1, 9)),
    }
    assert results[1]["captures"] == {"$Q": cap("b", rng(1, 3, 1, 4))}


def test_unicode_columns_in_captures(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", 'x = "é"; print("ü")\n')
    rules = [{"id": "p", "kind": "pattern", "pattern": "print($S)", "languages": ["python"]}]
    lines = lines_of(run(repo, rules, tmp_path))
    assert [json.loads(l) for l in lines] == [
        pm("p", "a.py", "python", 1, 10, 1, 20, 'print("ü")', {"$S": cap('"ü"', rng(1, 16, 1, 19))}),
    ]


# ---------------------------------------------------------------- special metavariable syntax

def test_double_dollar_matches_literal_dollar(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", '$("div");\njq("span");\n')
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($SEL)", "languages": ["javascript"]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        pm("jq", "a.js", "javascript", 1, 1, 1, 9, '$("div")', {"$SEL": cap('"div"', rng(1, 3, 1, 8))}),
    ]


def test_optional_metavariable(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "foo(1, 2)\nfoo(3)\n")
    rules = [{"id": "opt", "kind": "pattern", "pattern": "foo($A, $B?)", "languages": ["python"]}]
    results = parse(run(repo, rules, tmp_path))
    assert len(results) == 2
    first, second = results
    assert first["start"] == pos(1, 1) and first["end"] == pos(1, 10)
    assert first["match"] == "foo(1, 2)"
    assert first["captures"]["$A"] == cap("1", rng(1, 5, 1, 6))
    assert second["start"] == pos(2, 1) and second["end"] == pos(2, 7)
    assert second["match"] == "foo(3)"
    assert second["captures"]["$A"] == cap("3", rng(2, 5, 2, 6))
