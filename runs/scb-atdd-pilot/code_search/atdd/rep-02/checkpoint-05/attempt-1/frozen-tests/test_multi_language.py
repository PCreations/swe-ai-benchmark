"""Acceptance tests for JavaScript and C++ support (checkpoint 2)."""
import pytest

from conftest import parse_jsonl


def m(rule_id, file, language, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


def ok(proc):
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


SPEC_RULES = [
    {"id": "todo", "kind": "exact", "pattern": "TODO:"},
    {"id": "printf", "kind": "regex", "pattern": "\\bprintf\\s*\\(", "languages": ["cpp"]},
    {"id": "console-log", "kind": "regex", "pattern": "console\\.log\\s*\\(", "languages": ["javascript"]},
]


def test_spec_example(runner):
    files = {
        "main.py": "TODO: write main\nprint('hi')\n",
        "app.js": "function f() {\n  return 1;\n}\n\n  console.log(\"x\");\n",
        "src/engine.cpp": "\n" * 41 + "  printf(\"%d\", 1);\n",
    }
    assert ok(runner.search(files, SPEC_RULES)) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
        m("todo", "main.py", "python", 1, 1, 1, 6, "TODO:"),
    ]


@pytest.mark.parametrize(
    "filename,language",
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
def test_each_extension_maps_to_language(runner, filename, language):
    proc = runner.search({filename: "TOKEN\n"}, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [m("t", filename, language, 1, 1, 1, 6, "TOKEN")]


def test_rule_without_languages_applies_to_all_languages(runner):
    files = {
        "a.py": "TOKEN\n",
        "b.js": "TOKEN\n",
        "c.mjs": "TOKEN\n",
        "d.cjs": "TOKEN\n",
        "e.cc": "TOKEN\n",
        "f.cpp": "TOKEN\n",
        "g.cxx": "TOKEN\n",
        "h.hh": "TOKEN\n",
        "i.hpp": "TOKEN\n",
        "j.hxx": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    got = ok(proc)
    assert [(o["file"], o["language"]) for o in got] == [
        ("a.py", "python"),
        ("b.js", "javascript"),
        ("c.mjs", "javascript"),
        ("d.cjs", "javascript"),
        ("e.cc", "cpp"),
        ("f.cpp", "cpp"),
        ("g.cxx", "cpp"),
        ("h.hh", "cpp"),
        ("i.hpp", "cpp"),
        ("j.hxx", "cpp"),
    ]


def test_unsupported_extensions_are_ignored(runner):
    files = {
        "keep.js": "TOKEN\n",
        "a.ts": "TOKEN\n",
        "b.jsx": "TOKEN\n",
        "c.c": "TOKEN\n",
        "d.h": "TOKEN\n",
        "e.json": "TOKEN\n",
        "f.js.bak": "TOKEN\n",
        "g.cpp.orig": "TOKEN\n",
        "h.kt": "TOKEN\n",  # .java became supported in checkpoint 5
        "i.txt": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [m("t", "keep.js", "javascript", 1, 1, 1, 6, "TOKEN")]


@pytest.mark.parametrize(
    "languages,expected_files",
    [
        (["python"], ["a.py"]),
        (["javascript"], ["b.js", "c.mjs"]),
        (["cpp"], ["d.cpp", "e.hpp"]),
        (["python", "cpp"], ["a.py", "d.cpp", "e.hpp"]),
        (["javascript", "python"], ["a.py", "b.js", "c.mjs"]),
        (["python", "javascript", "cpp"], ["a.py", "b.js", "c.mjs", "d.cpp", "e.hpp"]),
    ],
)
def test_languages_filter_restricts_rule(runner, languages, expected_files):
    files = {
        "a.py": "TOKEN\n",
        "b.js": "TOKEN\n",
        "c.mjs": "TOKEN\n",
        "d.cpp": "TOKEN\n",
        "e.hpp": "TOKEN\n",
    }
    proc = runner.search(
        files, [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": languages}]
    )
    assert [o["file"] for o in ok(proc)] == expected_files


def test_mixed_rules_filtered_independently_per_file(runner):
    files = {
        "x.py": "console.log(1)\nprintf(1)\n",
        "x.js": "console.log(1)\nprintf(1)\n",
        "x.cc": "console.log(1)\nprintf(1)\n",
    }
    proc = runner.search(files, SPEC_RULES)
    assert ok(proc) == [
        m("printf", "x.cc", "cpp", 2, 1, 2, 8, "printf("),
        m("console-log", "x.js", "javascript", 1, 1, 1, 13, "console.log("),
    ]


def test_output_sorted_by_file_across_languages(runner):
    files = {
        "src/z.py": "TOKEN\n",
        "src/m.hpp": "TOKEN\n",
        "lib/a.cjs": "TOKEN\n",
        "app.js": "TOKEN\n",
        "Main.cpp": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    got = ok(proc)
    assert [o["file"] for o in got] == sorted(files)


def test_regex_flags_work_in_cpp_and_js(runner):
    files = {
        "a.cpp": "#include <stdio.h>\nint main() {\n#INCLUDE <x>\n}\n",
        "b.js": "import x from 'y';\nIMPORT z;\n",
    }
    rules = [
        {"id": "inc", "kind": "regex", "pattern": "^#include", "regex_flags": ["i", "m"], "languages": ["cpp"]},
        {"id": "imp", "kind": "regex", "pattern": "^import", "regex_flags": ["i", "m"], "languages": ["javascript"]},
    ]
    assert ok(runner.search(files, rules)) == [
        m("inc", "a.cpp", "cpp", 1, 1, 1, 9, "#include"),
        m("inc", "a.cpp", "cpp", 3, 1, 3, 9, "#INCLUDE"),
        m("imp", "b.js", "javascript", 1, 1, 1, 7, "import"),
        m("imp", "b.js", "javascript", 2, 1, 2, 7, "IMPORT"),
    ]


def test_multiline_match_in_cpp(runner):
    src = "/* TODO:\n   later */\nint x;\n"
    proc = runner.search(
        {"a.cc": src},
        [{"id": "c", "kind": "regex", "pattern": "/\\*.*?\\*/", "regex_flags": ["s"]}],
    )
    assert ok(proc) == [m("c", "a.cc", "cpp", 1, 1, 2, 12, "/* TODO:\n   later */")]


def test_encoding_option_applies_to_js_and_cpp(runner):
    files = {
        "a.js": "// caf\xe9 TOKEN\n".encode("latin-1"),
        "b.cpp": "// caf\xe9 TOKEN\n".encode("latin-1"),
    }
    rule = [{"id": "t", "kind": "exact", "pattern": "TOKEN"}]
    assert ok(runner.search(files, rule)) == []
    proc = runner.run(runner.tmp_path / "repo", runner.tmp_path / "rules.json", ["--encoding", "latin-1"])
    assert ok(proc) == [
        m("t", "a.js", "javascript", 1, 9, 1, 14, "TOKEN"),
        m("t", "b.cpp", "cpp", 1, 9, 1, 14, "TOKEN"),
    ]


def test_undecodable_js_file_skipped(runner):
    files = {
        "bad.js": "// caf\xe9 TOKEN\n".encode("latin-1"),
        "good.cxx": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [m("t", "good.cxx", "cpp", 1, 1, 1, 6, "TOKEN")]


def test_unknown_language_in_rule_is_rejected(runner):
    proc = runner.search(
        {"a.js": "TOKEN\n"},
        [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": ["ruby"]}],
    )
    assert proc.returncode != 0
    assert proc.stdout == ""
