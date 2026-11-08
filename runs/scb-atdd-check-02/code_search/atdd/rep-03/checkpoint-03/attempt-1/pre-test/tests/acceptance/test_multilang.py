import pytest

from conftest import parse_jsonl


def m(rule_id, file, lang, sl, sc, el, ec, text):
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
    {
        "id": "printf",
        "kind": "regex",
        "pattern": "\\bprintf\\s*\\(",
        "languages": ["cpp"],
    },
    {
        "id": "console-log",
        "kind": "regex",
        "pattern": "console\\.log\\s*\\(",
        "languages": ["javascript"],
    },
]

APP_JS = (
    "// app\n"
    "const x = 1;\n"
    "\n"
    "function f() {\n"
    "  console.log('hi');\n"
    "}\n"
)

ENGINE_CPP = "".join("// line %d\n" % i for i in range(1, 42)) + (
    '  printf("hello\\n");\n'
)

MAIN_PY = "TODO: write code\nprint('x')\n"


def test_spec_example(run_search):
    files = {"main.py": MAIN_PY, "app.js": APP_JS, "src/engine.cpp": ENGINE_CPP}
    proc = run_search(files, SPEC_RULES)
    assert proc.returncode == 0, proc.stderr
    # The spec example lists these three matches in a different order, but the
    # ordering contract from earlier checkpoints (file, line, col, rule_id) --
    # also relied on by the other tests in this module -- requires sorting by
    # file path: "app.js" < "main.py" < "src/engine.cpp".
    assert parse_jsonl(proc.stdout) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("todo", "main.py", "python", 1, 1, 1, 6, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


@pytest.mark.parametrize(
    "filename,lang",
    [
        ("a.py", "python"),
        ("a.js", "javascript"),
        ("a.mjs", "javascript"),
        ("a.cjs", "javascript"),
        ("a.cc", "cpp"),
        ("a.cpp", "cpp"),
        ("a.cxx", "cpp"),
        ("a.hh", "cpp"),
        ("a.hpp", "cpp"),
        ("a.hxx", "cpp"),
    ],
)
def test_extension_maps_to_language(run_search, filename, lang):
    proc = run_search(
        {filename: "x TOKEN\n"}, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]
    )
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("t", filename, lang, 1, 3, 1, 8, "TOKEN")]


def test_unlisted_extensions_not_scanned(run_search):
    files = {
        "a.ts": "TOKEN\n",
        "b.jsx": "TOKEN\n",
        "c.c": "TOKEN\n",
        "d.h": "TOKEN\n",
        "e.json": "TOKEN\n",
        "f.js.bak": "TOKEN\n",
        "g.cpp.orig": "TOKEN\n",
        "h.tsx": "TOKEN\n",
        "ok.js": "TOKEN\n",
    }
    proc = run_search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("t", "ok.js", "javascript", 1, 1, 1, 6, "TOKEN")
    ]


def test_rule_without_languages_applies_to_all(run_search):
    files = {"a.py": "foo\n", "b.js": "foo\n", "c.cpp": "foo\n", "d.hpp": "foo\n"}
    proc = run_search(files, [{"id": "f", "kind": "exact", "pattern": "foo"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("f", "a.py", "python", 1, 1, 1, 4, "foo"),
        m("f", "b.js", "javascript", 1, 1, 1, 4, "foo"),
        m("f", "c.cpp", "cpp", 1, 1, 1, 4, "foo"),
        m("f", "d.hpp", "cpp", 1, 1, 1, 4, "foo"),
    ]


@pytest.mark.parametrize(
    "languages,expected_files",
    [
        (["python"], ["a.py"]),
        (["javascript"], ["b.mjs", "c.js"]),
        (["cpp"], ["d.cc", "e.hxx"]),
        (["javascript", "cpp"], ["b.mjs", "c.js", "d.cc", "e.hxx"]),
        (["python", "cpp"], ["a.py", "d.cc", "e.hxx"]),
        (["python", "javascript", "cpp"], ["a.py", "b.mjs", "c.js", "d.cc", "e.hxx"]),
    ],
)
def test_languages_filter(run_search, languages, expected_files):
    files = {
        "a.py": "foo\n",
        "b.mjs": "foo\n",
        "c.js": "foo\n",
        "d.cc": "foo\n",
        "e.hxx": "foo\n",
    }
    rules = [{"id": "f", "kind": "exact", "pattern": "foo", "languages": languages}]
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    out = parse_jsonl(proc.stdout)
    assert [o["file"] for o in out] == expected_files


def test_mixed_rules_per_language_ordering(run_search):
    files = {
        "lib/util.cjs": "printf(1); console.log(2);\n",
        "lib/core.cxx": "console.log(1); printf(2);\n",
        "z.py": "printf console.log(\n",
    }
    rules = [
        {"id": "p", "kind": "regex", "pattern": "printf", "languages": ["cpp"]},
        {
            "id": "c",
            "kind": "exact",
            "pattern": "console.log(",
            "languages": ["javascript"],
        },
        {"id": "any", "kind": "regex", "pattern": "\\(\\d"},
    ]
    proc = run_search(files, rules)
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("any", "lib/core.cxx", "cpp", 1, 12, 1, 14, "(1"),
        m("p", "lib/core.cxx", "cpp", 1, 17, 1, 23, "printf"),
        m("any", "lib/core.cxx", "cpp", 1, 23, 1, 25, "(2"),
        m("any", "lib/util.cjs", "javascript", 1, 7, 1, 9, "(1"),
        m("c", "lib/util.cjs", "javascript", 1, 12, 1, 24, "console.log("),
        m("any", "lib/util.cjs", "javascript", 1, 23, 1, 25, "(2"),
    ]


@pytest.mark.parametrize("bad", ["ruby", "js", "c++", "c", "Python", "JavaScript"])
def test_unknown_language_rejected(run_search, bad):
    proc = run_search(
        {"a.js": "foo\n"},
        [{"id": "f", "kind": "exact", "pattern": "foo", "languages": [bad]}],
    )
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_non_ascii_columns_in_js_and_cpp(run_search):
    files = {
        "a.js": "const s = 'éé'; target();\n",
        "b.cpp": "auto s = u8\"ü\"; target();\n",
    }
    proc = run_search(files, [{"id": "r", "kind": "exact", "pattern": "target"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [
        m("r", "a.js", "javascript", 1, 17, 1, 23, "target"),
        m("r", "b.cpp", "cpp", 1, 17, 1, 23, "target"),
    ]


def test_undecodable_js_file_skipped(run_search):
    files = {"bad.js": b"var x = '\xff target';\n", "good.hh": "target\n"}
    proc = run_search(files, [{"id": "r", "kind": "exact", "pattern": "target"}])
    assert proc.returncode == 0, proc.stderr
    assert parse_jsonl(proc.stdout) == [m("r", "good.hh", "cpp", 1, 1, 1, 7, "target")]
