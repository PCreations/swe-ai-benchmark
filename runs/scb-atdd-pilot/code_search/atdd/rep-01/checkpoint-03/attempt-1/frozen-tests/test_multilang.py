"""Acceptance tests for JavaScript and C++ support."""
import json

import pytest

from conftest import DATA_DIR, run_search


def ml(rule_id, file, language, sl, sc, el, ec, text):
    return {
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text,
    }


JS_EXTS = [".js", ".mjs", ".cjs"]
CPP_EXTS = [".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"]


# ---------------------------------------------------------------- spec example

def test_multilang_spec_example_output_matches_exactly():
    ex = DATA_DIR / "example_multilang"
    res = run_search(ex / "repo", ex / "rules.json")
    assert res.returncode == 0, res.stderr
    expected = [
        json.loads(l)
        for l in (ex / "expected.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert res.matches == expected


# ---------------------------------------------------------------- extensions

@pytest.mark.parametrize("ext", JS_EXTS)
def test_javascript_extensions_are_scanned(search, ext):
    res = search(
        {"f" + ext: "let x = needle;\n"},
        [{"id": "n", "kind": "exact", "pattern": "needle"}],
    )
    assert res.returncode == 0, res.stderr
    assert res.matches == [ml("n", "f" + ext, "javascript", 1, 9, 1, 15, "needle")]


@pytest.mark.parametrize("ext", CPP_EXTS)
def test_cpp_extensions_are_scanned(search, ext):
    res = search(
        {"f" + ext: "int needle = 0;\n"},
        [{"id": "n", "kind": "exact", "pattern": "needle"}],
    )
    assert res.returncode == 0, res.stderr
    assert res.matches == [ml("n", "f" + ext, "cpp", 1, 5, 1, 11, "needle")]


def test_unrelated_extensions_still_ignored(search):
    files = {
        "a.py": "needle\n",
        "b.ts": "needle\n",
        "c.jsx": "needle\n",
        "d.c": "needle\n",
        "e.h": "needle\n",
        "f.json": "needle\n",
        "g.js.map": "needle\n",
        "h.cpp.orig": "needle\n",
        "js": "needle\n",
    }
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert res.returncode == 0, res.stderr
    assert res.matches == [ml("n", "a.py", "python", 1, 1, 1, 7, "needle")]


# ---------------------------------------------------------------- language filtering

ALL_FILES = {
    "a.py": "needle\n",
    "b.js": "needle\n",
    "c.cpp": "needle\n",
}


def test_rule_without_languages_applies_to_all_three(search):
    res = search(ALL_FILES, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        ml("n", "a.py", "python", 1, 1, 1, 7, "needle"),
        ml("n", "b.js", "javascript", 1, 1, 1, 7, "needle"),
        ml("n", "c.cpp", "cpp", 1, 1, 1, 7, "needle"),
    ]


@pytest.mark.parametrize(
    "lang,file",
    [("python", "a.py"), ("javascript", "b.js"), ("cpp", "c.cpp")],
)
def test_single_language_filter(search, lang, file):
    res = search(
        ALL_FILES,
        [{"id": "n", "kind": "exact", "pattern": "needle", "languages": [lang]}],
    )
    assert res.returncode == 0, res.stderr
    assert res.matches == [ml("n", file, lang, 1, 1, 1, 7, "needle")]


def test_multiple_language_filter(search):
    res = search(
        ALL_FILES,
        [
            {
                "id": "n",
                "kind": "regex",
                "pattern": "need",
                "languages": ["cpp", "python"],
            }
        ],
    )
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        ml("n", "a.py", "python", 1, 1, 1, 5, "need"),
        ml("n", "c.cpp", "cpp", 1, 1, 1, 5, "need"),
    ]


def test_different_rules_for_different_languages_same_text(search):
    files = {"x.js": "printf(1); console.log(2);\n", "x.cc": "printf(1); console.log(2);\n"}
    rules = [
        {"id": "printf", "kind": "regex", "pattern": r"\bprintf\s*\(", "languages": ["cpp"]},
        {"id": "console-log", "kind": "regex", "pattern": r"console\.log\s*\(", "languages": ["javascript"]},
    ]
    res = search(files, rules)
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        ml("printf", "x.cc", "cpp", 1, 1, 1, 8, "printf("),
        ml("console-log", "x.js", "javascript", 1, 12, 1, 24, "console.log("),
    ]


def test_unknown_language_in_rule_is_error(search):
    res = search(
        ALL_FILES,
        [{"id": "n", "kind": "exact", "pattern": "needle", "languages": ["ruby"]}],
    )
    assert res.returncode != 0
    assert res.stdout == b""


@pytest.mark.parametrize("bad", ["js", "c++", "JavaScript", "CPP"])
def test_language_names_must_be_exact(search, bad):
    res = search(
        ALL_FILES,
        [{"id": "n", "kind": "exact", "pattern": "needle", "languages": [bad]}],
    )
    assert res.returncode != 0
    assert res.stdout == b""


# ---------------------------------------------------------------- ordering / paths

def test_ordering_across_languages_by_path_then_position(search):
    files = {
        "src/z.hpp": "needle\n",
        "src/a.mjs": "x needle needle\n",
        "lib/b.cxx": "\nneedle\n",
        "m.py": "needle\n",
    }
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        ml("n", "lib/b.cxx", "cpp", 2, 1, 2, 7, "needle"),
        ml("n", "m.py", "python", 1, 1, 1, 7, "needle"),
        ml("n", "src/a.mjs", "javascript", 1, 3, 1, 9, "needle"),
        ml("n", "src/a.mjs", "javascript", 1, 10, 1, 16, "needle"),
        ml("n", "src/z.hpp", "cpp", 1, 1, 1, 7, "needle"),
    ]


def test_regex_flags_work_for_cpp(search):
    files = {"m.cpp": "/* Begin\nend */\n#INCLUDE <x>\n"}
    rules = [
        {"id": "blk", "kind": "regex", "pattern": r"/\*.*?\*/", "regex_flags": ["s"], "languages": ["cpp"]},
        {"id": "inc", "kind": "regex", "pattern": r"^#include", "regex_flags": ["i", "m"]},
    ]
    res = search(files, rules)
    assert res.returncode == 0, res.stderr
    assert res.matches == [
        ml("blk", "m.cpp", "cpp", 1, 1, 2, 7, "/* Begin\nend */"),
        ml("inc", "m.cpp", "cpp", 3, 1, 3, 9, "#INCLUDE"),
    ]


def test_undecodable_js_file_is_skipped(search):
    files = {"bad.js": b"needle \xff\xfe\n", "good.cjs": "needle\n"}
    res = search(files, [{"id": "n", "kind": "exact", "pattern": "needle"}])
    assert res.returncode == 0, res.stderr
    assert res.matches == [ml("n", "good.cjs", "javascript", 1, 1, 1, 7, "needle")]
