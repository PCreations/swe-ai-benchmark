"""Unit tests for Rust/Java/Go/Haskell tokenization and pattern matching."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import node_select  # noqa: E402
import structural  # noqa: E402


def matches(pattern, src, lang):
    toks = structural.tokenize(src, lang)
    variants = structural.compile_pattern(pattern, lang)
    return [(src[s:e], {k: [src[a:b] for a, b in v] for k, v in caps.items()})
            for s, e, caps in structural.find_matches(variants, toks, lang)]


def test_rust_lifetimes_raw_strings_and_nested_comments():
    src = ("fn f<'a>(x: &'a str) { let s = r#\"foo(z) \"q\"\"#; let c = 'x'; foo(x); }\n"
           "/* a /* foo(q) */ b */ foo(w);\n")
    assert matches("foo($X)", src, "rust") == [("foo(x)", {"$X": ["x"]}),
                                                ("foo(w)", {"$X": ["w"]})]


def test_rust_turbofish_in_receiver():
    src = "fn f() { v.iter().collect::<Vec<_>>().unwrap(); }\n"
    assert matches("$E.unwrap()", src, "rust") == [
        ("v.iter().collect::<Vec<_>>().unwrap()", {"$E": ["v.iter().collect::<Vec<_>>()"]})]


def test_go_raw_string_and_argument_list():
    src = "package m\nvar s = `foo(a)\nfoo(b)`\nfunc f() { foo(c, d) }\n"
    assert matches("foo($X)", src, "go") == [("foo(c, d)", {"$X": ["c, d"]})]


def test_java_text_block_ignored():
    src = 'class A { String t = """\nfoo(a)\n"""; void f() { foo(b); } }\n'
    assert matches("foo($X)", src, "java") == [("foo(b)", {"$X": ["b"]})]


def test_haskell_application_argument_is_atomic():
    src = "main = do\n  putStrLn (show x)\n  putStrLn $ show y\n  putStrLn z\n"
    assert matches("putStrLn $X", src, "haskell") == [
        ("putStrLn (show x)", {"$X": ["(show x)"]}),
        ("putStrLn z", {"$X": ["z"]}),
    ]


def test_haskell_nested_block_comment():
    src = "{- a {- b -} c -}\nx = 1 -- tail\ny = a --> b\n"
    assert node_select.select(src, "haskell", "comment") == [(0, 17), (24, 31)]
