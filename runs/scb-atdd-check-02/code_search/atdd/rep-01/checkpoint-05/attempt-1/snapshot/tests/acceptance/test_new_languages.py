"""Acceptance tests for Rust, Java, Go and Haskell support."""
import pytest

TOKEN_RULE = [{"id": "r", "kind": "exact", "pattern": "TOKEN"}]


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def m(rule_id, file, lang, sl, sc, el, ec, text):
    return {"rule_id": rule_id, "file": file, "language": lang,
            "start": pos(sl, sc), "end": pos(el, ec), "match": text}


def pm(rule_id, file, lang, sl, sc, el, ec, text, captures):
    d = m(rule_id, file, lang, sl, sc, el, ec, text)
    d["captures"] = captures
    return d


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def fx(rule_id, file, lang, sl, sc, el, ec, repl, applied, reason=None):
    return {"event": "fix", "rule_id": rule_id, "file": file, "language": lang,
            "start": pos(sl, sc), "end": pos(el, ec), "replacement": repl,
            "applied": applied, "skipped_reason": reason}


def fix(t):
    return {"kind": "replace", "template": t}


def sel(rule_id, selector, langs=None, **extra):
    r = {"id": rule_id, "kind": "selector", "selector": selector, **extra}
    if langs is not None:
        r["languages"] = langs
    return r


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

SPEC_RULES = [
    {"id": "go-no-log-println", "kind": "pattern", "languages": ["go"],
     "pattern": "log.Println($ARGS)", "fix": fix("logger.Println($ARGS)")},
    {"id": "rust-no-println-macro", "kind": "pattern", "languages": ["rust"],
     "pattern": "println!($MSG)", "fix": fix("log::info!($MSG)")},
    {"id": "java-no-system-out", "kind": "pattern", "languages": ["java"],
     "pattern": "System.out.println($X)", "fix": fix("logger.info($X)")},
    {"id": "hs-avoid-putStrLn", "kind": "pattern", "languages": ["haskell"],
     "pattern": "putStrLn $MSG", "fix": fix("logInfo $MSG")},
]

MAIN_GO = 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n'
MAIN_RS = 'fn main() { println!("hi {}", 42); }\n'
MAIN_JAVA = 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n'
MAIN_HS = 'module Main where\nmain = putStrLn "hi"\n'


def write_spec_repo(runner):
    runner.write("main.go", MAIN_GO)
    runner.write("main.rs", MAIN_RS)
    runner.write("Main.java", MAIN_JAVA)
    runner.write("Main.hs", MAIN_HS)


# Note: the column numbers in the specification example are inconsistent with
# the source text shown (e.g. `putStrLn "hi"` is 13 characters but is listed
# as spanning cols 8..24). The expectations below use the convention used by
# every earlier checkpoint: 1-based columns, exclusive end, computed from the
# actual source text. Files are sorted by path (byte order: uppercase first).
SPEC_DRY_RUN = [
    pm("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'putStrLn "hi"',
       {"$MSG": cap('"hi"', rng(2, 17, 2, 21))}),
    fx("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21,
       'logInfo "hi"', False),
    pm("java-no-system-out", "Main.java", "java", 1, 44, 1, 68,
       'System.out.println("hi")',
       {"$X": cap('"hi"', rng(1, 63, 1, 67))}),
    fx("java-no-system-out", "Main.java", "java", 1, 44, 1, 68,
       'logger.info("hi")', False),
    pm("go-no-log-println", "main.go", "go", 3, 15, 3, 36,
       'log.Println("hi", 42)',
       {"$ARGS": cap('"hi", 42', rng(3, 27, 3, 35))}),
    fx("go-no-log-println", "main.go", "go", 3, 15, 3, 36,
       'logger.Println("hi", 42)', False),
    # Corrected: `println!("hi {}", 42)` is 21 chars from col 13 -> end 34;
    # `"hi {}", 42` is 11 chars from col 22 -> end 33 (exclusive ends).
    pm("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34,
       'println!("hi {}", 42)',
       {"$MSG": cap('"hi {}", 42', rng(1, 22, 1, 33))}),
    fx("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34,
       'log::info!("hi {}", 42)', False),
]


