"""Additional tests for checkpoint 5 behaviors not covered by the original acceptance tests."""

from test_more_languages import locate, parse, pmatch, run, smatch


def test_literate_haskell_bird_tracks_pattern(tmp_path):
    src = "Prose mentioning print 1 is ignored.\n\n> module M where\n> main = print 42\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "print $V", "languages": ["haskell"]}]
    _, proc = run(tmp_path, {"A.lhs": src}, rules)
    assert parse(proc) == [pmatch("p", "A.lhs", "haskell", src, "print 42", {"$V": "42"})]


def test_java_lone_metavariable_captures_all_arguments(tmp_path):
    src = "class X { void f() { foo(1, 2); foo(); } }\n"
    rules = [{"id": "j", "kind": "pattern", "pattern": "foo($A)", "languages": ["java"]}]
    _, proc = run(tmp_path, {"X.java": src}, rules)
    assert parse(proc) == [pmatch("j", "X.java", "java", src, "foo(1, 2)", {"$A": "1, 2"})]


def test_rust_selector_call_expression_includes_macros(tmp_path):
    src = "fn main() { f(1); println!(\"x\"); }\n"
    rules = [{"id": "c", "kind": "selector", "selector": "call_expression", "languages": ["rust"]}]
    _, proc = run(tmp_path, {"m.rs": src}, rules)
    assert parse(proc) == [
        smatch("c", "m.rs", "rust", src, "f(1)"),
        smatch("c", "m.rs", "rust", src, 'println!("x")'),
    ]


def test_go_fix_with_multi_argument_capture(tmp_path):
    src = 'package main\n\nfunc main() {\n\tlog.Println("a", 1, x)\n}\n'
    rules = [{
        "id": "g", "kind": "pattern", "pattern": "log.Println($ARGS)", "languages": ["go"],
        "fix": {"kind": "replace", "template": "logger.Info($ARGS)"},
    }]
    repo, proc = run(tmp_path, {"m.go": src}, rules, "--apply-fixes")
    got = parse(proc)
    assert got[0]["captures"]["$ARGS"]["text"] == '"a", 1, x'
    s, e = locate(src, '"a", 1, x')
    assert got[0]["captures"]["$ARGS"]["ranges"] == [{"start": s, "end": e}]
    assert (repo / "m.go").read_text() == src.replace("log.Println(", "logger.Info(")
