"""Acceptance tests for Rust, Java, Go and Haskell support (checkpoint 5)."""
import pytest


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def locate(src, text, occurrence=0):
    """Return (start, end) positions (1-based line/col, end exclusive) of text in src."""
    idx = -1
    for _ in range(occurrence + 1):
        idx = src.index(text, idx + 1)
    def p(offset):
        before = src[:offset]
        line = before.count("\n") + 1
        col = offset - (before.rfind("\n") + 1) + 1
        return pos(line, col)
    return p(idx), p(idx + len(text))


def mt(rule_id, file, lang, src, text, occurrence=0, captures=None):
    s, e = locate(src, text, occurrence)
    d = {"rule_id": rule_id, "file": file, "language": lang, "start": s, "end": e,
         "match": text}
    if captures is not None:
        d["captures"] = captures
    return d


def fx(rule_id, file, lang, src, text, replacement, applied, occurrence=0, skipped=None):
    s, e = locate(src, text, occurrence)
    return {"event": "fix", "rule_id": rule_id, "file": file, "language": lang,
            "start": s, "end": e, "replacement": replacement, "applied": applied,
            "skipped_reason": skipped}


def capr(src, text, occurrence=0):
    s, e = locate(src, text, occurrence)
    return cap(text, {"start": s, "end": e})


# ------------------------------------------------------------------ spec example

SPEC_RULES = [
    {"id": "go-no-log-println", "kind": "pattern", "languages": ["go"],
     "pattern": "log.Println($ARGS)",
     "fix": {"kind": "replace", "template": "logger.Println($ARGS)"}},
    {"id": "rust-no-println-macro", "kind": "pattern", "languages": ["rust"],
     "pattern": "println!($MSG)",
     "fix": {"kind": "replace", "template": "log::info!($MSG)"}},
    {"id": "java-no-system-out", "kind": "pattern", "languages": ["java"],
     "pattern": "System.out.println($X)",
     "fix": {"kind": "replace", "template": "logger.info($X)"}},
    {"id": "hs-avoid-putStrLn", "kind": "pattern", "languages": ["haskell"],
     "pattern": "putStrLn $MSG",
     "fix": {"kind": "replace", "template": "logInfo $MSG"}},
]

GO_SRC = 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n'
RS_SRC = 'fn main() { println!("hi {}", 42); }\n'
JAVA_SRC = 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n'
HS_SRC = 'module Main where\nmain = putStrLn "hi"\n'


def write_spec_tree(runner):
    return {
        "main.go": runner.write("main.go", GO_SRC),
        "main.rs": runner.write("main.rs", RS_SRC),
        "Main.java": runner.write("Main.java", JAVA_SRC),
        "Main.hs": runner.write("Main.hs", HS_SRC),
    }


def strip_capture_ranges(results):
    out = []
    for r in results:
        r = dict(r)
        if "captures" in r:
            r["captures"] = {k: v["text"] for k, v in r["captures"].items()}
        out.append(r)
    return out


def spec_expected(applied):
    # Capture ranges are checked separately; here capture texts only.
    return [
        mt("hs-avoid-putStrLn", "Main.hs", "haskell", HS_SRC, 'putStrLn "hi"',
           captures={"$MSG": '"hi"'}),
        fx("hs-avoid-putStrLn", "Main.hs", "haskell", HS_SRC, 'putStrLn "hi"',
           'logInfo "hi"', applied),
        mt("java-no-system-out", "Main.java", "java", JAVA_SRC,
           'System.out.println("hi")', captures={"$X": '"hi"'}),
        fx("java-no-system-out", "Main.java", "java", JAVA_SRC,
           'System.out.println("hi")', 'logger.info("hi")', applied),
        mt("go-no-log-println", "main.go", "go", GO_SRC, 'log.Println("hi", 42)',
           captures={"$ARGS": '"hi", 42'}),
        fx("go-no-log-println", "main.go", "go", GO_SRC, 'log.Println("hi", 42)',
           'logger.Println("hi", 42)', applied),
        mt("rust-no-println-macro", "main.rs", "rust", RS_SRC, 'println!("hi {}", 42)',
           captures={"$MSG": '"hi {}", 42'}),
        fx("rust-no-println-macro", "main.rs", "rust", RS_SRC, 'println!("hi {}", 42)',
           'log::info!("hi {}", 42)', applied),
    ]