def test_spec_example_dry_run(runner):
    write_spec_repo(runner)
    assert runner.matches(SPEC_RULES, ["--dry-run"]) == SPEC_DRY_RUN
    assert (runner.repo / "main.go").read_text(encoding="utf-8") == MAIN_GO


def test_spec_example_matches_only(runner):
    write_spec_repo(runner)
    expected = [o for o in SPEC_DRY_RUN if "event" not in o]
    assert runner.matches(SPEC_RULES) == expected


def test_spec_example_apply_fixes(runner):
    write_spec_repo(runner)
    out = runner.matches(SPEC_RULES, ["--apply-fixes"])
    expected = []
    for o in SPEC_DRY_RUN:
        o = dict(o)
        if "event" in o:
            o["applied"] = True
        expected.append(o)
    assert out == expected
    r = runner.repo
    assert (r / "main.go").read_text(encoding="utf-8") == \
        'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n'
    assert (r / "main.rs").read_text(encoding="utf-8") == \
        'fn main() { log::info!("hi {}", 42); }\n'
    assert (r / "Main.java").read_text(encoding="utf-8") == \
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n'
    assert (r / "Main.hs").read_text(encoding="utf-8") == \
        'module Main where\nmain = logInfo "hi"\n'
    # Re-running finds nothing more.
    assert runner.matches(SPEC_RULES) == []


# ---------------------------------------------------------------------------
# File discovery / language enum
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ext,lang", [
    (".rs", "rust"), (".java", "java"), (".go", "go"),
    (".hs", "haskell"), (".lhs", "haskell"),
])
def test_new_extension_maps_to_language(runner, ext, lang):
    runner.write("f" + ext, "// TOKEN\n")
    assert runner.matches(TOKEN_RULE) == [m("r", "f" + ext, lang, 1, 4, 1, 9, "TOKEN")]


def test_similar_extensions_not_scanned(runner):
    for name in ["a.rlib", "b.class", "c.jar", "d.gox", "e.hsc", "f.RS",
                 "g.Java", "h.GO", "i.HS", "j.rs.bak", "k.kt", "l.scala"]:
        runner.write(name, "TOKEN\n")
    runner.write("ok.go", "TOKEN\n")
    assert runner.matches(TOKEN_RULE) == [m("r", "ok.go", "go", 1, 1, 1, 6, "TOKEN")]


def test_default_languages_include_new_languages(runner):
    for name in ["a.py", "b.js", "c.cpp", "d.rs", "e.java", "f.go", "g.hs", "h.lhs"]:
        runner.write(name, "TOKEN\n")
    out = runner.matches(TOKEN_RULE)
    assert [(o["file"], o["language"]) for o in out] == [
        ("a.py", "python"), ("b.js", "javascript"), ("c.cpp", "cpp"),
        ("d.rs", "rust"), ("e.java", "java"), ("f.go", "go"),
        ("g.hs", "haskell"), ("h.lhs", "haskell"),
    ]


@pytest.mark.parametrize("langs,expected", [
    (["rust"], ["d.rs"]),
    (["java"], ["e.java"]),
    (["go"], ["f.go"]),
    (["haskell"], ["g.hs", "h.lhs"]),
    (["go", "rust"], ["d.rs", "f.go"]),
    (["python", "java", "haskell"], ["a.py", "e.java", "g.hs", "h.lhs"]),
    (["cpp", "javascript", "python", "rust", "java", "go", "haskell"],
     ["a.py", "b.js", "c.cpp", "d.rs", "e.java", "f.go", "g.hs", "h.lhs"]),
])
def test_languages_filter_new_values(runner, langs, expected):
    for name in ["a.py", "b.js", "c.cpp", "d.rs", "e.java", "f.go", "g.hs", "h.lhs"]:
        runner.write(name, "TOKEN\n")
    out = runner.matches([{"id": "r", "kind": "regex", "pattern": "TOK+EN",
                           "languages": langs}])
    assert [o["file"] for o in out] == expected


@pytest.mark.parametrize("bad", ["Rust", "JAVA", "golang", "hs", "kotlin"])
def test_invalid_language_values_still_rejected(runner, bad):
    runner.write("a.go", "TOKEN\n")
    proc = runner.run([{"id": "r", "kind": "exact", "pattern": "TOKEN",
                        "languages": [bad]}])
    assert proc.returncode != 0


