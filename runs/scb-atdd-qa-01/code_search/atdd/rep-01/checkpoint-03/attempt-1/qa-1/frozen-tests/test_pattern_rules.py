"""Acceptance tests for checkpoint 3: structure-aware `pattern` rules with metavariables."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 50


def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def run(root: Path, rules, tmp_path: Path):
    rules_file = tmp_path / "rules_input.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root), "--rules", str(rules_file)],
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n"), f"output must end with newline: {out!r}"
    return [json.loads(line) for line in out.split("\n")[:-1]]


def search(tmp_path, files, rules):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    for name, content in files.items():
        write(repo / name, content)
    return parse(run(repo, rules, tmp_path))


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


def sort_key(r):
    return (r["file"], r["start"]["line"], r["start"]["col"], r["end"]["line"], r["end"]["col"], r["rule_id"])


def pattern_only(results):
    return [r for r in results if "captures" in r]


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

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
    {"id": "exact-todo", "kind": "exact", "pattern": "TODO:"},
]

# NOTE: the spec's first example contains end-column typos (match end 18 for
# `print("hello")`, capture end 22 for `greeting()`, match end 27 for the
# console.log call) that contradict the exclusive-end convention used by its own
# captures, by the nested example and by earlier checkpoints.  The values below
# use the consistent exclusive-end convention.
SPEC_EXPECTED_PATTERN = [
    pm("if-statement", "main.py", "python", 2, 5, 2, 19, 'print("hello")',
       {"$GREETING": cap('"hello"', rng(2, 11, 2, 18))}),
    pm("if-statement", "main.py", "python", 4, 5, 4, 22, "print(greeting())",
       {"$GREETING": cap("greeting()", rng(4, 11, 4, 21))}),
    pm("log-with-same-tag", "web.js", "javascript", 1, 1, 1, 28, 'console.log("user", "user")',
       {"$TAG": cap('"user"', rng(1, 13, 1, 19), rng(1, 21, 1, 27))}),
]


def test_spec_example_pattern_matches(tmp_path):
    results = search(tmp_path, {"main.py": SPEC_MAIN_PY, "web.js": SPEC_WEB_JS}, SPEC_RULES)
    assert pattern_only(results) == SPEC_EXPECTED_PATTERN


def test_spec_example_raw_lines(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.py", SPEC_MAIN_PY)
    write(repo / "web.js", SPEC_WEB_JS)
    proc = run(repo, SPEC_RULES[:2], tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").split("\n")[:-1]
    assert [json.loads(line) for line in lines] == SPEC_EXPECTED_PATTERN
    # Key order of top-level object and captures entries
    for line in lines:
        obj = json.loads(line)
        assert list(obj.keys()) == ["rule_id", "file", "language", "start", "end", "match", "captures"]
        for c in obj["captures"].values():
            assert list(c.keys()) == ["text", "ranges"]


def test_spec_nested_example(tmp_path):
    results = search(
        tmp_path,
        {"nested.py": "f(g(h(z)))\n"},
        [{"id": "func-call", "kind": "pattern", "pattern": "$X($Y)", "languages": ["python"]}],
    )
    assert results == [
        pm("func-call", "nested.py", "python", 1, 1, 1, 11, "f(g(h(z)))", {
            "$X": cap("f", rng(1, 1, 1, 2)),
            "$Y": cap("g(h(z))", rng(1, 3, 1, 10)),
        }),
    ]


# ---------------------------------------------------------------------------
# Structural matching
# ---------------------------------------------------------------------------


def test_pattern_ignores_python_comments_and_strings(tmp_path):
    src = (
        "# print(a)\n"
        "s = 'print(b)'\n"
        'doc = """print(c)"""\n'
        "print(d)\n"
    )
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}],
    )
    assert results == [
        pm("p", "a.py", "python", 4, 1, 4, 9, "print(d)", {"$X": cap("d", rng(4, 7, 4, 8))}),
    ]


def test_pattern_ignores_js_comments_and_strings(tmp_path):
    src = (
        "// console.log(a, a);\n"
        "/* console.log(b, b); */\n"
        "const s = 'console.log(c, c)';\n"
        "console.log(d, d);\n"
    )
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "p", "kind": "pattern", "pattern": "console.log($T, $T)", "languages": ["javascript"]}],
    )
    assert results == [
        pm("p", "a.js", "javascript", 4, 1, 4, 18, "console.log(d, d)",
           {"$T": cap("d", rng(4, 13, 4, 14), rng(4, 16, 4, 17))}),
    ]


def test_whitespace_insensitive_match_reports_source_text(tmp_path):
    src = "print(  name  )\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}],
    )
    assert results == [
        pm("p", "a.py", "python", 1, 1, 1, 16, "print(  name  )", {"$X": cap("name", rng(1, 9, 1, 13))}),
    ]


def test_multiline_match(tmp_path):
    src = "foo(\n    alpha,\n    beta\n)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "p", "kind": "pattern", "pattern": "foo($A, $B)", "languages": ["python"]}],
    )
    assert results == [
        pm("p", "a.py", "python", 1, 1, 4, 2, "foo(\n    alpha,\n    beta\n)", {
            "$A": cap("alpha", rng(2, 5, 2, 10)),
            "$B": cap("beta", rng(3, 5, 3, 9)),
        }),
    ]


def test_metavariable_matches_single_element_only(tmp_path):
    src = "print(a, b)\nprint()\nprint(c)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "p", "kind": "pattern", "pattern": "print($X)", "languages": ["python"]}],
    )
    assert results == [
        pm("p", "a.py", "python", 3, 1, 3, 9, "print(c)", {"$X": cap("c", rng(3, 7, 3, 8))}),
    ]


def test_literal_tokens_must_match(tmp_path):
    src = "printf(a)\nfoo.print(b)\nprint(c)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "p", "kind": "pattern", "pattern": "len($X)", "languages": ["python"]}],
    )
    assert results == []


def test_repeated_metavariable_requires_same_text(tmp_path):
    src = "x = a + a\ny = a + b\nz = f(1) + f(1)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "dup", "kind": "pattern", "pattern": "$A + $A", "languages": ["python"]}],
    )
    assert results == [
        pm("dup", "a.py", "python", 1, 5, 1, 10, "a + a",
           {"$A": cap("a", rng(1, 5, 1, 6), rng(1, 9, 1, 10))}),
        pm("dup", "a.py", "python", 3, 5, 3, 16, "f(1) + f(1)",
           {"$A": cap("f(1)", rng(3, 5, 3, 9), rng(3, 12, 3, 16))}),
    ]


def test_spec_js_different_tags_not_matched(tmp_path):
    results = search(
        tmp_path, {"web.js": 'console.log("user", id);\n'},
        [{"id": "t", "kind": "pattern", "pattern": "console.log($TAG, $TAG)", "languages": ["javascript"]}],
    )
    assert results == []


def test_captures_keys_sorted_lexicographically(tmp_path):
    src = "foo(1, 2)\n"
    repo = tmp_path / "repo"
    write(repo / "a.py", src)
    proc = run(repo, [{"id": "p", "kind": "pattern", "pattern": "foo($Z, $A)", "languages": ["python"]}], tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode("utf-8").split("\n")[:-1]
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert list(obj["captures"].keys()) == ["$A", "$Z"]
    assert obj["captures"] == {
        "$A": cap("2", rng(1, 8, 1, 9)),
        "$Z": cap("1", rng(1, 5, 1, 6)),
    }


def test_cpp_pattern(tmp_path):
    src = (
        "#include <cstdio>\n"
        "int main() {\n"
        "  // printf(\"%d\", x);\n"
        "  printf(\"%d\", x);\n"
        "  return 0;\n"
        "}\n"
    )
    results = search(
        tmp_path, {"m.cpp": src},
        [{"id": "pf", "kind": "pattern", "pattern": "printf($FMT, $V)", "languages": ["cpp"]}],
    )
    assert results == [
        pm("pf", "m.cpp", "cpp", 4, 3, 4, 18, 'printf("%d", x)', {
            "$FMT": cap('"%d"', rng(4, 10, 4, 14)),
            "$V": cap("x", rng(4, 16, 4, 17)),
        }),
    ]


def test_language_filter_and_default_all_languages(tmp_path):
    files = {
        "a.py": "foo(1)\n",
        "b.js": "foo(2);\n",
        "c.cpp": "void g() { foo(3); }\n",
    }
    rules = [
        {"id": "all", "kind": "pattern", "pattern": "foo($X)"},
        {"id": "jsonly", "kind": "pattern", "pattern": "foo($X)", "languages": ["javascript"]},
    ]
    results = search(tmp_path, files, rules)
    got = sorted((r["rule_id"], r["file"], r["language"], r["captures"]["$X"]["text"]) for r in results)
    assert got == [
        ("all", "a.py", "python", "1"),
        ("all", "b.js", "javascript", "2"),
        ("all", "c.cpp", "cpp", "3"),
        ("jsonly", "b.js", "javascript", "2"),
    ]


def test_double_dollar_matches_literal_dollar_js(tmp_path):
    src = '$("div");\njQuery("span");\n'
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "jq", "kind": "pattern", "pattern": "$$($SEL)", "languages": ["javascript"]}],
    )
    assert results == [
        pm("jq", "a.js", "javascript", 1, 1, 1, 9, '$("div")', {"$SEL": cap('"div"', rng(1, 3, 1, 8))}),
    ]


def test_optional_metavariable(tmp_path):
    src = "foo(1)\nfoo(1, 2)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "opt", "kind": "pattern", "pattern": "foo($A, $B?)", "languages": ["python"]}],
    )
    got = [(r["start"], r["end"], r["match"], r["captures"]["$A"]) for r in results]
    assert got == [
        (pos(1, 1), pos(1, 7), "foo(1)", cap("1", rng(1, 5, 1, 6))),
        (pos(2, 1), pos(2, 10), "foo(1, 2)", cap("1", rng(2, 5, 2, 6))),
    ]


def test_unicode_columns_in_captures(tmp_path):
    src = 'x = "héllo"; print("é", ünï)\n'
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "u", "kind": "pattern", "pattern": "print($A, $B)", "languages": ["python"]}],
    )
    assert results == [
        pm("u", "a.py", "python", 1, 14, 1, 29, 'print("é", ünï)', {
            "$A": cap('"é"', rng(1, 20, 1, 23)),
            "$B": cap("ünï", rng(1, 25, 1, 28)),
        }),
    ]


# ---------------------------------------------------------------------------
# Ordering / mixing with other rule kinds
# ---------------------------------------------------------------------------


def test_same_start_sorted_by_end_then_rule_id(tmp_path):
    src = "foo(1)(2)\n"
    rules = [
        {"id": "a_long", "kind": "pattern", "pattern": "foo($X)($Y)", "languages": ["python"]},
        {"id": "z_short", "kind": "pattern", "pattern": "foo($X)", "languages": ["python"]},
        {"id": "m_short", "kind": "pattern", "pattern": "foo($Q)", "languages": ["python"]},
    ]
    results = search(tmp_path, {"a.py": src}, rules)
    assert [(r["rule_id"], r["end"], r["match"]) for r in results] == [
        ("m_short", pos(1, 7), "foo(1)"),
        ("z_short", pos(1, 7), "foo(1)"),
        ("a_long", pos(1, 10), "foo(1)(2)"),
    ]


def test_pattern_results_ordered_by_file_and_position(tmp_path):
    files = {
        "b.py": "foo(3)\n",
        "a.py": "x = 0\nfoo(2)\nfoo(1)\n",
        "sub/c.py": "foo(4)\n",
    }
    results = search(
        tmp_path, files,
        [{"id": "p", "kind": "pattern", "pattern": "foo($X)", "languages": ["python"]}],
    )
    assert [(r["file"], r["start"]["line"], r["captures"]["$X"]["text"]) for r in results] == [
        ("a.py", 2, "2"),
        ("a.py", 3, "1"),
        ("b.py", 1, "3"),
        ("sub/c.py", 1, "4"),
    ]


def test_mixed_with_exact_and_regex(tmp_path):
    src = "# TODO: fix\nprint(x)\n"
    rules = [
        {"id": "pat", "kind": "pattern", "pattern": "print($V)", "languages": ["python"]},
        {"id": "todo", "kind": "exact", "pattern": "TODO:"},
        {"id": "rx", "kind": "regex", "pattern": "fix"},
    ]
    results = search(tmp_path, {"a.py": src}, rules)
    assert sorted(results, key=sort_key) == [
        {"rule_id": "todo", "file": "a.py", "language": "python",
         "start": pos(1, 3), "end": pos(1, 8), "match": "TODO:"},
        {"rule_id": "rx", "file": "a.py", "language": "python",
         "start": pos(1, 9), "end": pos(1, 12), "match": "fix"},
        pm("pat", "a.py", "python", 2, 1, 2, 9, "print(x)", {"$V": cap("x", rng(2, 7, 2, 8))}),
    ]
    # exact/regex results keep the original shape (no captures key)
    for r in results:
        if r["rule_id"] != "pat":
            assert "captures" not in r


def test_pattern_deterministic(tmp_path):
    files = {"a.py": SPEC_MAIN_PY, "web.js": SPEC_WEB_JS, "n.py": "f(g(h(z)))\n"}
    repo = tmp_path / "repo"
    for name, content in files.items():
        write(repo / name, content)
    rules = SPEC_RULES + [{"id": "call", "kind": "pattern", "pattern": "$X($Y)"}]
    out1 = run(repo, rules, tmp_path)
    out2 = run(repo, rules, tmp_path)
    assert out1.returncode == 0, out1.stderr
    assert out1.stdout == out2.stdout
    assert out1.stdout != b""
