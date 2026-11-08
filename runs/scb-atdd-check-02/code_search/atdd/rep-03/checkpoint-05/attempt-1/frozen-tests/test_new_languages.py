"""Acceptance tests for checkpoint 5: Rust, Java, Go and Haskell support.

NOTE on the spec example: its positions are inconsistent with the file
contents and with the exclusive-end, 1-based column convention established in
earlier checkpoints (e.g. `putStrLn "hi"` at col 8 is 13 chars long, so the
exclusive end is col 21, not 24, while its own capture range 17..21 is
consistent). The tests below use positions computed with the established
convention. Also, earlier checkpoints established that a metavariable matches
a single argument only, so the multi-argument call sites from the spec example
(`log.Println("hi", 42)`, `println!("hi {}", 42)`) are replaced with
single-argument calls to avoid relying on contradictory behavior.
"""

import pytest

from conftest import parse_jsonl


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def mline(rule_id, file, lang, s, e, text, captures=None):
    d = {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(*s),
        "end": pos(*e),
        "match": text,
    }
    if captures is not None:
        d["captures"] = captures
    return d


def fline(rule_id, file, lang, s, e, replacement, applied, skipped=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(*s),
        "end": pos(*e),
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped,
    }


def read(tmp_path, rel):
    return (tmp_path / "repo" / rel).read_bytes().decode("utf-8")


def run_ok(run_search, files, rules, extra=None):
    proc = run_search(files, rules, extra)
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


SPEC_RULES = [
    {
        "id": "go-no-log-println",
        "kind": "pattern",
        "languages": ["go"],
        "pattern": "log.Println($ARGS)",
        "fix": {"kind": "replace", "template": "logger.Println($ARGS)"},
    },
    {
        "id": "rust-no-println-macro",
        "kind": "pattern",
        "languages": ["rust"],
        "pattern": "println!($MSG)",
        "fix": {"kind": "replace", "template": "log::info!($MSG)"},
    },
    {
        "id": "java-no-system-out",
        "kind": "pattern",
        "languages": ["java"],
        "pattern": "System.out.println($X)",
        "fix": {"kind": "replace", "template": "logger.info($X)"},
    },
    {
        "id": "hs-avoid-putStrLn",
        "kind": "pattern",
        "languages": ["haskell"],
        "pattern": "putStrLn $MSG",
        "fix": {"kind": "replace", "template": "logInfo $MSG"},
    },
]

MAIN_GO = 'package main\nimport "log"\nfunc main() { log.Println("hi") }\n'
MAIN_RS = 'fn main() { println!("hi"); }\n'
MAIN_JAVA = 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n'
MAIN_HS = 'module Main where\nmain = putStrLn "hi"\n'

SPEC_FILES = {
    "main.go": MAIN_GO,
    "main.rs": MAIN_RS,
    "Main.java": MAIN_JAVA,
    "Main.hs": MAIN_HS,
}

HS_MATCH = mline(
    "hs-avoid-putStrLn", "Main.hs", "haskell", (2, 8), (2, 21), 'putStrLn "hi"',
    {"$MSG": cap('"hi"', rng(2, 17, 2, 21))},
)
JAVA_MATCH = mline(
    "java-no-system-out", "Main.java", "java", (1, 44), (1, 68),
    'System.out.println("hi")',
    {"$X": cap('"hi"', rng(1, 63, 1, 67))},
)
GO_MATCH = mline(
    "go-no-log-println", "main.go", "go", (3, 15), (3, 32), 'log.Println("hi")',
    {"$ARGS": cap('"hi"', rng(3, 27, 3, 31))},
)
RS_MATCH = mline(
    "rust-no-println-macro", "main.rs", "rust", (1, 13), (1, 27), 'println!("hi")',
    {"$MSG": cap('"hi"', rng(1, 22, 1, 26))},
)