def test_ordering_across_new_language_files(runner):
    runner.write("z/x.go", "TOKEN\n")
    runner.write("A.java", "x TOKEN\n")
    runner.write("m.rs", "TOKEN\n")
    out = runner.matches(TOKEN_RULE)
    assert [(o["file"], o["start"]["col"]) for o in out] == [
        ("A.java", 3), ("m.rs", 1), ("z/x.go", 1)]


# ---------------------------------------------------------------------------
# Pattern rules
# ---------------------------------------------------------------------------

def prule(rule_id, pattern, langs=None, **extra):
    r = {"id": rule_id, "kind": "pattern", "pattern": pattern, **extra}
    if langs is not None:
        r["languages"] = langs
    return r


def test_go_pattern_ignores_strings_and_comments(runner):
    runner.write("a.go", (
        'package main\n'
        'func f() {\n'
        '\t// log.Println(x)\n'
        '\ts := "log.Println(y)"\n'
        '\tlog.Println(z)\n'
        '}\n'))
    out = runner.matches([prule("p", "log.Println($A)", ["go"])])
    assert out == [pm("p", "a.go", "go", 5, 2, 5, 16, "log.Println(z)",
                      {"$A": cap("z", rng(5, 14, 5, 15))})]


def test_java_pattern_repeated_metavariable(runner):
    runner.write("A.java", (
        "class A {\n"
        "  void f() {\n"
        "    foo(a, a);\n"
        "    foo(a, b);\n"
        "  }\n"
        "}\n"))
    out = runner.matches([prule("p", "foo($X, $X)", ["java"])])
    assert out == [pm("p", "A.java", "java", 3, 5, 3, 14, "foo(a, a)",
                      {"$X": cap("a", rng(3, 9, 3, 10), rng(3, 12, 3, 13))})]


def test_rust_pattern_whitespace_insensitive(runner):
    runner.write("a.rs", "fn f() {\n    let v = foo(  1,\n   2 );\n}\n")
    out = runner.matches([prule("p", "foo($A, $B)", ["rust"])])
    # Corrected: the `)` on line 3 ("   2 );") is col 6 -> exclusive end 7.
    assert out == [pm("p", "a.rs", "rust", 2, 13, 3, 7, "foo(  1,\n   2 )",
                      {"$A": cap("1", rng(2, 19, 2, 20)),
                       "$B": cap("2", rng(3, 4, 3, 5))})]


def test_haskell_pattern_skips_comments_and_strings(runner):
    runner.write("M.hs", (
        "module M where\n"
        "-- putStrLn x\n"
        "s = \"putStrLn y\"\n"
        "g = putStrLn z\n"))
    out = runner.matches([prule("p", "putStrLn $M", ["haskell"])])
    assert out == [pm("p", "M.hs", "haskell", 4, 5, 4, 15, "putStrLn z",
                      {"$M": cap("z", rng(4, 14, 4, 15))})]


def test_pattern_language_filter_with_new_languages(runner):
    runner.write("a.go", "package main\nfunc f() { foo(1) }\n")
    runner.write("b.rs", "fn f() { foo(1); }\n")
    runner.write("C.java", "class C { void f() { foo(1); } }\n")
    runner.write("d.py", "foo(1)\n")
    out = runner.matches([prule("p", "foo($A)", ["go", "java"])])
    assert [(o["file"], o["language"], o["match"]) for o in out] == [
        ("C.java", "java", "foo(1)"), ("a.go", "go", "foo(1)")]


def test_pattern_fix_apply_go_unicode(runner):
    p = runner.write("a.go", 'package main\nfunc f() { s := "é"; log.Println(s) }\n')
    out = runner.matches([prule("p", "log.Println($A)", ["go"],
                                fix=fix("logger.Info($A)"))], ["--apply-fixes"])
    assert out == [
        pm("p", "a.go", "go", 2, 22, 2, 36, "log.Println(s)",
           {"$A": cap("s", rng(2, 34, 2, 35))}),
        fx("p", "a.go", "go", 2, 22, 2, 36, "logger.Info(s)", True),
    ]
    assert p.read_text(encoding="utf-8") == \
        'package main\nfunc f() { s := "é"; logger.Info(s) }\n'


