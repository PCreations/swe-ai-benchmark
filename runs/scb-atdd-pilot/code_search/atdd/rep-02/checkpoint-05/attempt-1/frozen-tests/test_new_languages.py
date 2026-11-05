"""Acceptance tests for checkpoint 5: Rust, Java, Go and Haskell support.

Note: the spec example's column numbers are marked "shortened for clarity" and
several are inconsistent with the 1-based, exclusive-end columns used by every
previous checkpoint (e.g. Go `log.Println` starts at col 15, not 14, since
`func main() { ` is 14 characters). These tests use the consistent values; the
Haskell example values (which are consistent except for the end col) are kept.
"""
import pytest

from conftest import parse_jsonl


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def ok(proc):
    assert proc.returncode == 0, proc.stderr
    return parse_jsonl(proc.stdout)


def match(rule_id, file, language, sl, sc, el, ec, text, captures=None):
    d = {
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
    }
    if captures is not None:
        d["captures"] = captures
    return d


def fix(rule_id, file, language, sl, sc, el, ec, replacement, applied=False,
        skipped_reason=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": language,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped_reason,
    }


def cap(text, *ranges):
    return {"text": text, "ranges": [rng(*r) for r in ranges]}


def read(root, rel):
    return (root / rel).read_bytes().decode("utf-8")


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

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

SPEC_FILES = {
    "main.go": 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n',
    "main.rs": 'fn main() { println!("hi {}", 42); }\n',
    "Main.java": 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n',
    "Main.hs": 'module Main where\nmain = putStrLn "hi"\n',
}


