"""Acceptance tests for checkpoint 5: Rust, Java, Go and Haskell support.

Note: the coordinates in the specification's dry-run example are not
consistent with its own example sources (e.g. ``log.Println`` in
``func main() { log.Println("hi", 42) }`` starts at column 15, not 14).
These tests use the coordinates implied by the established conventions
(1-based line/col, end exclusive, code-point columns).
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 50


def run(root_dir, rules, tmp_path, extra_args=()):
    rules_file = Path(tmp_path) / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root_dir), "--rules", str(rules_file), *extra_args],
        capture_output=True,
        timeout=TIMEOUT,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    assert out == "" or out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def write(base, rel, content):
    p = Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content.encode("utf-8"))
    return p


def read(base, rel):
    return (Path(base) / rel).read_bytes().decode("utf-8")


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def match(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
    d = {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": pos(sl, sc),
        "end": pos(el, ec),
        "match": text,
    }
    if captures is not None:
        d["captures"] = captures
    return d


def fix(rule_id, file, lang, sl, sc, el, ec, replacement, applied, skipped=None):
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

SPEC_GO = 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n'
SPEC_RS = 'fn main() { println!("hi {}", 42); }\n'
SPEC_JAVA = 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n'
SPEC_HS = 'module Main where\nmain = putStrLn "hi"\n'


def build_spec_repo(repo):
    write(repo, "main.go", SPEC_GO)
    write(repo, "main.rs", SPEC_RS)
    write(repo, "Main.java", SPEC_JAVA)
    write(repo, "Main.hs", SPEC_HS)


def spec_matches():
    return [
        match("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'putStrLn "hi"',
              {"$MSG": cap('"hi"', rng(2, 17, 2, 21))}),
        match("java-no-system-out", "Main.java", "java", 1, 44, 1, 68, 'System.out.println("hi")',
              {"$X": cap('"hi"', rng(1, 63, 1, 67))}),
        match("go-no-log-println", "main.go", "go", 3, 15, 3, 36, 'log.Println("hi", 42)',
              {"$ARGS": cap('"hi", 42', rng(3, 27, 3, 35))}),
        match("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34, 'println!("hi {}", 42)',
              {"$MSG": cap('"hi {}", 42', rng(1, 22, 1, 33))}),
    ]


def spec_expected(applied):
    ms = spec_matches()
    reps = ['logInfo "hi"', 'logger.info("hi")', 'logger.Println("hi", 42)', 'log::info!("hi {}", 42)']
    out = []
    for mm, rep in zip(ms, reps):
        out.append(mm)
        out.append(fix(mm["rule_id"], mm["file"], mm["language"], mm["start"]["line"],
                       mm["start"]["col"], mm["end"]["line"], mm["end"]["col"], rep, applied))
    return out


def test_spec_example_dry_run(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--dry-run"]))
    assert out == spec_expected(False)
    assert read(repo, "main.go") == SPEC_GO
    assert read(repo, "main.rs") == SPEC_RS
    assert read(repo, "Main.java") == SPEC_JAVA
    assert read(repo, "Main.hs") == SPEC_HS


def test_spec_example_apply_fixes(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path, ["--apply-fixes"]))
    assert out == spec_expected(True)
    assert read(repo, "main.go") == 'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n'
    assert read(repo, "main.rs") == 'fn main() { log::info!("hi {}", 42); }\n'
    assert read(repo, "Main.java") == 'class Main { static void main(String[] a){ logger.info("hi"); } }\n'
    assert read(repo, "Main.hs") == 'module Main where\nmain = logInfo "hi"\n'


def test_spec_example_without_flags_only_matches(tmp_path):
    repo = tmp_path / "repo"
    build_spec_repo(repo)
    out = parse(run(repo, SPEC_RULES, tmp_path))
    assert out == spec_matches()
    assert read(repo, "main.go") == SPEC_GO


# ---------------------------------------------------------------- file discovery

NEW_EXT_LANG = [
    ("rs", "rust"),
    ("java", "java"),
    ("go", "go"),
    ("hs", "haskell"),
    ("lhs", "haskell"),
]


@pytest.mark.parametrize("ext,lang", NEW_EXT_LANG)
def test_new_extension_maps_to_language(tmp_path, ext, lang):
    repo = tmp_path / "repo"
    write(repo, f"dir/file.{ext}", "x token\n")
    out = parse(run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path))
    assert out == [match("r", f"dir/file.{ext}", lang, 1, 3, 1, 8, "token")]


def test_all_languages_together_sorted(tmp_path):
    repo = tmp_path / "repo"
    all_ext = NEW_EXT_LANG + [("py", "python"), ("js", "javascript"), ("cpp", "cpp")]
    for ext, _ in all_ext:
        write(repo, f"f.{ext}", "token\n")
    out = parse(run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path))
    assert out == [match("r", f"f.{ext}", lang, 1, 1, 1, 6, "token") for ext, lang in sorted(all_ext)]


@pytest.mark.parametrize("name", [
    "a.kt", "a.scala", "a.rb", "a.hsc", "a.gox", "a.jav", "a.rs.bak", "a.class", "rs", "go",
])
def test_other_extensions_still_ignored(tmp_path, name):
    repo = tmp_path / "repo"
    write(repo, name, "token\n")
    write(repo, "keep.go", "token\n")
    out = parse(run(repo, [{"id": "r", "kind": "exact", "pattern": "token"}], tmp_path))
    assert out == [match("r", "keep.go", "go", 1, 1, 1, 6, "token")]


# ---------------------------------------------------------------- languages field

def _seven_lang_repo(repo):
    write(repo, "a.py", "hit\n")
    write(repo, "b.js", "hit\n")
    write(repo, "c.cpp", "hit\n")
    write(repo, "d.rs", "hit\n")
    write(repo, "e.java", "hit\n")
    write(repo, "f.go", "hit\n")
    write(repo, "g.hs", "hit\n")


@pytest.mark.parametrize("lang,file", [
    ("rust", "d.rs"), ("java", "e.java"), ("go", "f.go"), ("haskell", "g.hs"),
])
def test_languages_single_new_language(tmp_path, lang, file):
    repo = tmp_path / "repo"
    _seven_lang_repo(repo)
    rules = [{"id": "r", "kind": "exact", "pattern": "hit", "languages": [lang]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [match("r", file, lang, 1, 1, 1, 4, "hit")]


def test_languages_mixed_subset(tmp_path):
    repo = tmp_path / "repo"
    _seven_lang_repo(repo)
    rules = [{"id": "r", "kind": "regex", "pattern": "h.t", "languages": ["haskell", "python", "rust"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("r", "a.py", "python", 1, 1, 1, 4, "hit"),
        match("r", "d.rs", "rust", 1, 1, 1, 4, "hit"),
        match("r", "g.hs", "haskell", 1, 1, 1, 4, "hit"),
    ]


def test_languages_all_seven_explicit(tmp_path):
    repo = tmp_path / "repo"
    _seven_lang_repo(repo)
    langs = ["cpp", "javascript", "python", "rust", "java", "go", "haskell"]
    rules = [{"id": "r", "kind": "exact", "pattern": "hit", "languages": langs}]
    out = parse(run(repo, rules, tmp_path))
    assert [r["file"] for r in out] == ["a.py", "b.js", "c.cpp", "d.rs", "e.java", "f.go", "g.hs"]
    assert [r["language"] for r in out] == ["python", "javascript", "cpp", "rust", "java", "go", "haskell"]


@pytest.mark.parametrize("bad", ["Rust", "JAVA", "golang", "Haskell", "kotlin", "hs", "rs"])
def test_unknown_language_still_rejected(tmp_path, bad):
    repo = tmp_path / "repo"
    _seven_lang_repo(repo)
    rules = [{"id": "r", "kind": "exact", "pattern": "hit", "languages": [bad]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
    assert proc.stdout == b""


# ---------------------------------------------------------------- pattern rules

def test_go_pattern_multiple_metavariables(tmp_path):
    repo = tmp_path / "repo"
    src = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Printf("%d", n)\n}\n'
    write(repo, "a.go", src)
    rules = [{"id": "pf", "kind": "pattern", "languages": ["go"], "pattern": "fmt.Printf($F, $V)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("pf", "a.go", "go", 6, 2, 6, 21, 'fmt.Printf("%d", n)',
              {"$F": cap('"%d"', rng(6, 13, 6, 17)), "$V": cap("n", rng(6, 19, 6, 20))}),
    ]


def test_go_pattern_ignores_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    src = ('package main\n'
           '// log.Println(x)\n'
           'var s = "log.Println(y)"\n'
           'func f() { log.Println(z) }\n')
    write(repo, "a.go", src)
    rules = [{"id": "p", "kind": "pattern", "languages": ["go"], "pattern": "log.Println($A)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("p", "a.go", "go", 4, 12, 4, 26, "log.Println(z)", {"$A": cap("z", rng(4, 24, 4, 25))}),
    ]


def test_java_pattern_method_call_with_metavariable_receiver(tmp_path):
    repo = tmp_path / "repo"
    src = ('class A {\n'
           '  boolean f(String a, String b) {\n'
           '    // a.equals(b)\n'
           '    return a.equals(b);\n'
           '  }\n'
           '}\n')
    write(repo, "A.java", src)
    rules = [{"id": "eq", "kind": "pattern", "languages": ["java"], "pattern": "$O.equals($P)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("eq", "A.java", "java", 4, 12, 4, 23, "a.equals(b)",
              {"$O": cap("a", rng(4, 12, 4, 13)), "$P": cap("b", rng(4, 21, 4, 22))}),
    ]


def test_java_pattern_whitespace_insensitive_multiline(tmp_path):
    repo = tmp_path / "repo"
    src = ('class A {\n'
           '  void f() {\n'
           '    System.out.println(\n'
           '        x);\n'
           '  }\n'
           '}\n')
    write(repo, "A.java", src)
    rules = [{"id": "so", "kind": "pattern", "languages": ["java"], "pattern": "System.out.println($X)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("so", "A.java", "java", 3, 5, 4, 11, "System.out.println(\n        x)",
              {"$X": cap("x", rng(4, 9, 4, 10))}),
    ]


def test_rust_pattern_repeated_metavariable(tmp_path):
    repo = tmp_path / "repo"
    src = 'fn f(a: i32, b: i32) -> i32 {\n    let x = a + a;\n    let y = a + b;\n    x + y\n}\n'
    write(repo, "lib.rs", src)
    rules = [{"id": "dbl", "kind": "pattern", "languages": ["rust"], "pattern": "$E + $E"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("dbl", "lib.rs", "rust", 2, 13, 2, 18, "a + a",
              {"$E": cap("a", rng(2, 13, 2, 14), rng(2, 17, 2, 18))}),
    ]


def test_rust_pattern_ignores_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    src = ('// unwrap_or(x)\n'
           'fn f(o: Option<i32>) -> i32 {\n'
           '    let _s = "o.unwrap_or(1)";\n'
           '    o.unwrap_or(0)\n'
           '}\n')
    write(repo, "lib.rs", src)
    rules = [{"id": "u", "kind": "pattern", "languages": ["rust"], "pattern": "$R.unwrap_or($D)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("u", "lib.rs", "rust", 4, 5, 4, 19, "o.unwrap_or(0)",
              {"$R": cap("o", rng(4, 5, 4, 6)), "$D": cap("0", rng(4, 17, 4, 18))}),
    ]


def test_haskell_pattern_ignores_comments_and_strings(tmp_path):
    repo = tmp_path / "repo"
    src = ('module M where\n'
           '-- putStrLn x\n'
           'a = "putStrLn y"\n'
           'b = putStrLn msg\n')
    write(repo, "M.hs", src)
    rules = [{"id": "h", "kind": "pattern", "languages": ["haskell"], "pattern": "putStrLn $M"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("h", "M.hs", "haskell", 4, 5, 4, 17, "putStrLn msg", {"$M": cap("msg", rng(4, 14, 4, 17))}),
    ]


def test_pattern_restricted_to_listed_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.go", "package main\nfunc f() { foo(1) }\n")
    write(repo, "B.java", "class B { void f() { foo(2); } }\n")
    write(repo, "c.js", "foo(3);\n")
    write(repo, "d.py", "foo(4)\n")
    rules = [{"id": "foo", "kind": "pattern", "languages": ["go", "java"], "pattern": "foo($A)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("foo", "B.java", "java", 1, 22, 1, 28, "foo(2)", {"$A": cap("2", rng(1, 26, 1, 27))}),
        match("foo", "a.go", "go", 2, 12, 2, 18, "foo(1)", {"$A": cap("1", rng(2, 16, 2, 17))}),
    ]


# ---------------------------------------------------------------- selector rules

def test_selector_comment_in_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.go", "package main // go\n")
    write(repo, "B.java", "class B {} // java\n")
    write(repo, "c.rs", "fn main() {} // rust\n")
    write(repo, "d.hs", "main = pure () -- hs\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("c", "B.java", "java", 1, 12, 1, 19, "// java"),
        match("c", "a.go", "go", 1, 14, 1, 19, "// go"),
        match("c", "c.rs", "rust", 1, 14, 1, 21, "// rust"),
        match("c", "d.hs", "haskell", 1, 16, 1, 21, "-- hs"),
    ]


def test_selector_comment_respects_new_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.go", "package main // go\n")
    write(repo, "c.rs", "fn main() {} // rust\n")
    write(repo, "e.js", "// js\n")
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["rust"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [match("c", "c.rs", "rust", 1, 14, 1, 21, "// rust")]


def test_selector_return_statement_go_and_java(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.go", "package main\nfunc f() int {\n\treturn 1\n}\n")
    write(repo, "B.java", "class B {\n  int f() {\n    return 2;\n  }\n}\n")
    rules = [{"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["go", "java"]}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        match("ret", "B.java", "java", 3, 5, 3, 14, "return 2;"),
        match("ret", "a.go", "go", 3, 2, 3, 10, "return 1"),
    ]
    for r in out:
        assert "captures" not in r


def test_selector_with_fix_apply_in_go(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.go", "package main\n// drop me\nfunc f() {}\n")
    rules = [{"id": "strip", "kind": "selector", "selector": "comment", "languages": ["go"],
              "fix": {"kind": "replace", "template": "// kept"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("strip", "a.go", "go", 2, 1, 2, 11, "// drop me"),
        fix("strip", "a.go", "go", 2, 1, 2, 11, "// kept", True),
    ]
    assert read(repo, "a.go") == "package main\n// kept\nfunc f() {}\n"


def test_selector_invalid_value_still_error_for_new_language(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.go", "package main\n")
    rules = [{"id": "bad", "kind": "selector", "selector": "not_a_node_type", "languages": ["go"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0


# ---------------------------------------------------------------- fixes across new languages

def test_apply_multiple_fixes_in_java_file(tmp_path):
    repo = tmp_path / "repo"
    src = ('class A {\n'
           '  void f() {\n'
           '    System.out.println(1);\n'
           '    System.out.println("two");\n'
           '  }\n'
           '}\n')
    write(repo, "A.java", src)
    rules = [{"id": "so", "kind": "pattern", "languages": ["java"], "pattern": "System.out.println($X)",
              "fix": {"kind": "replace", "template": "log($X)"}}]
    out = parse(run(repo, rules, tmp_path, ["--apply-fixes"]))
    assert out == [
        match("so", "A.java", "java", 3, 5, 3, 26, "System.out.println(1)", {"$X": cap("1", rng(3, 24, 3, 25))}),
        fix("so", "A.java", "java", 3, 5, 3, 26, "log(1)", True),
        match("so", "A.java", "java", 4, 5, 4, 30, 'System.out.println("two")',
              {"$X": cap('"two"', rng(4, 24, 4, 29))}),
        fix("so", "A.java", "java", 4, 5, 4, 30, 'log("two")', True),
    ]
    assert read(repo, "A.java") == 'class A {\n  void f() {\n    log(1);\n    log("two");\n  }\n}\n'


def test_regex_fix_on_lhs_file(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "Lit.lhs", "> main = undefined\n")
    rules = [{"id": "u", "kind": "regex", "pattern": "undefined", "languages": ["haskell"],
              "fix": {"kind": "replace", "template": "error \"todo\""}}]
    out = parse(run(repo, rules, tmp_path, ["--dry-run"]))
    assert out == [
        match("u", "Lit.lhs", "haskell", 1, 10, 1, 19, "undefined"),
        fix("u", "Lit.lhs", "haskell", 1, 10, 1, 19, 'error "todo"', False),
    ]
    assert read(repo, "Lit.lhs") == "> main = undefined\n"
