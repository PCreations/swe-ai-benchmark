"""QA round 2 for checkpoint 5 (Rust, Java, Go, Haskell).

Reproduced problems: optional metavariables (`$X?`, checkpoint 3 behaviour
that must keep working for every supported language) never match the
"absent" form in the new languages:
* Haskell `foo $A $B?` matches `foo 1 2` but not `foo 1`;
* Rust `let $A: $T? = $V;` matches `let b: i32 = 2;` but not `let a = 1;`.
Rules without `languages` default to all languages, so mixed trees with such
files also give wrong results, and fixes are missing for the absent form.
"""
from test_more_langs import fx, m, parse, run, write

HS_SRC = "module Main where\na = foo 1\nb = foo 1 2\n"
RS_SRC = "fn f() { let a = 1; let b: i32 = 2; }\n"


def cap(text, l1, c1, l2, c2):
    return {"text": text, "ranges": [{"start": {"line": l1, "col": c1}, "end": {"line": l2, "col": c2}}]}


HS_MATCHES = [
    m("o", "Main.hs", "haskell", 2, 5, 2, 10, "foo 1", {"$A": cap("1", 2, 9, 2, 10)}),
    m("o", "Main.hs", "haskell", 3, 5, 3, 12, "foo 1 2",
      {"$A": cap("1", 3, 9, 3, 10), "$B": cap("2", 3, 11, 3, 12)}),
]
RS_MATCHES = [
    m("l", "m.rs", "rust", 1, 10, 1, 20, "let a = 1;", {"$A": cap("a", 1, 14, 1, 15), "$V": cap("1", 1, 18, 1, 19)}),
    m("l", "m.rs", "rust", 1, 21, 1, 36, "let b: i32 = 2;",
      {"$A": cap("b", 1, 25, 1, 26), "$T": cap("i32", 1, 28, 1, 31), "$V": cap("2", 1, 34, 1, 35)}),
]


def test_optional_metavar_haskell_application(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    rules = [{"id": "o", "kind": "pattern", "languages": ["haskell"], "pattern": "foo $A $B?"}]
    assert parse(run(repo, rules, tmp_path)) == HS_MATCHES


def test_optional_metavar_rust_let_type(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "m.rs", RS_SRC)
    rules = [{"id": "l", "kind": "pattern", "languages": ["rust"], "pattern": "let $A: $T? = $V;"}]
    assert parse(run(repo, rules, tmp_path)) == RS_MATCHES


def test_optional_metavar_default_languages_mixed_tree(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    write(repo / "a.py", "x = 1\n")
    rules = [{"id": "o", "kind": "pattern", "pattern": "foo $A $B?"}]
    assert parse(run(repo, rules, tmp_path)) == HS_MATCHES


def test_fix_dry_run_optional_metavar_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    write(repo / "m.rs", RS_SRC)
    rules = [
        {"id": "o", "kind": "pattern", "languages": ["haskell"], "pattern": "foo $A $B?",
         "fix": {"kind": "replace", "template": "bar $A"}},
        {"id": "l", "kind": "pattern", "languages": ["rust"], "pattern": "let $A: $T? = $V;",
         "fix": {"kind": "replace", "template": "let mut $A = $V;"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--dry-run"]))
    assert out == [
        HS_MATCHES[0], fx("o", "Main.hs", "haskell", 2, 5, 2, 10, "bar 1", False),
        HS_MATCHES[1], fx("o", "Main.hs", "haskell", 3, 5, 3, 12, "bar 1", False),
        RS_MATCHES[0], fx("l", "m.rs", "rust", 1, 10, 1, 20, "let mut a = 1;", False),
        RS_MATCHES[1], fx("l", "m.rs", "rust", 1, 21, 1, 36, "let mut b = 2;", False),
    ]
    assert (repo / "Main.hs").read_text(encoding="utf-8") == HS_SRC
    assert (repo / "m.rs").read_text(encoding="utf-8") == RS_SRC


def test_fix_apply_optional_metavar_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    write(repo / "m.rs", RS_SRC)
    rules = [
        {"id": "o", "kind": "pattern", "languages": ["haskell"], "pattern": "foo $A $B?",
         "fix": {"kind": "replace", "template": "bar $A"}},
        {"id": "l", "kind": "pattern", "languages": ["rust"], "pattern": "let $A: $T? = $V;",
         "fix": {"kind": "replace", "template": "let mut $A = $V;"}},
    ]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert [o for o in out if "event" in o] == [
        fx("o", "Main.hs", "haskell", 2, 5, 2, 10, "bar 1", True),
        fx("o", "Main.hs", "haskell", 3, 5, 3, 12, "bar 1", True),
        fx("l", "m.rs", "rust", 1, 10, 1, 20, "let mut a = 1;", True),
        fx("l", "m.rs", "rust", 1, 21, 1, 36, "let mut b = 2;", True),
    ]
    assert (repo / "Main.hs").read_text(encoding="utf-8") == "module Main where\na = bar 1\nb = bar 1\n"
    assert (repo / "m.rs").read_text(encoding="utf-8") == "fn f() { let mut a = 1; let mut b = 2; }\n"