# ---------------------------------------------------------------------------
# Selector rules
# ---------------------------------------------------------------------------

def test_selector_return_statement_new_languages(runner):
    runner.write("a.go", "package main\nfunc f() int {\n\treturn 1\n}\n")
    runner.write("B.java", "class B {\n  int f() {\n    return 2;\n  }\n}\n")
    runner.write("c.rs", "fn f() -> i32 {\n    return 3;\n}\n")
    out = runner.matches([sel("ret", "return_statement")])
    assert [(o["file"], o["language"], o["start"]) for o in out] == [
        ("B.java", "java", pos(3, 5)),
        ("a.go", "go", pos(3, 2)),
        ("c.rs", "rust", pos(2, 5)),
    ]
    # Whether a trailing `;` belongs to the node is language-specific.
    assert out[0]["match"].startswith("return 2")
    assert out[1]["match"] == "return 1"
    assert out[2]["match"].startswith("return 3")
    assert all("captures" not in o for o in out)


def test_selector_call_expression_go_nested(runner):
    runner.write("a.go", "package main\nfunc main() { f(g(1)) }\n")
    out = runner.matches([sel("c", "call_expression", ["go"])])
    assert out == [
        m("c", "a.go", "go", 2, 15, 2, 22, "f(g(1))"),
        m("c", "a.go", "go", 2, 17, 2, 21, "g(1)"),
    ]


def test_selector_ignores_strings_and_comments_java(runner):
    runner.write("A.java", (
        "class A {\n"
        "  // f(1)\n"
        "  String s = \"g(2)\";\n"
        "  void m() { h(3); }\n"
        "}\n"))
    out = runner.matches([sel("c", "call_expression", ["java"])])
    assert [(o["start"], o["match"]) for o in out] == [(pos(4, 14), "h(3)")]


def test_selector_function_declaration_rust_and_go(runner):
    runner.write("a.rs", "fn alpha() {}\n\nfn beta() {}\n")
    runner.write("b.go", "package main\n\nfunc gamma() {}\n")
    out = runner.matches([sel("fn", "function_declaration", ["rust", "go"])])
    assert [(o["file"], o["start"]["line"], o["start"]["col"]) for o in out] == [
        ("a.rs", 1, 1), ("a.rs", 3, 1), ("b.go", 3, 1)]


def test_selector_comment_haskell_and_go(runner):
    runner.write("M.hs", "module M where\n-- hello\nx = 1\n")
    runner.write("a.go", "package main\n// world\n")
    out = runner.matches([sel("c", "comment", ["haskell", "go"])])
    assert [(o["file"], o["language"], o["start"], o["match"]) for o in out] == [
        ("M.hs", "haskell", pos(2, 1), "-- hello"),
        ("a.go", "go", pos(2, 1), "// world"),
    ]


def test_selector_string_literal_rust(runner):
    runner.write("a.rs", 'fn main() { let s = "hi"; }\n')
    out = runner.matches([sel("s", "string_literal", ["rust"])])
    assert out == [m("s", "a.rs", "rust", 1, 21, 1, 25, '"hi"')]


def test_selector_fix_java(runner):
    p = runner.write("A.java", "class A { int f() { return g(1); } }\n")
    out = runner.matches([sel("c", "call_expression", ["java"],
                              fix=fix("h($MATCH)"))], ["--apply-fixes"])
    assert out == [
        m("c", "A.java", "java", 1, 28, 1, 32, "g(1)"),
        fx("c", "A.java", "java", 1, 28, 1, 32, "h(g(1))", True),
    ]
    assert p.read_text(encoding="utf-8") == "class A { int f() { return h(g(1)); } }\n"


def test_selector_default_languages_includes_new(runner):
    runner.write("a.py", "def f():\n    return 1\n")
    runner.write("b.go", "package main\nfunc f() int {\n\treturn 1\n}\n")
    out = runner.matches([sel("ret", "return_statement")])
    assert [(o["file"], o["language"]) for o in out] == [
        ("a.py", "python"), ("b.go", "go")]