def test_spec_example_dry_run(runner):
    paths = write_spec_tree(runner)
    res = runner.matches(SPEC_RULES, ["--dry-run"])
    assert strip_capture_ranges(res) == spec_expected(False)
    assert paths["main.go"].read_text(encoding="utf-8") == GO_SRC
    assert paths["main.rs"].read_text(encoding="utf-8") == RS_SRC
    assert paths["Main.java"].read_text(encoding="utf-8") == JAVA_SRC
    assert paths["Main.hs"].read_text(encoding="utf-8") == HS_SRC


def test_spec_example_single_element_capture_ranges(runner):
    write_spec_tree(runner)
    res = runner.matches(SPEC_RULES)
    by_rule = {r["rule_id"]: r for r in res}
    assert by_rule["java-no-system-out"]["captures"] == {
        "$X": capr(JAVA_SRC, '"hi"')}
    assert by_rule["hs-avoid-putStrLn"]["captures"] == {
        "$MSG": capr(HS_SRC, '"hi"')}


def test_spec_example_apply_fixes(runner):
    paths = write_spec_tree(runner)
    res = runner.matches(SPEC_RULES, ["--apply-fixes"])
    assert strip_capture_ranges(res) == spec_expected(True)
    assert paths["main.go"].read_text(encoding="utf-8") == (
        'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n')
    assert paths["main.rs"].read_text(encoding="utf-8") == (
        'fn main() { log::info!("hi {}", 42); }\n')
    assert paths["Main.java"].read_text(encoding="utf-8") == (
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n')
    assert paths["Main.hs"].read_text(encoding="utf-8") == (
        'module Main where\nmain = logInfo "hi"\n')


# ------------------------------------------------------------- file discovery

@pytest.mark.parametrize(
    "ext,lang",
    [(".rs", "rust"), (".java", "java"), (".go", "go"), (".hs", "haskell"),
     (".lhs", "haskell")],
)
def test_new_extensions_scanned(runner, ext, lang):
    runner.write("f" + ext, "-- needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert res == [{"rule_id": "r", "file": "f" + ext, "language": lang,
                    "start": pos(1, 4), "end": pos(1, 10), "match": "needle"}]


def test_unlisted_extensions_still_not_scanned(runner):
    for name in ["a.kt", "b.scala", "c.rlib", "d.class", "e.hsc", "f.mod", "g.gox",
                 "h.jav", "i.RS", "j.Go"]:
        runner.write(name, "needle\n")
    runner.write("ok.go", "needle\n")
    res = runner.matches([{"id": "r", "kind": "exact", "pattern": "needle"}])
    assert [(r["file"], r["language"]) for r in res] == [("ok.go", "go")]


def test_default_languages_cover_all_seven(runner):
    files = {"a.py": "python", "b.js": "javascript", "c.cpp": "cpp", "d.rs": "rust",
             "e.java": "java", "f.go": "go", "g.hs": "haskell"}
    for name in files:
        runner.write(name, "needle\n")
    res = runner.matches([{"id": "r", "kind": "regex", "pattern": "needle"}])
    assert [(r["file"], r["language"]) for r in res] == sorted(files.items())


@pytest.mark.parametrize(
    "langs,expected",
    [
        (["rust"], ["d.rs"]),
        (["java"], ["e.java"]),
        (["go"], ["f.go"]),
        (["haskell"], ["g.hs", "h.lhs"]),
        (["go", "rust"], ["d.rs", "f.go"]),
        (["python", "java", "haskell"], ["a.py", "e.java", "g.hs", "h.lhs"]),
    ],
)
def test_languages_filter_new_values(runner, langs, expected):
    for name in ["a.py", "b.js", "c.cpp", "d.rs", "e.java", "f.go", "g.hs", "h.lhs"]:
        runner.write(name, "needle\n")
    res = runner.matches(
        [{"id": "r", "kind": "exact", "pattern": "needle", "languages": langs}])
    assert [r["file"] for r in res] == expected


