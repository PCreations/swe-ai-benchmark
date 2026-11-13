"""Acceptance tests for checkpoint 5: Rust, Java, Go and Haskell support.

Positions follow the established convention: 1-based lines and columns
(columns counted in characters), with exclusive end positions.  The spec's
sample output contains several column values inconsistent with that
convention (e.g. Go ``log`` begins at col 15, not 14), so expected positions
here are derived from the source text itself.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parents[2] / "code_search.py"


def run(root, rules, tmp_path, extra=()):
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROG), str(root), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=50,
    )


def parse(proc):
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def make_tree(tmp_path, files):
    root = tmp_path / "repo"
    root.mkdir()
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def run_ok(tmp_path, files, rules, extra=()):
    root = make_tree(tmp_path, files)
    proc = run(root, rules, tmp_path, extra)
    assert proc.returncode == 0, proc.stderr
    return parse(proc), root


def read(root, name):
    return (root / name).read_bytes().decode("utf-8")


def pos(line, col):
    return {"line": line, "col": col}


def offset_pos(src, off):
    line = src.count("\n", 0, off) + 1
    col = off - (src.rfind("\n", 0, off) + 1) + 1
    return pos(line, col)


def span(src, needle, nth=0):
    """Return (start, end) position dicts of the nth occurrence of needle in src."""
    off = -1
    for _ in range(nth + 1):
        off = src.index(needle, off + 1)
    return offset_pos(src, off), offset_pos(src, off + len(needle))


def rng(src, needle, nth=0):
    s, e = span(src, needle, nth)
    return {"start": s, "end": e}


def inner(src, outer, needle, nth=0):
    """Range of the first `needle` inside the nth occurrence of `outer`."""
    off = -1
    for _ in range(nth + 1):
        off = src.index(outer, off + 1)
    i = off + outer.index(needle)
    return {"start": offset_pos(src, i), "end": offset_pos(src, i + len(needle))}


def mt(rule_id, file, lang, src, text, nth=0, captures=None):
    s, e = span(src, text, nth)
    d = {"rule_id": rule_id, "file": file, "language": lang, "start": s, "end": e,
         "match": text}
    if captures is not None:
        d["captures"] = captures
    return d


def fx(rule_id, file, lang, src, text, replacement, applied, nth=0, skipped=None):
    s, e = span(src, text, nth)
    return {"event": "fix", "rule_id": rule_id, "file": file, "language": lang,
            "start": s, "end": e, "replacement": replacement, "applied": applied,
            "skipped_reason": skipped}


def fix(template):
    return {"kind": "replace", "template": template}


NEEDLE = {"id": "n", "kind": "exact", "pattern": "needle"}

# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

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
GO_SRC = 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n'
RS_SRC = 'fn main() { println!("hi {}", 42); }\n'
JAVA_SRC = 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n'
HS_SRC = 'module Main where\nmain = putStrLn "hi"\n'
SPEC_FILES = {"main.go": GO_SRC, "main.rs": RS_SRC, "Main.java": JAVA_SRC, "Main.hs": HS_SRC}


def spec_expected(applied):
    return [
        # "Main.hs" < "Main.java" < "main.go" < "main.rs" (byte-wise path order)
        mt("hs-avoid-putStrLn", "Main.hs", "haskell", HS_SRC, 'putStrLn "hi"',
           captures={"$MSG": {"text": '"hi"', "ranges": [rng(HS_SRC, '"hi"')]}}),
        fx("hs-avoid-putStrLn", "Main.hs", "haskell", HS_SRC, 'putStrLn "hi"',
           'logInfo "hi"', applied),
        mt("java-no-system-out", "Main.java", "java", JAVA_SRC, 'System.out.println("hi")',
           captures={"$X": {"text": '"hi"', "ranges": [rng(JAVA_SRC, '"hi"')]}}),
        fx("java-no-system-out", "Main.java", "java", JAVA_SRC, 'System.out.println("hi")',
           'logger.info("hi")', applied),
        mt("go-no-log-println", "main.go", "go", GO_SRC, 'log.Println("hi", 42)',
           captures={"$ARGS": {"text": '"hi", 42', "ranges": [rng(GO_SRC, '"hi", 42')]}}),
        fx("go-no-log-println", "main.go", "go", GO_SRC, 'log.Println("hi", 42)',
           'logger.Println("hi", 42)', applied),
        mt("rust-no-println-macro", "main.rs", "rust", RS_SRC, 'println!("hi {}", 42)',
           captures={"$MSG": {"text": '"hi {}", 42', "ranges": [rng(RS_SRC, '"hi {}", 42')]}}),
        fx("rust-no-println-macro", "main.rs", "rust", RS_SRC, 'println!("hi {}", 42)',
           'log::info!("hi {}", 42)', applied),
    ]


def test_spec_example_concrete_positions(tmp_path):
    out, _ = run_ok(tmp_path, SPEC_FILES, SPEC_RULES, ["--dry-run"])
    go = [r for r in out if r["file"] == "main.go" and "event" not in r][0]
    assert go["start"] == pos(3, 15) and go["end"] == pos(3, 36)
    assert go["captures"]["$ARGS"]["ranges"] == [{"start": pos(3, 27), "end": pos(3, 35)}]
    hs = [r for r in out if r["file"] == "Main.hs" and "event" not in r][0]
    assert hs["start"] == pos(2, 8) and hs["end"] == pos(2, 21)
    assert hs["captures"]["$MSG"]["ranges"] == [{"start": pos(2, 17), "end": pos(2, 21)}]


def test_spec_example_dry_run(tmp_path):
    out, root = run_ok(tmp_path, SPEC_FILES, SPEC_RULES, ["--dry-run"])
    assert out == spec_expected(False)
    for name, src in SPEC_FILES.items():
        assert read(root, name) == src


def test_spec_example_apply_fixes(tmp_path):
    out, root = run_ok(tmp_path, SPEC_FILES, SPEC_RULES, ["--apply-fixes"])
    assert out == spec_expected(True)
    assert read(root, "main.go") == (
        'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n')
    assert read(root, "main.rs") == 'fn main() { log::info!("hi {}", 42); }\n'
    assert read(root, "Main.java") == (
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n')
    assert read(root, "Main.hs") == 'module Main where\nmain = logInfo "hi"\n'


def test_spec_example_without_flag_reports_matches_only(tmp_path):
    out, root = run_ok(tmp_path, SPEC_FILES, SPEC_RULES)
    assert out == [r for r in spec_expected(False) if "event" not in r]
    for name, src in SPEC_FILES.items():
        assert read(root, name) == src


# --------------------------------------------------------------------------
# File discovery and language field
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fname,lang",
    [("f.rs", "rust"), ("F.java", "java"), ("f.go", "go"), ("f.hs", "haskell"),
     ("f.lhs", "haskell")],
)
def test_new_extensions_scanned(tmp_path, fname, lang):
    src = "x needle\n"
    out, _ = run_ok(tmp_path, {fname: src}, [NEEDLE])
    assert out == [mt("n", fname, lang, src, "needle")]


def test_similar_extensions_not_scanned(tmp_path):
    files = {name: "needle\n" for name in
             ["a.rlib", "b.class", "c.jar", "d.mod", "e.sum", "f.hsc", "g.cabal", "h.ron",
              "i.javax", "j.gox", "k.rs.bak", "l.RS", "m.Go", "n.HS"]}
    files["ok.go"] = "needle\n"
    out, _ = run_ok(tmp_path, files, [NEEDLE])
    assert out == [mt("n", "ok.go", "go", "needle\n", "needle")]


def test_default_languages_cover_all_seven(tmp_path):
    files = {"a.py": "needle\n", "b.js": "needle\n", "c.cpp": "needle\n", "d.rs": "needle\n",
             "e.java": "needle\n", "f.go": "needle\n", "g.hs": "needle\n",
             "h.lhs": "needle\n"}
    out, _ = run_ok(tmp_path, files, [NEEDLE])
    langs = ["python", "javascript", "cpp", "rust", "java", "go", "haskell", "haskell"]
    assert out == [mt("n", f, lang, "needle\n", "needle") for f, lang in zip(sorted(files), langs)]


FILES7 = {"a.py": "needle\n", "b.js": "needle\n", "c.cc": "needle\n", "d.rs": "needle\n",
          "e.java": "needle\n", "f.go": "needle\n", "g.hs": "needle\n"}


@pytest.mark.parametrize(
    "langs,expected",
    [
        (["rust"], [("d.rs", "rust")]),
        (["java"], [("e.java", "java")]),
        (["go"], [("f.go", "go")]),
        (["haskell"], [("g.hs", "haskell")]),
        (["haskell", "rust"], [("d.rs", "rust"), ("g.hs", "haskell")]),
        (["go", "python", "java"], [("a.py", "python"), ("e.java", "java"), ("f.go", "go")]),
        (["cpp", "javascript"], [("b.js", "javascript"), ("c.cc", "cpp")]),
    ],
)
def test_language_filtering_with_new_languages(tmp_path, langs, expected):
    rule = dict(NEEDLE, languages=langs)
    out, _ = run_ok(tmp_path, FILES7, [rule])
    assert out == [mt("n", f, lang, "needle\n", "needle") for f, lang in expected]


@pytest.mark.parametrize("bad", [["Rust"], ["golang"], ["hs"], ["JAVA"], ["rs"], ["kotlin"],
                                 ["go", "Haskell"]])
def test_invalid_language_values_rejected(tmp_path, bad):
    root = make_tree(tmp_path, {"a.go": "needle\n"})
    proc = run(root, [dict(NEEDLE, languages=bad)], tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_new_language_values_accepted_for_every_kind(tmp_path):
    rules = [
        {"id": "e", "kind": "exact", "pattern": "zzz", "languages": ["rust", "java"]},
        {"id": "r", "kind": "regex", "pattern": "z+", "languages": ["go", "haskell"]},
        {"id": "p", "kind": "pattern", "pattern": "foo($X)",
         "languages": ["rust", "java", "go"]},
        {"id": "s", "kind": "selector", "selector": "comment",
         "languages": ["rust", "java", "go", "haskell"]},
    ]
    out, _ = run_ok(tmp_path, {"a.py": "zzz\n"}, rules)
    assert out == []


def test_mixed_rules_ordering_across_new_languages(tmp_path):
    files = {
        "src/lib.rs": "let needle = 1;\n",
        "src/App.java": "int needle = 2;\n",
        "cmd/main.go": "var needle = 3\n",
        "Lib.hs": "needle = 4\n",
    }
    rules = [
        {"id": "z-all", "kind": "exact", "pattern": "needle"},
        {"id": "a-rx", "kind": "regex", "pattern": "needle\\s*=", "languages": ["go", "rust"]},
    ]
    out, _ = run_ok(tmp_path, files, rules)
    assert out == [
        mt("z-all", "Lib.hs", "haskell", files["Lib.hs"], "needle"),
        mt("a-rx", "cmd/main.go", "go", files["cmd/main.go"], "needle ="),
        mt("z-all", "cmd/main.go", "go", files["cmd/main.go"], "needle"),
        mt("z-all", "src/App.java", "java", files["src/App.java"], "needle"),
        mt("a-rx", "src/lib.rs", "rust", files["src/lib.rs"], "needle ="),
        mt("z-all", "src/lib.rs", "rust", files["src/lib.rs"], "needle"),
    ]


# --------------------------------------------------------------------------
# Pattern rules
# --------------------------------------------------------------------------


def prule(rule_id, pattern, langs):
    return {"id": rule_id, "kind": "pattern", "pattern": pattern, "languages": langs}


def test_go_pattern_ignores_comments_and_strings(tmp_path):
    src = (
        "package main\n"
        "// fmt.Println(a)\n"
        "/* fmt.Println(b) */\n"
        'var s = "fmt.Println(c)"\n'
        "var r = `fmt.Println(d)`\n"
        "func main() {\n"
        "\tfmt.Println(e)\n"
        "}\n"
    )
    out, _ = run_ok(tmp_path, {"m.go": src}, [prule("g", "fmt.Println($X)", ["go"])])
    assert out == [mt("g", "m.go", "go", src, "fmt.Println(e)",
                      captures={"$X": {"text": "e",
                                       "ranges": [inner(src, "fmt.Println(e)", "e")]}})]


def test_java_pattern_ignores_comments_and_strings(tmp_path):
    src = (
        "class A {\n"
        "  // System.out.println(a);\n"
        "  /* System.out.println(b); */\n"
        '  String s = "System.out.println(c)";\n'
        "  void f() { System.out.println(d); }\n"
        "}\n"
    )
    out, _ = run_ok(tmp_path, {"A.java": src},
                    [prule("j", "System.out.println($X)", ["java"])])
    assert out == [
        mt("j", "A.java", "java", src, "System.out.println(d)",
           captures={"$X": {"text": "d", "ranges": [inner(src, "System.out.println(d)", "d")]}}),
    ]


def test_rust_pattern_ignores_comments_and_strings(tmp_path):
    src = (
        "// foo(a)\n"
        "/* foo(b) */\n"
        'fn main() { let s = "foo(c)"; foo(d); }\n'
    )
    out, _ = run_ok(tmp_path, {"m.rs": src}, [prule("r", "foo($X)", ["rust"])])
    assert out == [
        mt("r", "m.rs", "rust", src, "foo(d)",
           captures={"$X": {"text": "d", "ranges": [inner(src, "foo(d)", "d")]}}),
    ]


def test_haskell_pattern_ignores_comments_and_strings(tmp_path):
    src = (
        "module Main where\n"
        "-- putStrLn a\n"
        "{- putStrLn b -}\n"
        's = "putStrLn c"\n'
        "main = putStrLn d\n"
    )
    out, _ = run_ok(tmp_path, {"Main.hs": src}, [prule("h", "putStrLn $X", ["haskell"])])
    assert out == [
        mt("h", "Main.hs", "haskell", src, "putStrLn d",
           captures={"$X": {"text": "d", "ranges": [inner(src, "putStrLn d", "d")]}}),
    ]


def test_java_repeated_metavariable(tmp_path):
    src = (
        "class A {\n"
        "  void f() {\n"
        "    check(x, x);\n"
        "    check(x, y);\n"
        "  }\n"
        "}\n"
    )
    out, _ = run_ok(tmp_path, {"A.java": src}, [prule("same", "check($A, $A)", ["java"])])
    assert len(out) == 1
    r = out[0]
    assert r["match"] == "check(x, x)"
    assert (r["start"], r["end"]) == span(src, "check(x, x)")
    assert r["captures"]["$A"]["text"] == "x"
    assert len(r["captures"]["$A"]["ranges"]) == 2


def test_go_multiline_pattern_match(tmp_path):
    src = "package main\nfunc f() {\n\tpair(\n\t\talpha,\n\t\tbeta,\n\t)\n}\n"
    out, _ = run_ok(tmp_path, {"p.go": src}, [prule("p", "pair($A, $B)", ["go"])])
    text = "pair(\n\t\talpha,\n\t\tbeta,\n\t)"
    assert out == [
        mt("p", "p.go", "go", src, text,
           captures={"$A": {"text": "alpha", "ranges": [rng(src, "alpha")]},
                     "$B": {"text": "beta", "ranges": [rng(src, "beta")]}}),
    ]


def test_rust_pattern_with_fix_applied(tmp_path):
    src = "fn main() {\n    let v = opt.unwrap();\n    let w = other.unwrap();\n}\n"
    rules = [{"id": "unwrap", "kind": "pattern", "languages": ["rust"],
              "pattern": "$E.unwrap()", "fix": fix('$E.expect("checked")')}]
    out, root = run_ok(tmp_path, {"m.rs": src}, rules, ["--apply-fixes"])
    assert [r.get("event") for r in out] == [None, "fix", None, "fix"]
    assert out[0]["match"] == "opt.unwrap()"
    assert out[1] == fx("unwrap", "m.rs", "rust", src, "opt.unwrap()",
                        'opt.expect("checked")', True)
    assert out[3] == fx("unwrap", "m.rs", "rust", src, "other.unwrap()",
                        'other.expect("checked")', True)
    assert read(root, "m.rs") == (
        'fn main() {\n    let v = opt.expect("checked");\n'
        '    let w = other.expect("checked");\n}\n')


def test_pattern_language_restriction_among_new_languages(tmp_path):
    files = {
        "a.go": "package a\nfunc f() { foo(1) }\n",
        "b.rs": "fn f() { foo(1); }\n",
        "C.java": "class C { void f() { foo(1); } }\n",
    }
    out, _ = run_ok(tmp_path, files, [prule("p", "foo($X)", ["java", "go"])])
    assert [(r["file"], r["language"], r["match"]) for r in out] == [
        ("C.java", "java", "foo(1)"),
        ("a.go", "go", "foo(1)"),
    ]


def test_pattern_default_languages_include_new_ones(tmp_path):
    files = {
        "a.go": "package a\nfunc f() { foo(1) }\n",
        "b.rs": "fn f() { foo(1); }\n",
        "C.java": "class C { void f() { foo(1); } }\n",
        "d.py": "foo(1)\n",
    }
    out, _ = run_ok(tmp_path, files, [{"id": "p", "kind": "pattern", "pattern": "foo($X)"}])
    assert [(r["file"], r["language"], r["match"]) for r in out] == [
        ("C.java", "java", "foo(1)"),
        ("a.go", "go", "foo(1)"),
        ("b.rs", "rust", "foo(1)"),
        ("d.py", "python", "foo(1)"),
    ]


# --------------------------------------------------------------------------
# Selector rules
# --------------------------------------------------------------------------


def sel(rule_id, selector, langs, **extra):
    return dict({"id": rule_id, "kind": "selector", "selector": selector, "languages": langs},
                **extra)


@pytest.mark.parametrize(
    "fname,lang,src,ret_text",
    [
        ("A.java", "java", "class A {\n  int f() {\n    return 7;\n  }\n}\n", "return 7"),
        ("a.go", "go", "package a\n\nfunc f() int {\n\treturn 7\n}\n", "return 7"),
        ("a.rs", "rust", "fn f() -> i32 {\n    return 7;\n}\n", "return 7"),
    ],
)
def test_selector_return_statement_new_languages(tmp_path, fname, lang, src, ret_text):
    out, _ = run_ok(tmp_path, {fname: src}, [sel("ret", "return_statement", [lang])])
    assert len(out) == 1
    r = out[0]
    assert r["rule_id"] == "ret" and r["file"] == fname and r["language"] == lang
    assert r["start"] == span(src, ret_text)[0]
    assert r["match"].startswith(ret_text)
    assert "captures" not in r


def test_selector_go_comments(tmp_path):
    src = 'package a\n// one\nvar s = "// not"\n/* two */\n'
    out, _ = run_ok(tmp_path, {"a.go": src}, [sel("c", "comment", ["go"])])
    assert out == [
        mt("c", "a.go", "go", src, "// one"),
        mt("c", "a.go", "go", src, "/* two */"),
    ]


def test_selector_java_comments(tmp_path):
    src = 'class A { // one\n  String s = "/* not */";\n  /* two */ }\n'
    out, _ = run_ok(tmp_path, {"A.java": src}, [sel("c", "comment", ["java"])])
    assert out == [
        mt("c", "A.java", "java", src, "// one"),
        mt("c", "A.java", "java", src, "/* two */"),
    ]


def test_selector_rust_comments(tmp_path):
    src = 'fn main() { // one\n    let s = "// not";\n}\n/* two */\n'
    out, _ = run_ok(tmp_path, {"m.rs": src}, [sel("c", "comment", ["rust"])])
    assert out == [
        mt("c", "m.rs", "rust", src, "// one"),
        mt("c", "m.rs", "rust", src, "/* two */"),
    ]


def test_selector_haskell_comments_with_fix(tmp_path):
    src = 'module M where\n-- one\nx = "-- not"\n{- two -}\ny = 1\n'
    rules = [sel("c", "comment", ["haskell"], fix=fix(""))]
    out, root = run_ok(tmp_path, {"M.hs": src}, rules, ["--apply-fixes"])
    assert out == [
        mt("c", "M.hs", "haskell", src, "-- one"),
        fx("c", "M.hs", "haskell", src, "-- one", "", True),
        mt("c", "M.hs", "haskell", src, "{- two -}"),
        fx("c", "M.hs", "haskell", src, "{- two -}", "", True),
    ]
    assert read(root, "M.hs") == 'module M where\n\nx = "-- not"\n\ny = 1\n'


def test_selector_language_filter_new_languages(tmp_path):
    files = {
        "a.go": "package a\nfunc f() int { return 1 }\n",
        "B.java": "class B { int f() { return 2; } }\n",
        "c.rs": "fn f() -> i32 { return 3; }\n",
        "d.py": "def f():\n    return 4\n",
    }
    out, _ = run_ok(tmp_path, files, [sel("ret", "return_statement", ["go", "rust"])])
    assert [(r["file"], r["language"]) for r in out] == [("a.go", "go"), ("c.rs", "rust")]


def test_selector_java_fix_dry_run(tmp_path):
    src = "class A {\n  int f() {\n    return 7;\n  }\n}\n"
    rules = [sel("ret", "return_statement", ["java"], fix=fix("throw new E();"))]
    out, root = run_ok(tmp_path, {"A.java": src}, rules, ["--dry-run"])
    assert len(out) == 2
    assert out[1]["event"] == "fix" and out[1]["language"] == "java"
    assert out[1]["applied"] is False and out[1]["skipped_reason"] is None
    assert out[1]["replacement"] == "throw new E();"
    assert out[1]["start"] == span(src, "return 7")[0]
    assert read(root, "A.java") == src
