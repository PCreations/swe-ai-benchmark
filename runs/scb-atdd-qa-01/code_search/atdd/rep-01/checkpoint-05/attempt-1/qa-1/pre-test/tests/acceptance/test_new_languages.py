"""Acceptance tests for checkpoint 5: Rust, Java, Go and Haskell support.

Positions are 1-based lines/columns with exclusive end columns (the convention
established by earlier checkpoints).  The specification's example output is
"shortened" and its coordinates are not self-consistent, so expected positions
here are derived from the source text.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "code_search.py"
TIMEOUT = 50


def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def run(repo: Path, rules, tmp_path: Path, *extra):
    rules_file = tmp_path / "rules_input.json"
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(repo), "--rules", str(rules_file), *extra],
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        cwd=str(tmp_path),
    )


def parse(proc):
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    if out == "":
        return []
    assert out.endswith("\n"), f"output must end with newline: {out!r}"
    return [json.loads(line) for line in out.split("\n")[:-1]]


def make_repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    for name, content in files.items():
        write(repo / name, content)
    return repo


def pos(line, col):
    return {"line": line, "col": col}


def rng(sl, sc, el, ec):
    return {"start": pos(sl, sc), "end": pos(el, ec)}


def cap(text, *ranges):
    return {"text": text, "ranges": list(ranges)}


def mt(rule_id, file, lang, sl, sc, el, ec, text, captures=None):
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


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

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

SPEC_FILES = {
    "main.go": 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n',
    "main.rs": 'fn main() { println!("hi {}", 42); }\n',
    "Main.java": 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n',
    "Main.hs": 'module Main where\nmain = putStrLn "hi"\n',
}


def spec_entries(applied):
    return {
        "main.go": [
            mt("go-no-log-println", "main.go", "go", 3, 15, 3, 36, 'log.Println("hi", 42)',
               {"$ARGS": cap('"hi", 42', rng(3, 27, 3, 35))}),
            fx("go-no-log-println", "main.go", "go", 3, 15, 3, 36,
               'logger.Println("hi", 42)', applied),
        ],
        "main.rs": [
            mt("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34, 'println!("hi {}", 42)',
               {"$MSG": cap('"hi {}", 42', rng(1, 22, 1, 33))}),
            fx("rust-no-println-macro", "main.rs", "rust", 1, 13, 1, 34,
               'log::info!("hi {}", 42)', applied),
        ],
        "Main.java": [
            mt("java-no-system-out", "Main.java", "java", 1, 44, 1, 68, 'System.out.println("hi")',
               {"$X": cap('"hi"', rng(1, 63, 1, 67))}),
            fx("java-no-system-out", "Main.java", "java", 1, 44, 1, 68, 'logger.info("hi")', applied),
        ],
        "Main.hs": [
            mt("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'putStrLn "hi"',
               {"$MSG": cap('"hi"', rng(2, 17, 2, 21))}),
            fx("hs-avoid-putStrLn", "Main.hs", "haskell", 2, 8, 2, 21, 'logInfo "hi"', applied),
        ],
    }


def test_spec_positions_sanity():
    # Guard against mistakes in the hand-computed expected coordinates above.
    for name, entries in spec_entries(False).items():
        lines = SPEC_FILES[name].split("\n")
        m = entries[0]
        line = lines[m["start"]["line"] - 1]
        assert line[m["start"]["col"] - 1:m["end"]["col"] - 1] == m["match"]
        for c in m["captures"].values():
            r = c["ranges"][0]
            assert line[r["start"]["col"] - 1:r["end"]["col"] - 1] == c["text"]


def _group_by_file(results):
    grouped = {}
    for r in results:
        grouped.setdefault(r["file"], []).append(r)
    return grouped


def test_spec_example_dry_run(tmp_path):
    repo = make_repo(tmp_path, SPEC_FILES)
    results = parse(run(repo, SPEC_RULES, tmp_path, "--dry-run"))
    assert _group_by_file(results) == spec_entries(False)
    # Files must be grouped contiguously and sorted by path.
    files = [r["file"] for r in results]
    assert files == sorted(files)
    for name, content in SPEC_FILES.items():
        assert read(repo / name) == content


def test_spec_example_apply_fixes(tmp_path):
    repo = make_repo(tmp_path, SPEC_FILES)
    results = parse(run(repo, SPEC_RULES, tmp_path, "--apply-fixes"))
    assert _group_by_file(results) == spec_entries(True)
    assert read(repo / "main.go") == 'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n'
    assert read(repo / "main.rs") == 'fn main() { log::info!("hi {}", 42); }\n'
    assert read(repo / "Main.java") == 'class Main { static void main(String[] a){ logger.info("hi"); } }\n'
    assert read(repo / "Main.hs") == 'module Main where\nmain = logInfo "hi"\n'


def test_spec_example_no_flag_prints_only_matches(tmp_path):
    repo = make_repo(tmp_path, SPEC_FILES)
    results = parse(run(repo, SPEC_RULES, tmp_path))
    expected = {k: [v[0]] for k, v in spec_entries(False).items()}
    assert _group_by_file(results) == expected
    for name, content in SPEC_FILES.items():
        assert read(repo / name) == content


# ---------------------------------------------------------------------------
# Language enum / file discovery
# ---------------------------------------------------------------------------

EXT_CASES = [
    ("a.rs", "rust"),
    ("B.java", "java"),
    ("c.go", "go"),
    ("d.hs", "haskell"),
    ("e.lhs", "haskell"),
]


@pytest.mark.parametrize("name,lang", EXT_CASES)
def test_extension_maps_to_language_with_default_languages(tmp_path, name, lang):
    repo = make_repo(tmp_path, {name: "x TODO here\n"})
    rules = [{"id": "todo", "kind": "exact", "pattern": "TODO"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [mt("todo", name, lang, 1, 3, 1, 7, "TODO")]


@pytest.mark.parametrize("name,lang", EXT_CASES)
def test_explicit_new_language_accepted(tmp_path, name, lang):
    repo = make_repo(tmp_path, {name: "TODO\n", "other.py": "TODO\n"})
    rules = [{"id": "todo", "kind": "regex", "pattern": "TO+DO", "languages": [lang]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [mt("todo", name, lang, 1, 1, 1, 5, "TODO")]


def test_all_seven_languages_together_sorted_by_file(tmp_path):
    files = {
        "a.cpp": "TODO\n",
        "b.js": "TODO\n",
        "c.py": "TODO\n",
        "d.rs": "TODO\n",
        "e.java": "TODO\n",
        "f.go": "TODO\n",
        "g.hs": "TODO\n",
        "h.lhs": "TODO\n",
        "i.txt": "TODO\n",
        "j.kt": "TODO\n",
        "k.rb": "TODO\n",
    }
    repo = make_repo(tmp_path, files)
    rules = [{"id": "todo", "kind": "exact", "pattern": "TODO",
              "languages": ["cpp", "javascript", "python", "rust", "java", "go", "haskell"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["file"], r["language"]) for r in results] == [
        ("a.cpp", "cpp"),
        ("b.js", "javascript"),
        ("c.py", "python"),
        ("d.rs", "rust"),
        ("e.java", "java"),
        ("f.go", "go"),
        ("g.hs", "haskell"),
        ("h.lhs", "haskell"),
    ]


def test_language_filter_excludes_other_new_languages(tmp_path):
    repo = make_repo(tmp_path, {
        "a.rs": "TODO\n", "b.java": "TODO\n", "c.go": "TODO\n", "d.hs": "TODO\n",
    })
    rules = [{"id": "todo", "kind": "exact", "pattern": "TODO", "languages": ["go", "haskell"]}]
    results = parse(run(repo, rules, tmp_path))
    assert [(r["file"], r["language"]) for r in results] == [("c.go", "go"), ("d.hs", "haskell")]


def test_nested_dirs_new_languages(tmp_path):
    repo = make_repo(tmp_path, {
        "src/lib.rs": "// TODO\n",
        "pkg/server/main.go": "// TODO\n",
        "app/src/main/java/App.java": "// TODO\n",
    })
    rules = [{"id": "todo", "kind": "exact", "pattern": "TODO"}]
    results = parse(run(repo, rules, tmp_path))
    assert sorted((r["file"], r["language"]) for r in results) == [
        ("app/src/main/java/App.java", "java"),
        ("pkg/server/main.go", "go"),
        ("src/lib.rs", "rust"),
    ]


@pytest.mark.parametrize("lang", ["Rust", "JAVA", "golang", "hs", "kotlin", "Haskell"])
def test_unknown_or_miscased_language_rejected(tmp_path, lang):
    repo = make_repo(tmp_path, {"a.rs": "TODO\n"})
    rules = [{"id": "t", "kind": "exact", "pattern": "TODO", "languages": [lang]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0


# ---------------------------------------------------------------------------
# Pattern rules in the new languages
# ---------------------------------------------------------------------------


def test_go_pattern_multiline_and_whitespace(tmp_path):
    src = (
        "package main\n"
        "\n"
        "func main() {\n"
        "\tx := compute(a,\n"
        "\t\tb)\n"
        "\t_ = x\n"
        "}\n"
    )
    repo = make_repo(tmp_path, {"main.go": src})
    rules = [{"id": "c", "kind": "pattern", "languages": ["go"], "pattern": "compute($A, $B)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("c", "main.go", "go", 4, 7, 5, 5, "compute(a,\n\t\tb)",
           {"$A": cap("a", rng(4, 15, 4, 16)), "$B": cap("b", rng(5, 3, 5, 4))}),
    ]


def test_go_pattern_not_matched_in_comment_or_string(tmp_path):
    src = (
        "package main\n"
        "// log.Println(x)\n"
        "var s = \"log.Println(y)\"\n"
        "var r = `log.Println(z)`\n"
        "func f() { log.Println(w) }\n"
    )
    repo = make_repo(tmp_path, {"m.go": src})
    rules = [{"id": "p", "kind": "pattern", "languages": ["go"], "pattern": "log.Println($X)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("p", "m.go", "go", 5, 12, 5, 26, "log.Println(w)",
           {"$X": cap("w", rng(5, 24, 5, 25))}),
    ]


def test_rust_pattern_repeated_metavar(tmp_path):
    src = "fn f(a: i32, b: i32) -> bool {\n    let x = a == a;\n    let y = a == b;\n    x && y\n}\n"
    repo = make_repo(tmp_path, {"lib.rs": src})
    rules = [{"id": "same", "kind": "pattern", "languages": ["rust"], "pattern": "$X == $X"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("same", "lib.rs", "rust", 2, 13, 2, 19, "a == a",
           {"$X": cap("a", rng(2, 13, 2, 14), rng(2, 18, 2, 19))}),
    ]


def test_rust_pattern_unwrap_method_call_apply(tmp_path):
    src = "fn main() {\n    let v = parse(s).unwrap();\n    let w = other.unwrap();\n}\n"
    repo = make_repo(tmp_path, {"main.rs": src})
    rules = [{"id": "unwrap", "kind": "pattern", "languages": ["rust"], "pattern": "$E.unwrap()",
              "fix": {"kind": "replace", "template": "$E?"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("unwrap", "main.rs", "rust", 2, 13, 2, 30, "parse(s).unwrap()",
           {"$E": cap("parse(s)", rng(2, 13, 2, 21))}),
        fx("unwrap", "main.rs", "rust", 2, 13, 2, 30, "parse(s)?", True),
        mt("unwrap", "main.rs", "rust", 3, 13, 3, 27, "other.unwrap()",
           {"$E": cap("other", rng(3, 13, 3, 18))}),
        fx("unwrap", "main.rs", "rust", 3, 13, 3, 27, "other?", True),
    ]
    assert read(repo / "main.rs") == "fn main() {\n    let v = parse(s)?;\n    let w = other?;\n}\n"


def test_rust_pattern_not_matched_in_comments_and_strings(tmp_path):
    src = (
        "// println!(\"a\")\n"
        "/* println!(\"b\") */\n"
        "fn main() {\n"
        "    let s = \"println!(c)\";\n"
        "    println!(\"d\");\n"
        "}\n"
    )
    repo = make_repo(tmp_path, {"main.rs": src})
    rules = [{"id": "p", "kind": "pattern", "languages": ["rust"], "pattern": "println!($M)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("p", "main.rs", "rust", 5, 5, 5, 18, 'println!("d")',
           {"$M": cap('"d"', rng(5, 14, 5, 17))}),
    ]


def test_java_pattern_with_two_metavars_and_dry_run(tmp_path):
    src = (
        "public class A {\n"
        "    boolean eq(String a, String b) {\n"
        "        return a.equals(b);\n"
        "    }\n"
        "}\n"
    )
    repo = make_repo(tmp_path, {"A.java": src})
    rules = [{"id": "eq", "kind": "pattern", "languages": ["java"], "pattern": "$L.equals($R)",
              "fix": {"kind": "replace", "template": "Objects.equals($L, $R)"}}]
    results = parse(run(repo, rules, tmp_path, "--dry-run"))
    assert results == [
        mt("eq", "A.java", "java", 3, 16, 3, 27, "a.equals(b)",
           {"$L": cap("a", rng(3, 16, 3, 17)), "$R": cap("b", rng(3, 25, 3, 26))}),
        fx("eq", "A.java", "java", 3, 16, 3, 27, "Objects.equals(a, b)", False),
    ]
    assert read(repo / "A.java") == src


def test_java_pattern_not_matched_in_comments(tmp_path):
    src = (
        "class A {\n"
        "  // System.out.println(1);\n"
        "  /* System.out.println(2); */\n"
        "  void f() { System.out.println(3); }\n"
        "}\n"
    )
    repo = make_repo(tmp_path, {"A.java": src})
    rules = [{"id": "p", "kind": "pattern", "languages": ["java"], "pattern": "System.out.println($X)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("p", "A.java", "java", 4, 14, 4, 35, "System.out.println(3)",
           {"$X": cap("3", rng(4, 33, 4, 34))}),
    ]


def test_haskell_pattern_not_matched_in_comments(tmp_path):
    src = (
        "module Main where\n"
        "-- putStrLn \"a\"\n"
        "{- putStrLn \"b\" -}\n"
        "main = putStrLn \"c\"\n"
    )
    repo = make_repo(tmp_path, {"Main.hs": src})
    rules = [{"id": "p", "kind": "pattern", "languages": ["haskell"], "pattern": "putStrLn $M"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("p", "Main.hs", "haskell", 4, 8, 4, 20, 'putStrLn "c"',
           {"$M": cap('"c"', rng(4, 17, 4, 20))}),
    ]


def test_pattern_rule_scoped_to_one_new_language_ignores_others(tmp_path):
    repo = make_repo(tmp_path, {
        "a.go": "package a\nfunc f() { foo(1) }\n",
        "b.rs": "fn f() { foo(1); }\n",
        "C.java": "class C { void f() { foo(1); } }\n",
        "d.js": "foo(1);\n",
    })
    rules = [{"id": "foo", "kind": "pattern", "languages": ["rust"], "pattern": "foo($X)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("foo", "b.rs", "rust", 1, 10, 1, 16, "foo(1)", {"$X": cap("1", rng(1, 14, 1, 15))}),
    ]


def test_pattern_default_languages_includes_new_ones(tmp_path):
    repo = make_repo(tmp_path, {
        "a.go": "package a\nfunc f() { foo(1) }\n",
        "b.rs": "fn f() { foo(1); }\n",
        "C.java": "class C { void f() { foo(1); } }\n",
    })
    rules = [{"id": "foo", "kind": "pattern", "pattern": "foo($X)"}]
    results = parse(run(repo, rules, tmp_path))
    assert sorted((r["file"], r["language"], r["match"]) for r in results) == [
        ("C.java", "java", "foo(1)"),
        ("a.go", "go", "foo(1)"),
        ("b.rs", "rust", "foo(1)"),
    ]


# ---------------------------------------------------------------------------
# Exact / regex rules with fixes in the new languages
# ---------------------------------------------------------------------------


def test_regex_fix_in_go_and_haskell_apply(tmp_path):
    repo = make_repo(tmp_path, {
        "a.go": "package a\n// FIXME: one\n",
        "b.hs": "-- FIXME: two\nmain = pure ()\n",
    })
    rules = [{"id": "fixme", "kind": "regex", "pattern": "FIXME:", "languages": ["go", "haskell"],
              "fix": {"kind": "replace", "template": "TODO:"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("fixme", "a.go", "go", 2, 4, 2, 10, "FIXME:"),
        fx("fixme", "a.go", "go", 2, 4, 2, 10, "TODO:", True),
        mt("fixme", "b.hs", "haskell", 1, 4, 1, 10, "FIXME:"),
        fx("fixme", "b.hs", "haskell", 1, 4, 1, 10, "TODO:", True),
    ]
    assert read(repo / "a.go") == "package a\n// TODO: one\n"
    assert read(repo / "b.hs") == "-- TODO: two\nmain = pure ()\n"


# ---------------------------------------------------------------------------
# Selector rules in the new languages
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,lang,src,expected", [
    ("a.go", "go", "package a\n// hello\nvar x = 1 // tail\n",
     [(2, 1, 2, 9, "// hello"), (3, 11, 3, 18, "// tail")]),
    ("a.rs", "rust", "// hello\nfn f() {} /* blk */\n",
     [(1, 1, 1, 9, "// hello"), (2, 11, 2, 20, "/* blk */")]),
    ("A.java", "java", "// hello\nclass A {} /* blk */\n",
     [(1, 1, 1, 9, "// hello"), (2, 12, 2, 21, "/* blk */")]),
    ("a.hs", "haskell", "-- hello\nmain = pure () {- blk -}\n",
     [(1, 1, 1, 9, "-- hello"), (2, 16, 2, 25, "{- blk -}")]),
])
def test_selector_comment_new_languages(tmp_path, name, lang, src, expected):
    repo = make_repo(tmp_path, {name: src})
    rules = [{"id": "c", "kind": "selector", "selector": "comment", "languages": [lang]}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [mt("c", name, lang, *e) for e in expected]


@pytest.mark.parametrize("name,lang,src,line,col,prefix", [
    ("a.go", "go", "package a\n\nfunc f() int {\n\treturn 1\n}\n", 4, 2, "return 1"),
    ("a.rs", "rust", "fn f() -> i32 {\n    return 1;\n}\n", 2, 5, "return 1"),
    ("A.java", "java", "class A {\n  int f() {\n    return 1;\n  }\n}\n", 3, 5, "return 1"),
])
def test_selector_return_statement_new_languages(tmp_path, name, lang, src, line, col, prefix):
    repo = make_repo(tmp_path, {name: src})
    rules = [{"id": "r", "kind": "selector", "selector": "return_statement", "languages": [lang]}]
    results = parse(run(repo, rules, tmp_path))
    assert len(results) == 1
    r = results[0]
    assert r["rule_id"] == "r" and r["file"] == name and r["language"] == lang
    assert r["start"] == pos(line, col)
    assert r["match"].startswith(prefix)
    assert "captures" not in r


@pytest.mark.parametrize("name,lang,src,line,col,text", [
    ("a.go", "go", 'package a\nvar s = "hi"\n', 2, 9, '"hi"'),
    ("a.rs", "rust", 'fn f() { let s = "hi"; }\n', 1, 18, '"hi"'),
    ("A.java", "java", 'class A { String s = "hi"; }\n', 1, 22, '"hi"'),
    ("a.hs", "haskell", 'main = putStrLn "hi"\n', 1, 17, '"hi"'),
])
def test_selector_string_literal_fix_new_languages(tmp_path, name, lang, src, line, col, text):
    repo = make_repo(tmp_path, {name: src})
    rules = [{"id": "s", "kind": "selector", "selector": "string_literal", "languages": [lang],
              "fix": {"kind": "replace", "template": '"bye"'}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    end = col + len(text)
    assert results == [
        mt("s", name, lang, line, col, line, end, text),
        fx("s", name, lang, line, col, line, end, '"bye"', True),
    ]
    assert read(repo / name) == src.replace('"hi"', '"bye"')


def test_selector_default_languages_includes_new(tmp_path):
    repo = make_repo(tmp_path, {
        "a.py": "# c\n",
        "b.go": "package b\n// c\n",
        "c.rs": "// c\n",
        "D.java": "// c\nclass D {}\n",
        "e.hs": "-- c\n",
    })
    rules = [{"id": "c", "kind": "selector", "selector": "comment"}]
    results = parse(run(repo, rules, tmp_path))
    assert sorted((r["file"], r["language"], r["match"]) for r in results) == [
        ("D.java", "java", "// c"),
        ("a.py", "python", "# c"),
        ("b.go", "go", "// c"),
        ("c.rs", "rust", "// c"),
        ("e.hs", "haskell", "-- c"),
    ]


def test_selector_invalid_node_type_rejected_with_new_language(tmp_path):
    repo = make_repo(tmp_path, {"a.rs": "fn f() {}\n"})
    rules = [{"id": "x", "kind": "selector", "selector": "not_a_node_type", "languages": ["rust"]}]
    proc = run(repo, rules, tmp_path)
    assert proc.returncode != 0
    assert read(repo / "a.rs") == "fn f() {}\n"


def test_output_is_deterministic_across_runs(tmp_path):
    repo = make_repo(tmp_path, SPEC_FILES)
    first = run(repo, SPEC_RULES, tmp_path, "--dry-run")
    second = run(repo, SPEC_RULES, tmp_path, "--dry-run")
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout


# ---------------------------------------------------------------------------
# Additional scenarios (implementation phase)
# ---------------------------------------------------------------------------


def test_lhs_patterns_only_match_code_lines(tmp_path):
    src = 'Prose mentions putStrLn "no" here.\n\n> main = putStrLn "yes"\n'
    repo = make_repo(tmp_path, {"A.lhs": src})
    rules = [{"id": "p", "kind": "pattern", "languages": ["haskell"], "pattern": "putStrLn $M",
              "fix": {"kind": "replace", "template": "logInfo $M"}}]
    results = parse(run(repo, rules, tmp_path, "--apply-fixes"))
    assert results == [
        mt("p", "A.lhs", "haskell", 3, 10, 3, 24, 'putStrLn "yes"',
           {"$M": cap('"yes"', rng(3, 19, 3, 24))}),
        fx("p", "A.lhs", "haskell", 3, 10, 3, 24, 'logInfo "yes"', True),
    ]
    assert read(repo / "A.lhs") == 'Prose mentions putStrLn "no" here.\n\n> main = logInfo "yes"\n'


def test_rust_macro_metavar_captures_nested_argument_list(tmp_path):
    src = 'fn f(s: &str) { println!("{}", format!("{}", s)); }\n'
    repo = make_repo(tmp_path, {"m.rs": src})
    rules = [{"id": "r", "kind": "pattern", "languages": ["rust"], "pattern": "println!($A)"}]
    results = parse(run(repo, rules, tmp_path))
    assert results == [
        mt("r", "m.rs", "rust", 1, 17, 1, 49, 'println!("{}", format!("{}", s))',
           {"$A": cap('"{}", format!("{}", s)', rng(1, 26, 1, 48))}),
    ]