@pytest.mark.parametrize("bad", ["Rust", "JAVA", "golang", "hs", "kotlin"])
def test_language_values_case_sensitive_and_unknown_rejected(runner, bad):
    runner.write("a.go", "needle\n")
    proc = runner.run(
        [{"id": "r", "kind": "exact", "pattern": "needle", "languages": [bad]}])
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_sorting_across_new_languages(runner):
    runner.write("z.hs", "foo\n")
    runner.write("B.java", "x foo\n")
    runner.write("a/m.go", "foo foo\n")
    runner.write("a.rs", "foo\n")
    rules = [{"id": "b", "kind": "exact", "pattern": "foo"},
             {"id": "a", "kind": "regex", "pattern": "fo+"}]
    res = runner.matches(rules)
    assert [(r["file"], r["language"], r["start"]["col"], r["rule_id"]) for r in res] == [
        ("B.java", "java", 3, "a"), ("B.java", "java", 3, "b"),
        ("a.rs", "rust", 1, "a"), ("a.rs", "rust", 1, "b"),
        ("a/m.go", "go", 1, "a"), ("a/m.go", "go", 1, "b"),
        ("a/m.go", "go", 5, "a"), ("a/m.go", "go", 5, "b"),
        ("z.hs", "haskell", 1, "a"), ("z.hs", "haskell", 1, "b"),
    ]


# ------------------------------------------------------------- pattern rules

def test_go_pattern_single_argument_exact_output(runner):
    src = 'package main\n\nfunc main() {\n\tlog.Println(x)\n\tfmt.Println(x)\n}\n'
    runner.write("m.go", src)
    rules = [{"id": "g", "kind": "pattern", "pattern": "log.Println($A)",
              "languages": ["go"]}]
    assert runner.matches(rules) == [
        mt("g", "m.go", "go", src, "log.Println(x)", captures={"$A": capr(src, "x")}),
    ]


def test_go_pattern_repeated_metavariable(runner):
    src = 'package main\n\nfunc main() {\n\tf(a, a)\n\tf(a, b)\n}\n'
    runner.write("m.go", src)
    rules = [{"id": "g", "kind": "pattern", "pattern": "f($X, $X)", "languages": ["go"]}]
    assert runner.matches(rules) == [
        mt("g", "m.go", "go", src, "f(a, a)",
           captures={"$X": cap("a", rng(4, 4, 4, 5), rng(4, 7, 4, 8))}),
    ]


def test_java_pattern_ignores_comments_and_strings(runner):
    src = (
        "class A {\n"
        "  void f() {\n"
        "    // System.out.println(x);\n"
        "    String s = \"System.out.println(y)\";\n"
        "    System.out.println(  z  );\n"
        "  }\n"
        "}\n"
    )
    runner.write("A.java", src)
    rules = [{"id": "j", "kind": "pattern", "pattern": "System.out.println($X)",
              "languages": ["java"]}]
    assert runner.matches(rules) == [
        mt("j", "A.java", "java", src, "System.out.println(  z  )",
           captures={"$X": cap("z", rng(5, 26, 5, 27))}),
    ]


def test_rust_macro_pattern_single_argument(runner):
    src = 'fn main() {\n    println!("a");\n    eprintln!("b");\n}\n'
    runner.write("m.rs", src)
    rules = [{"id": "r", "kind": "pattern", "pattern": "println!($MSG)",
              "languages": ["rust"]}]
    assert runner.matches(rules) == [
        mt("r", "m.rs", "rust", src, 'println!("a")', captures={"$MSG": capr(src, '"a"')}),
    ]


def test_rust_function_call_pattern(runner):
    src = "fn main() {\n    let v = compute(1, 2);\n    other(1, 2);\n}\n"
    runner.write("m.rs", src)
    rules = [{"id": "r", "kind": "pattern", "pattern": "compute($A, $B)",
              "languages": ["rust"]}]
    assert runner.matches(rules) == [
        mt("r", "m.rs", "rust", src, "compute(1, 2)",
           captures={"$A": cap("1", rng(2, 21, 2, 22)), "$B": cap("2", rng(2, 24, 2, 25))}),
    ]


def test_haskell_application_pattern(runner):
    src = 'module M where\n\nf x = putStrLn (show x)\ng = print 1\n-- putStrLn "no"\n'
    runner.write("M.hs", src)
    rules = [{"id": "h", "kind": "pattern", "pattern": "putStrLn $MSG",
              "languages": ["haskell"]}]
    assert runner.matches(rules) == [
        mt("h", "M.hs", "haskell", src, "putStrLn (show x)",
           captures={"$MSG": capr(src, "(show x)")}),
    ]