def spec_expected(applied):
    return [
        match("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'putStrLn "hi"',
              {"$MSG": cap('"hi"', (2, 17, 2, 21))}),
        fix("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'logInfo "hi"', applied),
        match("java-no-system-out", "Main.java", "java", 1, 44, 1, 68,
              'System.out.println("hi")', {"$X": cap('"hi"', (1, 63, 1, 67))}),
        fix("java-no-system-out", "Main.java", "java", 1, 44, 1, 68,
            'logger.info("hi")', applied),
        match("go-no-log-println", "main.go", "go", 3, 15, 3, 36,
              'log.Println("hi", 42)', {"$ARGS": cap('"hi", 42', (3, 27, 3, 35))}),
        fix("go-no-log-println", "main.go", "go", 3, 15, 3, 36,
            'logger.Println("hi", 42)', applied),
        match("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34,
              'println!("hi {}", 42)', {"$MSG": cap('"hi {}", 42', (1, 22, 1, 33))}),
        fix("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34,
            'log::info!("hi {}", 42)', applied),
    ]


def test_spec_example_dry_run(runner):
    root = runner.make_tree(SPEC_FILES)
    proc = runner.run(root, runner.write_rules(SPEC_RULES), ["--dry-run"])
    assert ok(proc) == spec_expected(False)
    for rel, content in SPEC_FILES.items():
        assert read(root, rel) == content


def test_spec_example_apply_fixes(runner):
    root = runner.make_tree(SPEC_FILES)
    proc = runner.run(root, runner.write_rules(SPEC_RULES), ["--apply-fixes"])
    assert ok(proc) == spec_expected(True)
    assert read(root, "main.go") == (
        'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n')
    assert read(root, "main.rs") == 'fn main() { log::info!("hi {}", 42); }\n'
    assert read(root, "Main.java") == (
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n')
    assert read(root, "Main.hs") == 'module Main where\nmain = logInfo "hi"\n'


def test_spec_example_without_flag_prints_only_matches(runner):
    root = runner.make_tree(SPEC_FILES)
    proc = runner.run(root, runner.write_rules(SPEC_RULES))
    assert ok(proc) == [e for e in spec_expected(False) if "event" not in e]


# --------------------------------------------------------------------------
# File discovery / language field
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "filename,language",
    [
        ("a.rs", "rust"),
        ("A.java", "java"),
        ("a.go", "go"),
        ("A.hs", "haskell"),
        ("A.lhs", "haskell"),
    ],
)
def test_new_extensions_map_to_language(runner, filename, language):
    proc = runner.search({filename: "TOKEN\n"}, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [match("t", filename, language, 1, 1, 1, 6, "TOKEN")]


def test_rule_without_languages_applies_to_all_seven_languages(runner):
    files = {
        "a.py": "TOKEN\n",
        "b.js": "TOKEN\n",
        "c.cpp": "TOKEN\n",
        "d.rs": "TOKEN\n",
        "e.java": "TOKEN\n",
        "f.go": "TOKEN\n",
        "g.hs": "TOKEN\n",
        "h.lhs": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert [(o["file"], o["language"]) for o in ok(proc)] == [
        ("a.py", "python"),
        ("b.js", "javascript"),
        ("c.cpp", "cpp"),
        ("d.rs", "rust"),
        ("e.java", "java"),
        ("f.go", "go"),
        ("g.hs", "haskell"),
        ("h.lhs", "haskell"),
    ]


def test_similar_but_unsupported_extensions_ignored(runner):
    files = {
        "keep.go": "TOKEN\n",
        "a.kt": "TOKEN\n",
        "b.class": "TOKEN\n",
        "c.rlib": "TOKEN\n",
        "d.mod": "TOKEN\n",
        "e.cabal": "TOKEN\n",
        "f.rs.bak": "TOKEN\n",
        "g.jav": "TOKEN\n",
        "h.hsc": "TOKEN\n",
    }
    proc = runner.search(files, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}])
    assert ok(proc) == [match("t", "keep.go", "go", 1, 1, 1, 6, "TOKEN")]


@pytest.mark.parametrize(
    "languages,expected_files",
    [
        (["rust"], ["d.rs"]),
        (["java"], ["e.java"]),
        (["go"], ["f.go"]),
        (["haskell"], ["g.hs", "h.lhs"]),
        (["go", "rust"], ["d.rs", "f.go"]),
        (["python", "java", "haskell"], ["a.py", "e.java", "g.hs", "h.lhs"]),
        (["cpp", "javascript", "python", "rust", "java", "go", "haskell"],
         ["a.py", "b.js", "c.cpp", "d.rs", "e.java", "f.go", "g.hs", "h.lhs"]),
    ],
)
def test_languages_filter_with_new_languages(runner, languages, expected_files):
    files = {
        "a.py": "TOKEN\n",
        "b.js": "TOKEN\n",
        "c.cpp": "TOKEN\n",
        "d.rs": "TOKEN\n",
        "e.java": "TOKEN\n",
        "f.go": "TOKEN\n",
        "g.hs": "TOKEN\n",
        "h.lhs": "TOKEN\n",
    }
    proc = runner.search(
        files, [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": languages}])
    assert [o["file"] for o in ok(proc)] == expected_files


def test_regex_rule_in_new_languages(runner):
    files = {
        "a.go": "package main\n// TODO fix\n",
        "b.rs": "// TODO: later\nfn f() {}\n",
        "C.java": "class C { /* TODO */ }\n",
        "D.hs": "-- TODO x\nmain = pure ()\n",
    }
    rules = [{"id": "todo", "kind": "regex", "pattern": "TODO:?"}]
    assert ok(runner.search(files, rules)) == [
        match("todo", "C.java", "java", 1, 14, 1, 18, "TODO"),
        match("todo", "D.hs", "haskell", 1, 4, 1, 8, "TODO"),
        match("todo", "a.go", "go", 2, 4, 2, 8, "TODO"),
        match("todo", "b.rs", "rust", 1, 4, 1, 9, "TODO:"),
    ]


@pytest.mark.parametrize("lang", ["Rust", "JAVA", "golang", "hs", "kotlin"])
def test_invalid_language_values_rejected(runner, lang):
    proc = runner.search(
        {"a.rs": "TOKEN\n", "a.go": "TOKEN\n"},
        [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": [lang]}],
    )
    assert proc.returncode != 0
    assert proc.stdout == ""


# --------------------------------------------------------------------------
# Pattern rules in new languages
# --------------------------------------------------------------------------

def test_java_pattern_ignores_comments_and_strings(runner):
    src = (
        "class A {\n"
        "  // System.out.println(1)\n"
        "  String s = \"System.out.println(2)\";\n"
        "  void m() { System.out.println(3); }\n"
        "}\n"
    )
    rules = [{"id": "sop", "kind": "pattern", "languages": ["java"],
              "pattern": "System.out.println($X)"}]
    assert ok(runner.search({"A.java": src}, rules)) == [
        match("sop", "A.java", "java", 4, 14, 4, 35, "System.out.println(3)",
              {"$X": cap("3", (4, 33, 4, 34))}),
    ]


def test_go_pattern_argument_count_and_multiple_captures(runner):
    src = (
        "package main\n"
        "\n"
        "import \"fmt\"\n"
        "\n"
        "var a = fmt.Sprintf(\"%d\", 1)\n"
        "var b = fmt.Sprintf(\"%d %d\", 1, 2)\n"
    )
    rules = [{"id": "spf", "kind": "pattern", "languages": ["go"],
              "pattern": "fmt.Sprintf($F, $X)"}]
    assert ok(runner.search({"a.go": src}, rules)) == [
        match("spf", "a.go", "go", 5, 9, 5, 29, 'fmt.Sprintf("%d", 1)',
              {"$F": cap('"%d"', (5, 21, 5, 25)), "$X": cap("1", (5, 27, 5, 28))}),
    ]


def test_go_pattern_whitespace_insignificant(runner):
    src = "package main\n\nfunc f() {\n\tg(1,\n\t\t2)\n}\n"
    rules = [{"id": "g", "kind": "pattern", "languages": ["go"], "pattern": "g($A, $B)"}]
    assert ok(runner.search({"a.go": src}, rules)) == [
        match("g", "a.go", "go", 4, 2, 5, 5, "g(1,\n\t\t2)",
              {"$A": cap("1", (4, 4, 4, 5)), "$B": cap("2", (5, 3, 5, 4))}),
    ]


def test_haskell_pattern_multiple_matches(runner):
    src = 'module Main where\nmain = do\n  putStrLn "a"\n  putStrLn "b"\n'
    rules = [{"id": "p", "kind": "pattern", "languages": ["haskell"],
              "pattern": "putStrLn $MSG"}]
    assert ok(runner.search({"Main.hs": src}, rules)) == [
        match("p", "Main.hs", "haskell", 3, 3, 3, 15, 'putStrLn "a"',
              {"$MSG": cap('"a"', (3, 12, 3, 15))}),
        match("p", "Main.hs", "haskell", 4, 3, 4, 15, 'putStrLn "b"',
              {"$MSG": cap('"b"', (4, 12, 4, 15))}),
    ]


def test_rust_pattern_ignores_comments_and_other_macros(runner):
    src = (
        "fn main() {\n"
        "    // println!(\"no\");\n"
        "    eprintln!(\"err\");\n"
        "    println!(\"yes\");\n"
        "}\n"
    )
    rules = [{"id": "pl", "kind": "pattern", "languages": ["rust"], "pattern": "println!($MSG)"}]
    assert ok(runner.search({"main.rs": src}, rules)) == [
        match("pl", "main.rs", "rust", 4, 5, 4, 20, 'println!("yes")',
              {"$MSG": cap('"yes"', (4, 14, 4, 19))}),
    ]


def test_pattern_rule_restricted_to_language_does_not_match_others(runner):
    files = {
        "a.go": 'package main\nfunc f() { foo(1) }\n',
        "b.rs": "fn f() { foo(1); }\n",
        "C.java": "class C { void m() { foo(1); } }\n",
        "c.js": "foo(1);\n",
    }
    rules = [{"id": "foo", "kind": "pattern", "languages": ["rust", "go"], "pattern": "foo($X)"}]
    got = ok(runner.search(files, rules))
    assert [(o["file"], o["language"], o["match"]) for o in got] == [
        ("a.go", "go", "foo(1)"),
        ("b.rs", "rust", "foo(1)"),
    ]


# --------------------------------------------------------------------------
# Selector rules in new languages
# --------------------------------------------------------------------------

def test_selector_comment_in_each_new_language(runner):
    files = {
        "a.go": "package main // note\n",
        "b.rs": "fn f() {} /* note */\n",
        "C.java": "class C {} // note\n",
        "D.hs": "module Main where\nmain = pure () -- note\n",
    }
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    assert ok(runner.search(files, rules)) == [
        match("c", "C.java", "java", 1, 12, 1, 19, "// note"),
        match("c", "D.hs", "haskell", 2, 16, 2, 23, "-- note"),
        match("c", "a.go", "go", 1, 14, 1, 21, "// note"),
        match("c", "b.rs", "rust", 1, 11, 1, 21, "/* note */"),
    ]


def test_selector_go_function_and_return(runner):
    src = "package main\n\nfunc f() int {\n\treturn 1\n}\n"
    rules = [
        {"id": "fn", "kind": "selector", "selector": "function_declaration", "languages": ["go"]},
        {"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["go"]},
    ]
    assert ok(runner.search({"a.go": src}, rules)) == [
        match("fn", "a.go", "go", 3, 1, 5, 2, "func f() int {\n\treturn 1\n}"),
        match("ret", "a.go", "go", 4, 2, 4, 10, "return 1"),
    ]


def test_selector_java_class_method_return(runner):
    src = "class A {\n  int f() {\n    return 1;\n  }\n}\n"
    rules = [
        {"id": "cls", "kind": "selector", "selector": "class_declaration"},
        {"id": "meth", "kind": "selector", "selector": "method_declaration"},
        {"id": "ret", "kind": "selector", "selector": "return_statement"},
    ]
    assert ok(runner.search({"A.java": src}, rules)) == [
        match("cls", "A.java", "java", 1, 1, 5, 2, src[:-1]),
        match("meth", "A.java", "java", 2, 3, 4, 4, "int f() {\n    return 1;\n  }"),
        match("ret", "A.java", "java", 3, 5, 3, 14, "return 1;"),
    ]


def test_selector_rust_function_declaration(runner):
    src = "fn f() -> i32 {\n    1\n}\n"
    rules = [{"id": "fn", "kind": "selector", "selector": "function_declaration"}]
    assert ok(runner.search({"lib.rs": src}, rules)) == [
        match("fn", "lib.rs", "rust", 1, 1, 3, 2, "fn f() -> i32 {\n    1\n}"),
    ]


def test_selector_go_nested_call_expression(runner):
    src = "package main\n\nvar x = f(g(1))\n"
    rules = [{"id": "call", "kind": "selector", "selector": "call_expression"}]
    assert ok(runner.search({"a.go": src}, rules)) == [
        match("call", "a.go", "go", 3, 9, 3, 16, "f(g(1))"),
        match("call", "a.go", "go", 3, 11, 3, 15, "g(1)"),
    ]


def test_selector_fix_applied_in_java(runner):
    src = "class A {\n  int f() {\n    return 1;\n  }\n}\n"
    root = runner.make_tree({"A.java": src})
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement",
              "languages": ["java"], "fix": {"kind": "replace", "template": "return 0;"}}]
    proc = runner.run(root, runner.write_rules(rules), ["--apply-fixes"])
    assert ok(proc) == [
        match("ret", "A.java", "java", 3, 5, 3, 14, "return 1;"),
        fix("ret", "A.java", "java", 3, 5, 3, 14, "return 0;", applied=True),
    ]
    assert read(root, "A.java") == "class A {\n  int f() {\n    return 0;\n  }\n}\n"