def spec_expected(applied):
    # Sorted by file path (code point order): "Main.hs" < "Main.java" <
    # "main.go" < "main.rs"; each fix event follows its match.
    return [
        HS_MATCH,
        fline("hs-avoid-putStrLn", "Main.hs", "haskell", (2, 8), (2, 21),
              'logInfo "hi"', applied),
        JAVA_MATCH,
        fline("java-no-system-out", "Main.java", "java", (1, 44), (1, 68),
              'logger.info("hi")', applied),
        GO_MATCH,
        fline("go-no-log-println", "main.go", "go", (3, 15), (3, 32),
              'logger.Println("hi")', applied),
        RS_MATCH,
        fline("rust-no-println-macro", "main.rs", "rust", (1, 13), (1, 27),
              'log::info!("hi")', applied),
    ]


# ---------------------------------------------------------------- spec example


def test_spec_example_no_flag(run_search, tmp_path):
    out = run_ok(run_search, SPEC_FILES, SPEC_RULES)
    assert out == [HS_MATCH, JAVA_MATCH, GO_MATCH, RS_MATCH]
    for rel, content in SPEC_FILES.items():
        assert read(tmp_path, rel) == content


def test_spec_example_dry_run(run_search, tmp_path):
    out = run_ok(run_search, SPEC_FILES, SPEC_RULES, ["--dry-run"])
    assert out == spec_expected(False)
    for rel, content in SPEC_FILES.items():
        assert read(tmp_path, rel) == content


def test_spec_example_apply_fixes(run_search, tmp_path):
    out = run_ok(run_search, SPEC_FILES, SPEC_RULES, ["--apply-fixes"])
    assert out == spec_expected(True)
    assert read(tmp_path, "main.go") == (
        'package main\nimport "log"\nfunc main() { logger.Println("hi") }\n'
    )
    assert read(tmp_path, "main.rs") == 'fn main() { log::info!("hi"); }\n'
    assert read(tmp_path, "Main.java") == (
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n'
    )
    assert read(tmp_path, "Main.hs") == 'module Main where\nmain = logInfo "hi"\n'


# ---------------------------------------------------------------- discovery


@pytest.mark.parametrize(
    "filename,lang",
    [
        ("a.rs", "rust"),
        ("a.java", "java"),
        ("a.go", "go"),
        ("a.hs", "haskell"),
        ("a.lhs", "haskell"),
        ("sub/dir/b.rs", "rust"),
    ],
)
def test_new_extension_maps_to_language(run_search, filename, lang):
    out = run_ok(
        run_search, {filename: "x TOKEN\n"},
        [{"id": "t", "kind": "exact", "pattern": "TOKEN"}],
    )
    assert out == [mline("t", filename, lang, (1, 3), (1, 8), "TOKEN")]


