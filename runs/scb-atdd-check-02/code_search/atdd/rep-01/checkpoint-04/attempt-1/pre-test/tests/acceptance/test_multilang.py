import pytest

TOKEN_RULE = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]


def m(rule_id, file, lang, sl, sc, el, ec, text):
    return {"rule_id": rule_id, "file": file, "language": lang,
            "start": {"line": sl, "col": sc}, "end": {"line": el, "col": ec},
            "match": text}


def test_spec_example_multilang(runner):
    runner.write("main.py", "# TODO: fix\nx = 1\n")
    runner.write("app.js", "function f() {\n\n\n\n  console.log('hi');\n}\n")
    engine = "\n" * 41 + "  printf(\"x\");\n"
    runner.write("src/engine.cpp", engine)
    rules = [
        {"id": "todo", "kind": "exact", "pattern": "TODO:"},
        {"id": "printf", "kind": "regex", "pattern": "\\bprintf\\s*\\(",
         "languages": ["cpp"]},
        {"id": "console-log", "kind": "regex", "pattern": "console\\.log\\s*\\(",
         "languages": ["javascript"]},
    ]
    # Note: the spec example lists main.py last, but the (unchanged) ordering
    # requirement sorts by file path first, so main.py precedes src/engine.cpp
    # (consistent with test_mixed_language_ordering / test_deterministic_output).
    assert runner.matches(rules) == [
        m("console-log", "app.js", "javascript", 5, 3, 5, 15, "console.log("),
        m("todo", "main.py", "python", 1, 3, 1, 8, "TODO:"),
        m("printf", "src/engine.cpp", "cpp", 42, 3, 42, 10, "printf("),
    ]


@pytest.mark.parametrize("ext,lang", [
    (".py", "python"),
    (".js", "javascript"), (".mjs", "javascript"), (".cjs", "javascript"),
    (".cc", "cpp"), (".cpp", "cpp"), (".cxx", "cpp"),
    (".hh", "cpp"), (".hpp", "cpp"), (".hxx", "cpp"),
])
def test_extension_maps_to_language(runner, ext, lang):
    runner.write("f" + ext, "TOKEN\n")
    assert runner.matches(TOKEN_RULE) == [m("r", "f" + ext, lang, 1, 1, 1, 6, "TOKEN")]


def test_unsupported_extensions_ignored(runner):
    for name in ["a.ts", "b.jsx", "c.h", "d.c", "e.c++", "f.json", "g.txt",
                 "h.hpp.bak", "i.JS", "j.CPP"]:
        runner.write(name, "TOKEN\n")
    runner.write("ok.js", "TOKEN\n")
    assert runner.matches(TOKEN_RULE) == [m("r", "ok.js", "javascript", 1, 1, 1, 6, "TOKEN")]


def test_rule_without_languages_applies_to_all(runner):
    runner.write("a.py", "TOKEN\n")
    runner.write("b.js", "TOKEN\n")
    runner.write("c.cpp", "TOKEN\n")
    assert runner.matches(TOKEN_RULE) == [
        m("r", "a.py", "python", 1, 1, 1, 6, "TOKEN"),
        m("r", "b.js", "javascript", 1, 1, 1, 6, "TOKEN"),
        m("r", "c.cpp", "cpp", 1, 1, 1, 6, "TOKEN"),
    ]


@pytest.mark.parametrize("langs,expected_files", [
    (["python"], ["a.py"]),
    (["javascript"], ["b.mjs"]),
    (["cpp"], ["c.hpp"]),
    (["javascript", "cpp"], ["b.mjs", "c.hpp"]),
    (["python", "javascript", "cpp"], ["a.py", "b.mjs", "c.hpp"]),
])
def test_languages_filter(runner, langs, expected_files):
    runner.write("a.py", "TOKEN\n")
    runner.write("b.mjs", "TOKEN\n")
    runner.write("c.hpp", "TOKEN\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "TOKEN",
                           "languages": langs}])
    assert [r["file"] for r in res] == expected_files


def test_mixed_language_ordering(runner):
    runner.write("z.py", "TOKEN\n")
    runner.write("a/b.cc", "x TOKEN\nTOKEN\n")
    runner.write("m.cjs", "TOKEN TOKEN\n")
    rules = [
        {"id": "b", "kind": "exact", "pattern": "TOKEN", "languages": ["cpp", "javascript"]},
        {"id": "a", "kind": "regex", "pattern": "TOK"},
    ]
    assert runner.matches(rules) == [
        m("a", "a/b.cc", "cpp", 1, 3, 1, 6, "TOK"),
        m("b", "a/b.cc", "cpp", 1, 3, 1, 8, "TOKEN"),
        m("a", "a/b.cc", "cpp", 2, 1, 2, 4, "TOK"),
        m("b", "a/b.cc", "cpp", 2, 1, 2, 6, "TOKEN"),
        m("a", "m.cjs", "javascript", 1, 1, 1, 4, "TOK"),
        m("b", "m.cjs", "javascript", 1, 1, 1, 6, "TOKEN"),
        m("a", "m.cjs", "javascript", 1, 7, 1, 10, "TOK"),
        m("b", "m.cjs", "javascript", 1, 7, 1, 12, "TOKEN"),
        m("a", "z.py", "python", 1, 1, 1, 4, "TOK"),
    ]


def test_cpp_regex_multiline_flags(runner):
    runner.write("x.cxx", "#include <stdio.h>\nint main() {\n  return 0;\n}\n")
    res = runner.matches([{"id": "inc", "kind": "regex", "pattern": "^#include\\s*<(\\w|\\.)+>$",
                           "regex_flags": ["m"], "languages": ["cpp"]}])
    assert res == [m("inc", "x.cxx", "cpp", 1, 1, 1, 19, "#include <stdio.h>")]


def test_js_unicode_columns(runner):
    runner.write("u.js", "const s = 'héllo'; // TOKEN\n")
    assert runner.matches(TOKEN_RULE) == [m("r", "u.js", "javascript", 1, 23, 1, 28, "TOKEN")]


def test_invalid_language_rejected(runner):
    runner.write("a.js", "TOKEN\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "TOKEN",
                        "languages": ["typescript"]}])
    assert proc.returncode != 0
