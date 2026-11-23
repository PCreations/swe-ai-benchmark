"""QA round 3 for checkpoint 5 (Rust, Java, Go, Haskell).

Rules without `languages` default to *all* supported languages, which now
include the four new ones. Earlier-checkpoint scenarios (literal `$$`,
optional metavariables, language filtering, fixes) must keep working on
trees that also contain Rust/Java/Go/Haskell files, and must work in the
new languages themselves (`$` is a valid Java identifier, `$` is an operator
in Haskell).
"""
from test_more_langs import fx, m, parse, run, write

JQ_JS = '$("div").hide();\n'
JQ_JAVA = 'class A { void m() { $("div").hide(); } }\n'
GO_SRC = "package main\nfunc f() { g(1) }\n"
RS_SRC = "fn f() { g(1); }\n"
HS_SRC = "module Main where\nmain = g 1\n"


def cap(text, l1, c1, l2, c2):
    return {"text": text, "ranges": [{"start": {"line": l1, "col": c1}, "end": {"line": l2, "col": c2}}]}


def mixed_jq_tree(repo):
    write(repo / "b.js", JQ_JS)
    write(repo / "A.java", JQ_JAVA)
    write(repo / "m.go", GO_SRC)
    write(repo / "m.rs", RS_SRC)
    write(repo / "Main.hs", HS_SRC)


JQ_MATCHES = [
    m("jq", "A.java", "java", 1, 22, 1, 37, '$("div").hide()', {"$S": cap('"div"', 1, 24, 1, 29)}),
    m("jq", "b.js", "javascript", 1, 1, 1, 16, '$("div").hide()', {"$S": cap('"div"', 1, 3, 1, 8)}),
]


# ------------------------------------------------------------ literal dollar sign

def test_literal_dollar_default_languages_mixed_tree(tmp_path):
    repo = tmp_path / "repo"
    mixed_jq_tree(repo)
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($S).hide()"}]
    assert parse(run(repo, rules, tmp_path)) == JQ_MATCHES