def test_similar_but_unlisted_extensions_not_scanned(run_search):
    files = {
        "a.rlib": "TOKEN\n",
        "b.class": "TOKEN\n",
        "c.jar": "TOKEN\n",
        "d.golang": "TOKEN\n",
        "e.mod": "TOKEN\n",
        "f.kt": "TOKEN\n",
        "g.hsc": "TOKEN\n",
        "h.cabal": "TOKEN\n",
        "i.rs.bak": "TOKEN\n",
        "j.RS": "TOKEN\n",
        "ok.go": "TOKEN\n",
    }
    out = run_ok(run_search, files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert out == [mline("t", "ok.go", "go", (1, 1), (1, 6), "TOKEN")]


def test_rule_without_languages_applies_to_all_seven(run_search):
    files = {
        "a.py": "foo\n",
        "b.js": "foo\n",
        "c.cpp": "foo\n",
        "d.rs": "foo\n",
        "e.java": "foo\n",
        "f.go": "foo\n",
        "g.hs": "foo\n",
        "h.lhs": "foo\n",
    }
    out = run_ok(run_search, files, [{"id": "f", "kind": "exact", "pattern": "foo"}])
    assert out == [
        mline("f", "a.py", "python", (1, 1), (1, 4), "foo"),
        mline("f", "b.js", "javascript", (1, 1), (1, 4), "foo"),
        mline("f", "c.cpp", "cpp", (1, 1), (1, 4), "foo"),
        mline("f", "d.rs", "rust", (1, 1), (1, 4), "foo"),
        mline("f", "e.java", "java", (1, 1), (1, 4), "foo"),
        mline("f", "f.go", "go", (1, 1), (1, 4), "foo"),
        mline("f", "g.hs", "haskell", (1, 1), (1, 4), "foo"),
        mline("f", "h.lhs", "haskell", (1, 1), (1, 4), "foo"),
    ]


@pytest.mark.parametrize(
    "languages,expected_files",
    [
        (["rust"], ["d.rs"]),
        (["java"], ["e.java"]),
        (["go"], ["f.go"]),
        (["haskell"], ["g.hs", "h.lhs"]),
        (["go", "rust"], ["d.rs", "f.go"]),
        (["python", "java", "haskell"], ["a.py", "e.java", "g.hs", "h.lhs"]),
    ],
)
def test_languages_filter_new_languages(run_search, languages, expected_files):
    files = {
        "a.py": "foo\n",
        "b.js": "foo\n",
        "c.cpp": "foo\n",
        "d.rs": "foo\n",
        "e.java": "foo\n",
        "f.go": "foo\n",
        "g.hs": "foo\n",
        "h.lhs": "foo\n",
    }
    rules = [{"id": "f", "kind": "regex", "pattern": "fo+", "languages": languages}]
    out = run_ok(run_search, files, rules)
    assert [o["file"] for o in out] == expected_files


@pytest.mark.parametrize(
    "bad", ["Rust", "JAVA", "golang", "Go", "hs", "Haskell", "kotlin", "rs"]
)
def test_unknown_language_variants_rejected(run_search, bad):
    proc = run_search(
        {"a.go": "foo\n"},
        [{"id": "f", "kind": "exact", "pattern": "foo", "languages": [bad]}],
    )
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_non_ascii_columns_in_new_languages(run_search):
    files = {
        "a.go": 'var s = "éé"; target()\n',
        "b.rs": 'let s = "ü"; target();\n',
        "c.java": 'String s = "日本"; target();\n',
        "d.hs": 's = "ö" ++ target\n',
    }
    out = run_ok(run_search, files, [{"id": "r", "kind": "exact", "pattern": "target"}])
    assert out == [
        mline("r", "a.go", "go", (1, 15), (1, 21), "target"),
        mline("r", "b.rs", "rust", (1, 14), (1, 20), "target"),
        mline("r", "c.java", "java", (1, 18), (1, 24), "target"),
        mline("r", "d.hs", "haskell", (1, 12), (1, 18), "target"),
    ]


# ---------------------------------------------------------------- patterns


def test_go_pattern_ignores_comments_and_strings(run_search):
    src = (
        "package main\n"
        "// log.Println(x)\n"
        'var s = "log.Println(y)"\n'
        "func f() {\n"
        "\tlog.Println(z)\n"
        "}\n"
    )
    rules = [{"id": "p", "kind": "pattern", "pattern": "log.Println($A)",
              "languages": ["go"]}]
    out = run_ok(run_search, {"a.go": src}, rules)
    assert out == [
        mline("p", "a.go", "go", (5, 2), (5, 16), "log.Println(z)",
              {"$A": cap("z", rng(5, 14, 5, 15))}),
    ]


def test_java_pattern_ignores_comments_and_strings(run_search):
    src = (
        "class A {\n"
        "  // System.out.println(a);\n"
        '  String s = "System.out.println(b)";\n'
        "  void f() { System.out.println(c + 1); }\n"
        "}\n"
    )
    rules = [{"id": "p", "kind": "pattern", "pattern": "System.out.println($A)",
              "languages": ["java"]}]
    out = run_ok(run_search, {"A.java": src}, rules)
    assert out == [
        mline("p", "A.java", "java", (4, 14), (4, 39), "System.out.println(c + 1)",
              {"$A": cap("c + 1", rng(4, 33, 4, 38))}),
    ]


def test_rust_pattern_function_call_whitespace_insensitive(run_search):
    src = "fn main() {\n    let v = compute(  a + b  );\n    // compute(x)\n}\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "compute($A)",
              "languages": ["rust"]}]
    out = run_ok(run_search, {"m.rs": src}, rules)
    assert out == [
        mline("p", "m.rs", "rust", (2, 13), (2, 31), "compute(  a + b  )",
              {"$A": cap("a + b", rng(2, 23, 2, 28))}),
    ]


