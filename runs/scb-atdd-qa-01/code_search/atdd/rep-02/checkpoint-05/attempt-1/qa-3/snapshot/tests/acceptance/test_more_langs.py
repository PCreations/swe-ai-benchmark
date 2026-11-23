"""Acceptance tests for checkpoint 5: Rust, Java, Go and Haskell support.

NOTE: the spec example output prints several columns that are inconsistent
with the 1-based, end-exclusive column convention established by earlier
checkpoints (e.g. `log.Println(...)` in `func main() { log.Println("hi", 42) }`
starts at col 15, not 14; `putStrLn "hi"` on `main = putStrLn "hi"` ends at
col 21, not 24 -- the line is only 20 characters long). The expectations
below follow the established convention; matched text, captures text,
replacements and languages follow the spec exactly.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"
TIMEOUT = 50

MATCH_KEYS = {"rule_id", "file", "language", "start", "end", "match"}
FIX_KEYS = {
    "event", "rule_id", "file", "language", "start", "end",
    "replacement", "applied", "skipped_reason",
}


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    result = []
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        if "event" in obj:
            assert set(obj) == FIX_KEYS, obj
        else:
            assert set(obj) - {"captures"} == MATCH_KEYS, obj
        result.append(obj)
    return result


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def pos(line, col):
    return {"line": line, "col": col}


def cap(text, *ranges):
    return {"text": text, "ranges": [
        {"start": pos(sl, sc), "end": pos(el, ec)} for sl, sc, el, ec in ranges
    ]}


def m(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
    obj = {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
    }
    if captures is not None:
        obj["captures"] = captures
    return obj


def fx(rule_id, file, lang, sl, sc, el, ec, replacement, applied, skipped=None):
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped,
    }


# ---------------------------------------------------------------- spec example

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

GO_SRC = 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n'
RS_SRC = 'fn main() { println!("hi {}", 42); }\n'
JAVA_SRC = 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n'
HS_SRC = 'module Main where\nmain = putStrLn "hi"\n'


def _spec_repo(repo):
    write(repo / "main.go", GO_SRC)
    write(repo / "main.rs", RS_SRC)
    write(repo / "Main.java", JAVA_SRC)
    write(repo / "Main.hs", HS_SRC)


def _spec_expected(applied):
    return [
        m("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'putStrLn "hi"',
          {"$MSG": cap('"hi"', (2, 17, 2, 21))}),
        fx("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'logInfo "hi"', applied),
        m("java-no-system-out", "Main.java", "java", 1, 44, 1, 68, 'System.out.println("hi")',
          {"$X": cap('"hi"', (1, 63, 1, 67))}),
        fx("java-no-system-out", "Main.java", "java", 1, 44, 1, 68, 'logger.info("hi")', applied),
        m("go-no-log-println", "main.go", "go", 3, 15, 3, 36, 'log.Println("hi", 42)',
          {"$ARGS": cap('"hi", 42', (3, 27, 3, 35))}),
        fx("go-no-log-println", "main.go", "go", 3, 15, 3, 36, 'logger.Println("hi", 42)', applied),
        m("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34, 'println!("hi {}", 42)',
          {"$MSG": cap('"hi {}", 42', (1, 22, 1, 33))}),
        fx("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34, 'log::info!("hi {}", 42)', applied),
    ]


def _by_file(objs, name):
    return [o for o in objs if o["file"] == name]


@pytest.mark.parametrize("name", ["main.go", "main.rs", "Main.java", "Main.hs"])
def test_spec_example_dry_run_per_language(tmp_path, name):
    repo = tmp_path / "repo"
    _spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--dry-run"]))
    assert _by_file(out, name) == _by_file(_spec_expected(False), name)
    for f, src in [("main.go", GO_SRC), ("main.rs", RS_SRC), ("Main.java", JAVA_SRC), ("Main.hs", HS_SRC)]:
        assert (repo / f).read_text(encoding="utf-8") == src


def test_spec_example_dry_run_full_output_sorted_by_file(tmp_path):
    repo = tmp_path / "repo"
    _spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--dry-run"]))
    # Files ordered lexicographically by path (established convention).
    assert out == _spec_expected(False)


def test_spec_example_apply_fixes(tmp_path):
    repo = tmp_path / "repo"
    _spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--apply-fixes"]))
    assert out == _spec_expected(True)
    assert (repo / "main.go").read_text(encoding="utf-8") == (
        'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n'
    )
    assert (repo / "main.rs").read_text(encoding="utf-8") == (
        'fn main() { log::info!("hi {}", 42); }\n'
    )
    assert (repo / "Main.java").read_text(encoding="utf-8") == (
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n'
    )
    assert (repo / "Main.hs").read_text(encoding="utf-8") == (
        'module Main where\nmain = logInfo "hi"\n'
    )


def test_spec_example_no_flag_only_matches(tmp_path):
    repo = tmp_path / "repo"
    _spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path))
    assert out == [o for o in _spec_expected(False) if "event" not in o]
    assert (repo / "main.go").read_text(encoding="utf-8") == GO_SRC


# ---------------------------------------------------------------- discovery / languages

NEW_EXTS = [
    ("a.go", "go"),
    ("b.hs", "haskell"),
    ("c.java", "java"),
    ("d.lhs", "haskell"),
    ("e.rs", "rust"),
]


def test_new_extensions_mapped_to_language(tmp_path):
    repo = tmp_path / "repo"
    for name, _ in NEW_EXTS:
        write(repo / name, "TOKEN\n")
    out = parse(run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], tmp_path))
    assert out == [m("t", name, lang, 1, 1, 1, 6, "TOKEN") for name, lang in NEW_EXTS]


def test_all_seven_languages_by_default(tmp_path):
    repo = tmp_path / "repo"
    files = [("a.cpp", "cpp"), ("b.js", "javascript"), ("c.py", "python"), ("d.rs", "rust"),
             ("e.java", "java"), ("f.go", "go"), ("g.hs", "haskell")]
    for name, _ in files:
        write(repo / name, "x TOKEN\n")
    out = parse(run(repo, [{"id": "t", "kind": "regex", "pattern": "TOK"}], tmp_path))
    assert out == [m("t", name, lang, 1, 3, 1, 6, "TOK") for name, lang in files]


def test_similar_extensions_not_scanned(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "keep.go", "TOKEN\n")
    for name in ["a.rlib", "b.class", "c.jar", "d.kt", "e.scala", "f.mod", "g.hsc",
                 "h.cabal", "i.rs.bak", "j.go.orig", "rs", "go", "k.ghs", "l.javax"]:
        write(repo / name, "TOKEN\n")
    out = parse(run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN"}], tmp_path))
    assert out == [m("t", "keep.go", "go", 1, 1, 1, 6, "TOKEN")]


@pytest.mark.parametrize("lang,expected_file", [
    ("rust", "d.rs"), ("java", "e.java"), ("go", "f.go"), ("haskell", "g.hs"),
])
def test_languages_filter_single_new_language(tmp_path, lang, expected_file):
    repo = tmp_path / "repo"
    for name in ["a.cpp", "b.js", "c.py", "d.rs", "e.java", "f.go", "g.hs"]:
        write(repo / name, "TOKEN\n")
    rules = [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": [lang]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [m("t", expected_file, lang, 1, 1, 1, 6, "TOKEN")]


def test_languages_filter_mixed_old_and_new(tmp_path):
    repo = tmp_path / "repo"
    for name in ["a.cpp", "b.js", "c.py", "d.rs", "e.java", "f.go", "g.hs", "h.lhs"]:
        write(repo / name, "TOKEN\n")
    rules = [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": ["python", "haskell"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("t", "c.py", "python", 1, 1, 1, 6, "TOKEN"),
        m("t", "g.hs", "haskell", 1, 1, 1, 6, "TOKEN"),
        m("t", "h.lhs", "haskell", 1, 1, 1, 6, "TOKEN"),
    ]


@pytest.mark.parametrize("bad", ["Rust", "golang", "Java", "hs", "kotlin"])
def test_unknown_or_miscased_language_rejected(tmp_path, bad):
    repo = tmp_path / "repo"
    write(repo / "a.go", "TOKEN\n")
    proc = run(repo, [{"id": "t", "kind": "exact", "pattern": "TOKEN", "languages": [bad]}], tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_nested_dirs_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "src" / "lib.rs", "// TODO: a\n")
    write(repo / "cmd" / "app" / "main.go", "// TODO: b\n")
    write(repo / "com" / "x" / "App.java", "// TODO: c\n")
    rules = [{"id": "todo", "kind": "exact", "pattern": "TODO:"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("todo", "cmd/app/main.go", "go", 1, 4, 1, 9, "TODO:"),
        m("todo", "com/x/App.java", "java", 1, 4, 1, 9, "TODO:"),
        m("todo", "src/lib.rs", "rust", 1, 4, 1, 9, "TODO:"),
    ]


# ---------------------------------------------------------------- patterns


def test_go_pattern_whitespace_insensitive_and_not_in_strings(tmp_path):
    repo = tmp_path / "repo"
    src = ('package main\n'
           'func main() {\n'
           '\tfmt.Println( x )\n'
           '\ts := "fmt.Println(y)"\n'
           '\t// fmt.Println(z)\n'
           '\t_ = s\n'
           '}\n')
    write(repo / "a.go", src)
    rules = [{"id": "p", "kind": "pattern", "pattern": "fmt.Println($A)", "languages": ["go"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("p", "a.go", "go", 3, 2, 3, 18, "fmt.Println( x )", {"$A": cap("x", (3, 15, 3, 16))}),
    ]


def test_java_pattern_two_metavars(tmp_path):
    repo = tmp_path / "repo"
    src = ('class A {\n'
           '  void f() {\n'
           '    int r = Math.max(a, b);\n'
           '    int s = Math.min(a, b);\n'
           '  }\n'
           '}\n')
    write(repo / "A.java", src)
    rules = [{"id": "mx", "kind": "pattern", "pattern": "Math.max($X, $Y)", "languages": ["java"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("mx", "A.java", "java", 3, 13, 3, 27, "Math.max(a, b)",
          {"$X": cap("a", (3, 22, 3, 23)), "$Y": cap("b", (3, 25, 3, 26))}),
    ]


def test_rust_pattern_function_call(tmp_path):
    repo = tmp_path / "repo"
    src = 'fn main() {\n    let v = compute(1);\n    let w = other(2);\n}\n'
    write(repo / "lib.rs", src)
    rules = [{"id": "c", "kind": "pattern", "pattern": "compute($N)", "languages": ["rust"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("c", "lib.rs", "rust", 2, 13, 2, 23, "compute(1)", {"$N": cap("1", (2, 21, 2, 22))}),
    ]


def test_rust_repeated_metavariable_must_be_identical(tmp_path):
    repo = tmp_path / "repo"
    src = 'fn main() {\n    let a = eq(x, x);\n    let b = eq(x, y);\n}\n'
    write(repo / "lib.rs", src)
    rules = [{"id": "same", "kind": "pattern", "pattern": "eq($A, $A)", "languages": ["rust"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("same", "lib.rs", "rust", 2, 13, 2, 21, "eq(x, x)",
          {"$A": cap("x", (2, 16, 2, 17), (2, 19, 2, 20))}),
    ]


def test_haskell_pattern_multiple_matches(tmp_path):
    repo = tmp_path / "repo"
    src = ('module Main where\n'
           'main :: IO ()\n'
           'main = do\n'
           '  putStrLn "a"\n'
           '  print 1\n'
           '  putStrLn name\n')
    write(repo / "Main.hs", src)
    rules = [{"id": "p", "kind": "pattern", "pattern": "putStrLn $MSG", "languages": ["haskell"],
              "fix": {"kind": "replace", "template": "logInfo $MSG"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        m("p", "Main.hs", "haskell", 4, 3, 4, 15, 'putStrLn "a"', {"$MSG": cap('"a"', (4, 12, 4, 15))}),
        fx("p", "Main.hs", "haskell", 4, 3, 4, 15, 'logInfo "a"', True),
        m("p", "Main.hs", "haskell", 6, 3, 6, 16, "putStrLn name", {"$MSG": cap("name", (6, 12, 6, 16))}),
        fx("p", "Main.hs", "haskell", 6, 3, 6, 16, "logInfo name", True),
    ]
    assert (repo / "Main.hs").read_text(encoding="utf-8") == (
        'module Main where\n'
        'main :: IO ()\n'
        'main = do\n'
        '  logInfo "a"\n'
        '  print 1\n'
        '  logInfo name\n'
    )


def test_pattern_rule_only_applies_to_listed_new_language(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.go", 'package main\nfunc main() { foo(1) }\n')
    write(repo / "b.rs", 'fn main() { foo(1); }\n')
    write(repo / "c.java", 'class C { void m() { foo(1); } }\n')
    rules = [{"id": "f", "kind": "pattern", "pattern": "foo($A)", "languages": ["rust", "java"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("f", "b.rs", "rust", 1, 13, 1, 19, "foo(1)", {"$A": cap("1", (1, 17, 1, 18))}),
        m("f", "c.java", "java", 1, 22, 1, 28, "foo(1)", {"$A": cap("1", (1, 26, 1, 27))}),
    ]


# ---------------------------------------------------------------- selectors


def test_selector_comment_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.go", "package main // go comment\n")
    write(repo / "b.hs", "x = 1 -- hs comment\n")
    write(repo / "c.java", "class C {} // java comment\n")
    write(repo / "d.rs", "fn f() {} // rs comment\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("c", "a.go", "go", 1, 14, 1, 27, "// go comment"),
        m("c", "b.hs", "haskell", 1, 7, 1, 20, "-- hs comment"),
        m("c", "c.java", "java", 1, 12, 1, 27, "// java comment"),
        m("c", "d.rs", "rust", 1, 11, 1, 24, "// rs comment"),
    ]


def test_selector_comment_restricted_to_new_language(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.py", "# py\n")
    write(repo / "b.rs", "// rs\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["rust"]}]
    assert parse(run(repo, rules, tmp_path)) == [m("c", "b.rs", "rust", 1, 1, 1, 6, "// rs")]


def test_selector_comment_fix_on_go(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.go", "package main\n// old\nfunc main() {}\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["go"],
              "fix": {"kind": "replace", "template": "// new"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        m("c", "a.go", "go", 2, 1, 2, 7, "// old"),
        fx("c", "a.go", "go", 2, 1, 2, 7, "// new", True),
    ]
    assert (repo / "a.go").read_text(encoding="utf-8") == "package main\n// new\nfunc main() {}\n"


def test_selector_unknown_node_rejected_for_new_language(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.go", "package main\n")
    rules = [{"id": "s", "kind": "selector", "selector": "not_a_node_type", "languages": ["go"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