def test_literal_dollar_java_identifier_and_haskell_operator(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { void m() { foo($x); foo(x); } }\n")
    write(repo / "Main.hs", "module Main where\nmain = putStrLn $ show 1\n")
    rules = [
        {"id": "hs", "kind": "pattern", "languages": ["haskell"], "pattern": "putStrLn $$ show $X"},
        {"id": "jv", "kind": "pattern", "languages": ["java"], "pattern": "foo($$x)"},
    ]
    assert parse(run(repo, rules, tmp_path)) == [
        m("jv", "A.java", "java", 1, 22, 1, 29, "foo($x)", {}),
        m("hs", "Main.hs", "haskell", 2, 8, 2, 25, "putStrLn $ show 1", {"$X": cap("1", 2, 24, 2, 25)}),
    ]


# ------------------------------------------------------------ fixes with literal dollar

JQ_RULE_FIX = {"id": "jq", "kind": "pattern", "pattern": "$$($S).hide()",
               "fix": {"kind": "replace", "template": "$$($S).css(\"display\", \"none\")"}}


def test_fix_literal_dollar_dry_run_default_languages_mixed_tree(tmp_path):
    repo = tmp_path / "repo"
    mixed_jq_tree(repo)
    out = parse(run(repo, [JQ_RULE_FIX], tmp_path, ["--dry-run"]))
    assert out == [
        JQ_MATCHES[0],
        fx("jq", "A.java", "java", 1, 22, 1, 37, '$("div").css("display", "none")', False),
        JQ_MATCHES[1],
        fx("jq", "b.js", "javascript", 1, 1, 1, 16, '$("div").css("display", "none")', False),
    ]
    assert (repo / "A.java").read_text(encoding="utf-8") == JQ_JAVA
    assert (repo / "b.js").read_text(encoding="utf-8") == JQ_JS


def test_fix_literal_dollar_apply_default_languages_mixed_tree(tmp_path):
    repo = tmp_path / "repo"
    mixed_jq_tree(repo)
    out = parse(run(repo, [JQ_RULE_FIX], tmp_path, ["--apply-fixes"]))
    assert [o for o in out if "event" in o] == [
        fx("jq", "A.java", "java", 1, 22, 1, 37, '$("div").css("display", "none")', True),
        fx("jq", "b.js", "javascript", 1, 1, 1, 16, '$("div").css("display", "none")', True),
    ]
    assert (repo / "A.java").read_text(encoding="utf-8") == \
        'class A { void m() { $("div").css("display", "none"); } }\n'
    assert (repo / "b.js").read_text(encoding="utf-8") == '$("div").css("display", "none");\n'
    assert (repo / "m.go").read_text(encoding="utf-8") == GO_SRC
    assert (repo / "m.rs").read_text(encoding="utf-8") == RS_SRC
    assert (repo / "Main.hs").read_text(encoding="utf-8") == HS_SRC


def test_fix_literal_dollar_escape_new_languages_apply(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { void m() { foo($x); } }\n")
    write(repo / "Main.hs", "module Main where\nmain = putStrLn $ show 1\n")
    write(repo / "m.go", 'package main\nfunc f() { fmt.Printf("$%d", n) }\n')
    write(repo / "m.rs", 'fn f() { println!("$x {}", y); }\n')
    rules = [
        {"id": "hs", "kind": "pattern", "languages": ["haskell"], "pattern": "putStrLn $$ show $X",
         "fix": {"kind": "replace", "template": "print $$ $X"}},
        {"id": "jv", "kind": "pattern", "languages": ["java"], "pattern": "foo($$x)",
         "fix": {"kind": "replace", "template": "bar($$y)"}},
        {"id": "go", "kind": "pattern", "languages": ["go"], "pattern": "fmt.Printf(\"$$%d\", $N)",
         "fix": {"kind": "replace", "template": "fmt.Print(\"$$\", $N)"}},
        {"id": "rs", "kind": "pattern", "languages": ["rust"], "pattern": "println!(\"$$x {}\", $Y)",
         "fix": {"kind": "replace", "template": "print!(\"$$\", $Y)"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert [o for o in out if "event" in o] == [
        fx("jv", "A.java", "java", 1, 22, 1, 29, "bar($y)", True),
        fx("hs", "Main.hs", "haskell", 2, 8, 2, 25, "print $ 1", True),
        fx("go", "m.go", "go", 2, 12, 2, 32, 'fmt.Print("$", n)', True),
        fx("rs", "m.rs", "rust", 1, 10, 1, 30, 'print!("$", y)', True),
    ]
    assert (repo / "A.java").read_text(encoding="utf-8") == "class A { void m() { bar($y); } }\n"
    assert (repo / "Main.hs").read_text(encoding="utf-8") == "module Main where\nmain = print $ 1\n"
    assert (repo / "m.go").read_text(encoding="utf-8") == 'package main\nfunc f() { fmt.Print("$", n) }\n'
    assert (repo / "m.rs").read_text(encoding="utf-8") == 'fn f() { print!("$", y); }\n'


# ------------------------------------------------------------ optional metavar

def summary(out):
    return [(o["rule_id"], o["file"], o["language"], o["start"], o["end"], o["match"],
             {k: v["text"] for k, v in o.get("captures", {}).items()}) for o in out]


def p(line, col):
    return {"line": line, "col": col}


def test_optional_metavar_default_languages_new_language_files(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { void m() { foo(1, 2); foo(3); } }\n")
    write(repo / "m.go", "package main\nfunc f() { foo(1, 2); foo(3) }\n")
    write(repo / "m.rs", "fn f() { foo(1, 2); foo(3); }\n")
    write(repo / "Main.hs", HS_SRC)
    rules = [{"id": "opt", "kind": "pattern", "pattern": "foo($A, $B?)"}]
    assert summary(parse(run(repo, rules, tmp_path))) == [
        ("opt", "A.java", "java", p(1, 22), p(1, 31), "foo(1, 2)", {"$A": "1", "$B": "2"}),
        ("opt", "A.java", "java", p(1, 33), p(1, 39), "foo(3)", {"$A": "3"}),
        ("opt", "m.go", "go", p(2, 12), p(2, 21), "foo(1, 2)", {"$A": "1", "$B": "2"}),
        ("opt", "m.go", "go", p(2, 23), p(2, 29), "foo(3)", {"$A": "3"}),
        ("opt", "m.rs", "rust", p(1, 10), p(1, 19), "foo(1, 2)", {"$A": "1", "$B": "2"}),
        ("opt", "m.rs", "rust", p(1, 21), p(1, 27), "foo(3)", {"$A": "3"}),
    ]


def test_optional_return_value_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { void m() { return; } int g() { return 1; } }\n")
    write(repo / "m.go", "package main\nfunc f() { return }\nfunc g() int { return 1 }\n")
    rules = [{"id": "ret", "kind": "pattern", "languages": ["java", "go"], "pattern": "return $X?"}]
    assert summary(parse(run(repo, rules, tmp_path))) == [
        ("ret", "A.java", "java", p(1, 22), p(1, 29), "return;", {}),
        ("ret", "A.java", "java", p(1, 42), p(1, 51), "return 1;", {"$X": "1"}),
        ("ret", "m.go", "go", p(2, 12), p(2, 18), "return", {}),
        ("ret", "m.go", "go", p(3, 16), p(3, 24), "return 1", {"$X": "1"}),
    ]


# ------------------------------------------------------------ language filtering

def test_language_filtering_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { boolean m() { return x && y; } }\n")
    write(repo / "m.go", "package main\nfunc f() bool { return x && y }\n")
    write(repo / "m.rs", "fn f() -> bool { x && y }\n")
    write(repo / "Main.hs", "module Main where\na = x && y\n")
    write(repo / "b.js", "x && y;\n")
    rules = [{"id": "and", "kind": "pattern", "pattern": "$A && $B", "languages": ["go", "java", "rust"]}]
    assert summary(parse(run(repo, rules, tmp_path))) == [
        ("and", "A.java", "java", p(1, 32), p(1, 38), "x && y", {"$A": "x", "$B": "y"}),
        ("and", "m.go", "go", p(2, 24), p(2, 30), "x && y", {"$A": "x", "$B": "y"}),
        ("and", "m.rs", "rust", p(1, 18), p(1, 24), "x && y", {"$A": "x", "$B": "y"}),
    ]


def test_language_filtering_default_languages_includes_new(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { boolean m() { return x && y; } }\n")
    write(repo / "m.go", "package main\nfunc f() bool { return x && y }\n")
    write(repo / "m.rs", "fn f() -> bool { x && y }\n")
    write(repo / "Main.hs", "module Main where\na = x && y\n")
    rules = [{"id": "and", "kind": "pattern", "pattern": "$A && $B"}]
    assert summary(parse(run(repo, rules, tmp_path))) == [
        ("and", "A.java", "java", p(1, 32), p(1, 38), "x && y", {"$A": "x", "$B": "y"}),
        ("and", "Main.hs", "haskell", p(2, 5), p(2, 11), "x && y", {"$A": "x", "$B": "y"}),
        ("and", "m.go", "go", p(2, 24), p(2, 30), "x && y", {"$A": "x", "$B": "y"}),
        ("and", "m.rs", "rust", p(1, 18), p(1, 24), "x && y", {"$A": "x", "$B": "y"}),
    ]