def test_repeated_metavariable_in_go_and_java(run_search):
    files = {
        "a.go": "package main\nfunc f() bool { return x == x || x == y }\n",
        "B.java": "class B { boolean f() { return a == b || q == q; } }\n",
    }
    rules = [{"id": "same", "kind": "pattern", "pattern": "$A == $A",
              "languages": ["go", "java"]}]
    out = run_ok(run_search, files, rules)
    assert out == [
        mline("same", "B.java", "java", (1, 42), (1, 48), "q == q",
              {"$A": cap("q", rng(1, 42, 1, 43), rng(1, 47, 1, 48))}),
        mline("same", "a.go", "go", (2, 24), (2, 30), "x == x",
              {"$A": cap("x", rng(2, 24, 2, 25), rng(2, 29, 2, 30))}),
    ]


def test_haskell_pattern_no_match_on_other_function(run_search):
    src = 'module M where\nf = putStr "a"\ng = putStrLn "b"\n'
    rules = [SPEC_RULES[3]]
    out = run_ok(run_search, {"M.hs": src}, rules)
    assert out == [
        mline("hs-avoid-putStrLn", "M.hs", "haskell", (3, 5), (3, 17), 'putStrLn "b"',
              {"$MSG": cap('"b"', rng(3, 14, 3, 17))}),
    ]


def test_pattern_language_restricted_not_applied_to_other_new_languages(run_search):
    files = {
        "a.go": "package main\nfunc f() { foo(1) }\n",
        "b.rs": "fn f() { foo(1); }\n",
        "C.java": "class C { void f() { foo(1); } }\n",
    }
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($A)",
              "languages": ["rust"]}]
    out = run_ok(run_search, files, rules)
    assert [(o["file"], o["language"], o["start"]) for o in out] == [
        ("b.rs", "rust", pos(1, 10)),
    ]


# ---------------------------------------------------------------- selectors


def test_selector_comment_new_languages(run_search):
    files = {
        "a.go": "package main // hi\n",
        "b.rs": "// note\nfn f() {}\n",
        "C.java": "class C {} // x\n",
        "d.hs": "-- top\nmain = return ()\n",
    }
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    out = run_ok(run_search, files, rules)
    assert out == [
        mline("c", "C.java", "java", (1, 12), (1, 16), "// x"),
        mline("c", "a.go", "go", (1, 14), (1, 19), "// hi"),
        mline("c", "b.rs", "rust", (1, 1), (1, 8), "// note"),
        mline("c", "d.hs", "haskell", (1, 1), (1, 7), "-- top"),
    ]


def test_selector_return_statement_java_and_go(run_search):
    files = {
        "a.go": "package main\nfunc f() int {\n\treturn 1\n}\n",
        "B.java": "class B {\n  int g() {\n    return 2;\n  }\n}\n",
    }
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["go", "java"]}]
    out = run_ok(run_search, files, rules)
    assert out == [
        mline("ret", "B.java", "java", (3, 5), (3, 14), "return 2;"),
        mline("ret", "a.go", "go", (3, 2), (3, 10), "return 1"),
    ]


def test_selector_languages_filter_new_languages(run_search):
    files = {
        "a.go": "package main // hi\n",
        "b.rs": "// note\n",
        "c.py": "# py\n",
    }
    rules = [{"id": "c", "kind": "selector", "selector": "comment",
              "languages": ["rust"]}]
    out = run_ok(run_search, files, rules)
    assert out == [mline("c", "b.rs", "rust", (1, 1), (1, 8), "// note")]


def test_selector_with_fix_apply_go(run_search, tmp_path):
    src = "package main\nfunc f() int {\n\treturn 1\n}\n"
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["go"], "fix": {"kind": "replace", "template": "return 0"}}]
    out = run_ok(run_search, {"a.go": src}, rules, ["--apply-fixes"])
    assert [o.get("event") for o in out] == [None, "fix"]
    assert out[1] == fline("ret", "a.go", "go", (3, 2), (3, 10), "return 0", True)
    assert read(tmp_path, "a.go") == "package main\nfunc f() int {\n\treturn 0\n}\n"
