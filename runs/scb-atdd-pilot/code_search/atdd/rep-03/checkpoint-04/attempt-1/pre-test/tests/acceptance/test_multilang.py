"""Acceptance tests for JavaScript and C++ support (checkpoint 2)."""
import pytest


def mm(rule_id, file, lang, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


SPEC_RULES = [
    {"id": "todo", "kind": "exact", "pattern": "TODO:"},
    {"id": "printf", "kind": "regex", "pattern": "\\bprintf\\s*\\(", "languages": ["cpp"]},
    {
        "id": "console-log",
        "kind": "regex",
        "pattern": "console\\.log\\s*\\(",
        "languages": ["javascript"],
    },
]


def test_spec_example(runner):
    runner.write("main.py", "# TODO: fix\nprint('x')\nprintf(1)\nconsole.log(2)\n")
    runner.write(
        "app.js",
        "// header\n\n\nfunction f() {\n  console.log('hi');\n  printf(3);\n}\n",
    )
    engine = ["// line %d" % i for i in range(1, 42)] + ["  printf(\"x\");", "console.log(1);"]
    runner.write("src/engine.cpp", "\n".join(engine) + "\n")
    assert runner.matches(SPEC_RULES) == [
        mm("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        mm("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
        mm("todo", "main.py", "python", 1, 3, 1, 8, "TODO:"),
    ]


@pytest.mark.parametrize("ext", [".js", ".mjs", ".cjs"])
def test_javascript_extensions(runner, ext):
    runner.write("f" + ext, "needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [mm("r", "f" + ext, "javascript", 1, 1, 1, 7, "needle")]


@pytest.mark.parametrize("ext", [".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"])
def test_cpp_extensions(runner, ext):
    runner.write("f" + ext, "needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [mm("r", "f" + ext, "cpp", 1, 1, 1, 7, "needle")]


def test_unlisted_extensions_not_scanned(runner):
    for name in ["a.ts", "b.jsx", "c.h", "d.c", "e.json", "f.txt", "g.js.bak", "h.cpp~"]:
        runner.write(name, "needle\n")
    runner.write("ok.py", "needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [mm("r", "ok.py", "python", 1, 1, 1, 7, "needle")]


def test_omitted_languages_applies_to_all_three(runner):
    runner.write("a.py", "needle\n")
    runner.write("b.js", "needle\n")
    runner.write("c.cpp", "needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [
        mm("r", "a.py", "python", 1, 1, 1, 7, "needle"),
        mm("r", "b.js", "javascript", 1, 1, 1, 7, "needle"),
        mm("r", "c.cpp", "cpp", 1, 1, 1, 7, "needle"),
    ]


@pytest.mark.parametrize(
    "langs,expected_files",
    [
        (["python"], ["a.py"]),
        (["javascript"], ["b.mjs"]),
        (["cpp"], ["c.hpp"]),
        (["javascript", "cpp"], ["b.mjs", "c.hpp"]),
        (["python", "javascript", "cpp"], ["a.py", "b.mjs", "c.hpp"]),
    ],
)
def test_languages_filter(runner, langs, expected_files):
    runner.write("a.py", "needle\n")
    runner.write("b.mjs", "needle\n")
    runner.write("c.hpp", "needle\n")
    res = runner.matches(
        [{"id": "r", "kind": "exact", "pattern": "needle", "languages": langs}]
    )
    assert [r["file"] for r in res] == expected_files


def test_results_sorted_across_languages(runner):
    runner.write("z.py", "foo\n")
    runner.write("m/x.cc", "x foo\nfoo\n")
    runner.write("a.cjs", "foo foo\n")
    rules = [
        {"id": "b", "kind": "exact", "pattern": "foo"},
        {"id": "a", "kind": "regex", "pattern": "fo+"},
    ]
    res = runner.matches(rules)
    assert res == [
        mm("a", "a.cjs", "javascript", 1, 1, 1, 4, "foo"),
        mm("b", "a.cjs", "javascript", 1, 1, 1, 4, "foo"),
        mm("a", "a.cjs", "javascript", 1, 5, 1, 8, "foo"),
        mm("b", "a.cjs", "javascript", 1, 5, 1, 8, "foo"),
        mm("a", "m/x.cc", "cpp", 1, 3, 1, 6, "foo"),
        mm("b", "m/x.cc", "cpp", 1, 3, 1, 6, "foo"),
        mm("a", "m/x.cc", "cpp", 2, 1, 2, 4, "foo"),
        mm("b", "m/x.cc", "cpp", 2, 1, 2, 4, "foo"),
        mm("a", "z.py", "python", 1, 1, 1, 4, "foo"),
        mm("b", "z.py", "python", 1, 1, 1, 4, "foo"),
    ]


def test_multiline_regex_in_cpp(runner):
    runner.write("x.cxx", "int main() {\n  return 0;\n}\n")
    rules = [
        {"id": "r", "kind": "regex", "pattern": "\\{.*?\\}", "regex_flags": ["s"],
         "languages": ["cpp"]},
    ]
    assert runner.matches(rules) == [
        mm("r", "x.cxx", "cpp", 1, 12, 3, 2, "{\n  return 0;\n}"),
    ]


def test_unknown_language_rejected(runner):
    runner.write("a.js", "needle\n")
    proc = runner.run(
        [{"id": "r", "kind": "exact", "pattern": "needle", "languages": ["ruby"]}]
    )
    assert proc.returncode != 0
    assert proc.stdout == b""
