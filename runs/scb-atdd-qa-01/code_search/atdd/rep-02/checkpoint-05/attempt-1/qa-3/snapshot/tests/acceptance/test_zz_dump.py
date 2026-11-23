"""Rules without `languages` now also run on Rust/Java/Go/Haskell files.

Optional metavariables must never make a pattern degenerate into "match
anything": `$A = $B?` must not match a whole Java/Go/Rust file, and
`foo($A, $B?)` must not match a bare `foo` identifier in Haskell (where the
pattern reads as `foo` applied to the tuple `($A, $B?)`, whose required `$A`
cannot vanish).
"""
from test_more_langs import parse, run, write


def summary(out):
    return [(o["rule_id"], o["file"], o["start"], o["end"], o["match"],
             {k: v["text"] for k, v in o.get("captures", {}).items()}) for o in out]


def p(line, col):
    return {"line": line, "col": col}


def test_optional_assignment_does_not_match_whole_file_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "A.java", "class A { void m() { x = 1; } }\n")
    write(repo / "m.go", "package main\nfunc f() { x = 1 }\n")
    write(repo / "m.rs", "fn f() { x = 1; }\n")
    rules = [{"id": "asg", "kind": "pattern", "pattern": "$A = $B?", "languages": ["java", "go", "rust"]}]
    assert summary(parse(run(repo, rules, tmp_path))) == [
        ("asg", "A.java", p(1, 22), p(1, 27), "x = 1", {"$A": "x", "$B": "1"}),
        ("asg", "m.go", p(2, 12), p(2, 17), "x = 1", {"$A": "x", "$B": "1"}),
        ("asg", "m.rs", p(1, 10), p(1, 15), "x = 1", {"$A": "x", "$B": "1"}),
    ]


def test_optional_call_argument_default_languages_no_bare_identifier_in_haskell(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", "module Main where\nmain = foo 1 $ bar 2\n")
    write(repo / "a.py", "foo(1, 2)\nfoo(3)\n")
    rules = [{"id": "opt", "kind": "pattern", "pattern": "foo($A, $B?)",
              "fix": {"kind": "replace", "template": "bar($A)"}}]
    out = parse(run(repo, rules, tmp_path, ["--dry-run"]))
    assert [(o.get("event", "match"), o["file"], o["start"], o.get("match", o.get("replacement"))) for o in out] == [
        ("match", "a.py", p(1, 1), "foo(1, 2)"),
        ("fix", "a.py", p(1, 1), "bar(1)"),
        ("match", "a.py", p(2, 1), "foo(3)"),
        ("fix", "a.py", p(2, 1), "bar(3)"),
    ]


def test_old_patterns_default_languages_no_spurious_matches_in_new_language_files(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "main.go", 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n')
    write(repo / "main.rs", 'use std::io;\nfn main() { println!("hi {}", 42); }\n')
    write(repo / "Main.java", 'import java.util.List;\nclass Main { static void main(String[] a){ System.out.println("hi"); } }\n')
    write(repo / "Main.hs", "module Main where\nmain = foo 1 $ bar 2\n")
    pats = ["$$($SEL)", "$$($S).hide()", "let $$el = $V", "try {} catch ($E?) {}",
            "foo($A, k=$K?)", "foo($A, $B?)", "let $A = $B?;", "$X.$$y"]
    rules = [{"id": "r%02d" % i, "kind": "pattern", "pattern": pat} for i, pat in enumerate(pats)]
    assert parse(run(repo, rules, tmp_path)) == []
