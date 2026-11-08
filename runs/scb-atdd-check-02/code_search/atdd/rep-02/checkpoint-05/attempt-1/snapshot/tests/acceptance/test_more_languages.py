"""Acceptance tests for Rust, Java, Go and Haskell support (checkpoint 5).

Note: the column numbers printed in the specification's example output are not
consistent with the example sources (e.g. the Haskell match `putStrLn "hi"`
starting at col 8 cannot end at col 24). The match texts, capture texts and
replacements are taken from the spec; positions are derived from the sources
using the 1-based, end-exclusive, character-column convention established in
earlier checkpoints.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "code_search.py"


def setup(tmp_path, files, rules):
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return repo, rules_file


def run(tmp_path, files, rules, *extra):
    repo, rules_file = setup(tmp_path, files, rules)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), str(repo), "--rules", str(rules_file), *extra],
        capture_output=True,
        cwd=str(tmp_path),
        timeout=120,
    )
    return repo, proc


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n")
    return [json.loads(line) for line in out.splitlines()]


def read(repo, rel):
    return (repo / rel).read_bytes().decode("utf-8")


def pos(line, col):
    return {"line": line, "col": col}


def locate(src, needle, occurrence=0):
    """Return (start_pos, end_pos) of `needle` in `src` (1-based, end-exclusive)."""
    idx = -1
    for _ in range(occurrence + 1):
        idx = src.index(needle, idx + 1)
    return _offset_pos(src, idx), _offset_pos(src, idx + len(needle))


def _offset_pos(src, off):
    line = src.count("\n", 0, off) + 1
    col = off - (src.rfind("\n", 0, off) + 1) + 1
    return pos(line, col)


def pmatch(rule_id, file, lang, src, text, captures):
    s, e = locate(src, text)
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": s,
        "end": e,
        "match": text,
        "captures": {
            k: {"text": t, "ranges": [dict(zip(("start", "end"), locate(src, t)))]}
            for k, t in captures.items()
        },
    }


def pfix(rule_id, file, lang, src, text, replacement, applied):
    s, e = locate(src, text)
    return {
        "event": "fix",
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": s,
        "end": e,
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": None,
    }


def smatch(rule_id, file, lang, src, text, occurrence=0):
    s, e = locate(src, text, occurrence)
    return {
        "rule_id": rule_id,
        "file": file,
        "language": lang,
        "start": s,
        "end": e,
        "match": text,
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

SPEC_FILES = {"main.go": GO_SRC, "main.rs": RS_SRC, "Main.java": JAVA_SRC, "Main.hs": HS_SRC}


def spec_expected(applied):
    return [
        # File order: "Main.hs" < "Main.java" < "main.go" < "main.rs" (code-point order).
        pmatch("hs-avoid-putStrLn", "Main.hs", "haskell", HS_SRC, 'putStrLn "hi"', {"$MSG": '"hi"'}),
        pfix("hs-avoid-putStrLn", "Main.hs", "haskell", HS_SRC, 'putStrLn "hi"', 'logInfo "hi"', applied),
        pmatch("java-no-system-out", "Main.java", "java", JAVA_SRC, 'System.out.println("hi")', {"$X": '"hi"'}),
        pfix("java-no-system-out", "Main.java", "java", JAVA_SRC, 'System.out.println("hi")',
             'logger.info("hi")', applied),
        pmatch("go-no-log-println", "main.go", "go", GO_SRC, 'log.Println("hi", 42)', {"$ARGS": '"hi", 42'}),
        pfix("go-no-log-println", "main.go", "go", GO_SRC, 'log.Println("hi", 42)',
             'logger.Println("hi", 42)', applied),
        pmatch("rust-no-println-macro", "main.rs", "rust", RS_SRC, 'println!("hi {}", 42)',
               {"$MSG": '"hi {}", 42'}),
        pfix("rust-no-println-macro", "main.rs", "rust", RS_SRC, 'println!("hi {}", 42)',
             'log::info!("hi {}", 42)', applied),
    ]


def test_spec_example_dry_run(tmp_path):
    repo, proc = run(tmp_path, SPEC_FILES, SPEC_RULES, "--dry-run")
    assert parse(proc) == spec_expected(False)
    for rel, src in SPEC_FILES.items():
        assert read(repo, rel) == src


def test_spec_example_apply_fixes(tmp_path):
    repo, proc = run(tmp_path, SPEC_FILES, SPEC_RULES, "--apply-fixes")
    assert parse(proc) == spec_expected(True)
    assert read(repo, "main.go") == GO_SRC.replace('log.Println("hi", 42)', 'logger.Println("hi", 42)')
    assert read(repo, "main.rs") == RS_SRC.replace('println!("hi {}", 42)', 'log::info!("hi {}", 42)')
    assert read(repo, "Main.java") == JAVA_SRC.replace('System.out.println("hi")', 'logger.info("hi")')
    assert read(repo, "Main.hs") == HS_SRC.replace('putStrLn "hi"', 'logInfo "hi"')


def test_spec_example_without_flags_matches_only(tmp_path):
    repo, proc = run(tmp_path, SPEC_FILES, SPEC_RULES)
    got = parse(proc)
    assert got == [r for r in spec_expected(False) if "event" not in r]
    for rel, src in SPEC_FILES.items():
        assert read(repo, rel) == src


# ---------------------------------------------------------------- file discovery


@pytest.mark.parametrize(
    "name,lang",
    [
        ("a.rs", "rust"),
        ("A.java", "java"),
        ("a.go", "go"),
        ("a.hs", "haskell"),
        ("a.lhs", "haskell"),
    ],
)
def test_each_new_extension_maps_to_language(tmp_path, name, lang):
    rules = [{"id": "t", "kind": "exact", "pattern": "TODO"}]
    _, proc = run(tmp_path, {name: "-- TODO here\n"}, rules)
    assert parse(proc) == [
        {
            "rule_id": "t",
            "file": name,
            "language": lang,
            "start": pos(1, 4),
            "end": pos(1, 8),
            "match": "TODO",
        }
    ]


def test_unrelated_extensions_still_ignored(tmp_path):
    rules = [{"id": "t", "kind": "exact", "pattern": "TODO"}]
    files = {
        "a.kt": "TODO\n",
        "a.scala": "TODO\n",
        "a.rlib": "TODO\n",
        "a.class": "TODO\n",
        "a.gox": "TODO\n",
        "a.hsc": "TODO\n",
        "a.ts": "TODO\n",
        "b.go": "TODO\n",
    }
    _, proc = run(tmp_path, files, rules)
    assert [(r["file"], r["language"]) for r in parse(proc)] == [("b.go", "go")]


def test_default_languages_include_all_seven(tmp_path):
    rules = [{"id": "t", "kind": "exact", "pattern": "TODO"}]
    files = {
        "a.py": "TODO\n",
        "b.js": "TODO\n",
        "c.cpp": "TODO\n",
        "d.rs": "TODO\n",
        "e.java": "TODO\n",
        "f.go": "TODO\n",
        "g.hs": "TODO\n",
    }
    _, proc = run(tmp_path, files, rules)
    assert [(r["file"], r["language"]) for r in parse(proc)] == [
        ("a.py", "python"),
        ("b.js", "javascript"),
        ("c.cpp", "cpp"),
        ("d.rs", "rust"),
        ("e.java", "java"),
        ("f.go", "go"),
        ("g.hs", "haskell"),
    ]


@pytest.mark.parametrize(
    "langs,expected",
    [
        (["rust"], ["d.rs"]),
        (["java"], ["e.java"]),
        (["go"], ["f.go"]),
        (["haskell"], ["g.hs", "h.lhs"]),
        (["go", "python", "haskell"], ["a.py", "f.go", "g.hs", "h.lhs"]),
    ],
)
def test_language_filter_new_languages(tmp_path, langs, expected):
    rules = [{"id": "r", "kind": "regex", "pattern": "FIXME", "languages": langs}]
    files = {
        "a.py": "FIXME\n",
        "b.js": "FIXME\n",
        "d.rs": "FIXME\n",
        "e.java": "FIXME\n",
        "f.go": "FIXME\n",
        "g.hs": "FIXME\n",
        "h.lhs": "FIXME\n",
    }
    _, proc = run(tmp_path, files, rules)
    assert [r["file"] for r in parse(proc)] == expected


@pytest.mark.parametrize("bad", ["Rust", "JAVA", "golang", "hs", "kotlin"])
def test_unknown_or_miscased_language_rejected(tmp_path, bad):
    rules = [{"id": "r", "kind": "exact", "pattern": "x", "languages": [bad]}]
    _, proc = run(tmp_path, {"a.go": "x\n"}, rules)
    assert proc.returncode != 0


# ---------------------------------------------------------------- pattern rules


def test_go_pattern_single_arg_and_comments_ignored(tmp_path):
    src = (
        "package main\n"
        "\n"
        "func f() {\n"
        "\t// foo(1)\n"
        '\ts := "foo(2)"\n'
        "\tfoo(x + 1)\n"
        "\t_ = s\n"
        "}\n"
    )
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($X)", "languages": ["go"]}]
    _, proc = run(tmp_path, {"a.go": src}, rules)
    assert parse(proc) == [pmatch("p", "a.go", "go", src, "foo(x + 1)", {"$X": "x + 1"})]


def test_java_pattern_method_call_capture(tmp_path):
    src = (
        "class A {\n"
        "  void f() {\n"
        "    // list.add(1);\n"
        "    list.add(item);\n"
        "  }\n"
        "}\n"
    )
    rules = [{"id": "p", "kind": "pattern", "pattern": "list.add($E)", "languages": ["java"]}]
    _, proc = run(tmp_path, {"A.java": src}, rules)
    assert parse(proc) == [pmatch("p", "A.java", "java", src, "list.add(item)", {"$E": "item"})]


def test_rust_pattern_function_call(tmp_path):
    src = "fn main() {\n    // drop(a);\n    let v = compute(42);\n}\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "compute($N)", "languages": ["rust"]}]
    _, proc = run(tmp_path, {"m.rs": src}, rules)
    assert parse(proc) == [pmatch("p", "m.rs", "rust", src, "compute(42)", {"$N": "42"})]


def test_haskell_pattern_application(tmp_path):
    src = "module M where\n-- print x\nmain = print 42\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "print $V", "languages": ["haskell"]}]
    _, proc = run(tmp_path, {"M.hs": src}, rules)
    assert parse(proc) == [pmatch("p", "M.hs", "haskell", src, "print 42", {"$V": "42"})]


def test_pattern_default_languages_include_new_ones(tmp_path):
    files = {
        "a.py": "foo(1)\n",
        "b.go": "package b\n\nvar x = foo(1)\n",
        "c.java": "class C { int x = foo(1); }\n",
        "d.rs": "fn d() { foo(1); }\n",
    }
    rules = [{"id": "p", "kind": "pattern", "pattern": "foo($X)"}]
    _, proc = run(tmp_path, files, rules)
    got = parse(proc)
    assert [(r["file"], r["language"], r["match"], r["captures"]["$X"]["text"]) for r in got] == [
        ("a.py", "python", "foo(1)", "1"),
        ("b.go", "go", "foo(1)", "1"),
        ("c.java", "java", "foo(1)", "1"),
        ("d.rs", "rust", "foo(1)", "1"),
    ]
    for r in got:
        src = files[r["file"]]
        s, e = locate(src, "foo(1)")
        assert (r["start"], r["end"]) == (s, e)


def test_repeated_metavariable_in_go(tmp_path):
    src = "package m\n\nfunc f() bool { return a == a || a == b }\n"
    rules = [{"id": "p", "kind": "pattern", "pattern": "$X == $X", "languages": ["go"]}]
    _, proc = run(tmp_path, {"m.go": src}, rules)
    got = parse(proc)
    assert [(r["match"], r["captures"]["$X"]["text"], len(r["captures"]["$X"]["ranges"])) for r in got] == [
        ("a == a", "a", 2)
    ]


def test_java_fix_apply_multiple_in_file(tmp_path):
    src = (
        "class A {\n"
        "  void f() {\n"
        '    System.out.println("a");\n'
        '    System.out.println("b");\n'
        "  }\n"
        "}\n"
    )
    rules = [
        {
            "id": "j",
            "kind": "pattern",
            "pattern": "System.out.println($X)",
            "languages": ["java"],
            "fix": {"kind": "replace", "template": "log($X)"},
        }
    ]
    repo, proc = run(tmp_path, {"A.java": src}, rules, "--apply-fixes")
    got = parse(proc)
    assert [r.get("event") for r in got] == [None, "fix", None, "fix"]
    assert [r["replacement"] for r in got if r.get("event")] == ['log("a")', 'log("b")']
    assert all(r["applied"] is True for r in got if r.get("event"))
    assert read(repo, "A.java") == src.replace('System.out.println("a")', 'log("a")').replace(
        'System.out.println("b")', 'log("b")'
    )


# ---------------------------------------------------------------- selector rules


def test_selector_comment_new_languages(tmp_path):
    files = {
        "a.go": "package a // pkg\n",
        "b.hs": "module B where\n-- note\n",
        "c.java": "class C { /* c */ }\n",
        "d.rs": "// hi\nfn d() {}\n",
    }
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    _, proc = run(tmp_path, files, rules)
    assert parse(proc) == [
        smatch("c", "a.go", "go", files["a.go"], "// pkg"),
        smatch("c", "b.hs", "haskell", files["b.hs"], "-- note"),
        smatch("c", "c.java", "java", files["c.java"], "/* c */"),
        smatch("c", "d.rs", "rust", files["d.rs"], "// hi"),
    ]


def test_selector_return_statement_java_and_go(tmp_path):
    files = {
        "A.java": "class A {\n  int f() {\n    return 1;\n  }\n}\n",
        "b.go": "package b\n\nfunc f() int {\n\treturn 2\n}\n",
    }
    rules = [
        {"id": "ret", "kind": "selector", "selector": "return_statement", "languages": ["java", "go"]}
    ]
    _, proc = run(tmp_path, files, rules)
    assert parse(proc) == [
        smatch("ret", "A.java", "java", files["A.java"], "return 1;"),
        smatch("ret", "b.go", "go", files["b.go"], "return 2"),
    ]


def test_selector_with_fix_in_go(tmp_path):
    src = "package a\n\n// old\nvar x = 1\n"
    rules = [
        {
            "id": "cm",
            "kind": "selector",
            "selector": "comment",
            "languages": ["go"],
            "fix": {"kind": "replace", "template": "/* $MATCH */"},
        }
    ]
    repo, proc = run(tmp_path, {"a.go": src}, rules, "--apply-fixes")
    s, e = locate(src, "// old")
    assert parse(proc) == [
        smatch("cm", "a.go", "go", src, "// old"),
        {
            "event": "fix",
            "rule_id": "cm",
            "file": "a.go",
            "language": "go",
            "start": s,
            "end": e,
            "replacement": "/* // old */",
            "applied": True,
            "skipped_reason": None,
        },
    ]
    assert read(repo, "a.go") == src.replace("// old", "/* // old */")


def test_selector_restricted_to_other_language_skips_new_files(tmp_path):
    files = {"a.py": "# p\n", "b.go": "package b // g\n", "c.rs": "// r\n"}
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": ["python"]}]
    _, proc = run(tmp_path, files, rules)
    assert [r["file"] for r in parse(proc)] == ["a.py"]