def test_pattern_language_filter_excludes_other_new_languages(runner):
    runner.write("a.go", "package main\nfunc main() { foo(1) }\n")
    runner.write("b.java", "class B { void m() { foo(1); } }\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($X)", "languages": ["java"]}]
    res = runner.matches(rules)
    assert [(r["file"], r["language"], r["match"]) for r in res] == [
        ("b.java", "java", "foo(1)")]


def test_pattern_default_languages_include_new_ones(runner):
    runner.write("a.go", "package main\nfunc main() { foo(1) }\n")
    runner.write("b.java", "class B { void m() { foo(2); } }\n")
    runner.write("c.rs", "fn main() { foo(3); }\n")
    runner.write("d.py", "foo(4)\n")
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($X)"}]
    res = runner.matches(rules)
    assert [(r["file"], r["language"], r["match"], r["captures"]["$X"]["text"])
            for r in res] == [
        ("a.go", "go", "foo(1)", "1"),
        ("b.java", "java", "foo(2)", "2"),
        ("c.rs", "rust", "foo(3)", "3"),
        ("d.py", "python", "foo(4)", "4"),
    ]


@pytest.mark.parametrize("lang", ["go", "java", "rust"])
def test_invalid_pattern_snippet_rejected(runner, lang):
    runner.write("a.go", "package main\n")
    proc = runner.run([{"id": "p", "kind": "pattern", "pattern": "foo((($X",
                        "languages": [lang]}])
    assert proc.returncode != 0
    assert proc.stdout == b""


# ------------------------------------------------------------- selector rules

def test_selector_return_statement_java_and_go(runner):
    jsrc = "class A {\n  int f() {\n    return 1;\n  }\n}\n"
    gsrc = "package main\n\nfunc f() int {\n\treturn 2\n}\n"
    runner.write("A.java", jsrc)
    runner.write("f.go", gsrc)
    rules = [{"id": "s", "kind": "selector", "selector": "return_statement",
              "languages": ["java", "go"]}]
    assert runner.matches(rules) == [
        mt("s", "A.java", "java", jsrc, "return 1;"),
        mt("s", "f.go", "go", gsrc, "return 2"),
    ]


def test_selector_comment_in_new_languages(runner):
    runner.write("a.go", "package main // pkg\n")
    runner.write("b.hs", "x = 1 -- note\n")
    runner.write("c.java", "class C {} /* blk */\n")
    runner.write("d.rs", "fn main() {} /* rs */\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment",
              "languages": ["go", "haskell", "java", "rust"]}]
    res = runner.matches(rules)
    assert [(r["file"], r["language"], r["match"].rstrip("\n")) for r in res] == [
        ("a.go", "go", "// pkg"),
        ("b.hs", "haskell", "-- note"),
        ("c.java", "java", "/* blk */"),
        ("d.rs", "rust", "/* rs */"),
    ]
    assert [r["start"] for r in res] == [pos(1, 14), pos(1, 7), pos(1, 12), pos(1, 14)]


def test_selector_fix_in_go_applied(runner):
    src = "package main\n\nfunc f() int {\n\treturn 2\n}\n"
    path = runner.write("f.go", src)
    rules = [{"id": "s", "kind": "selector", "selector": "return_statement",
              "languages": ["go"], "fix": {"kind": "replace", "template": "return 0"}}]
    assert runner.matches(rules, ["--apply-fixes"]) == [
        mt("s", "f.go", "go", src, "return 2"),
        fx("s", "f.go", "go", src, "return 2", "return 0", True),
    ]
    assert path.read_text(encoding="utf-8") == "package main\n\nfunc f() int {\n\treturn 0\n}\n"


@pytest.mark.parametrize("lang", ["rust", "java", "go", "haskell"])
def test_selector_unknown_node_rejected_for_new_languages(runner, lang):
    runner.write("a.go", "package main\n")
    proc = runner.run([{"id": "s", "kind": "selector", "selector": "banana",
                        "languages": [lang]}])
    assert proc.returncode != 0
    assert proc.stdout == b""
