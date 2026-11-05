"""Acceptance tests for Rust, Java, Go and Haskell support."""
import json
import shutil
import subprocess
import sys

import pytest

from conftest import DATA_DIR, PROGRAM, PROJECT_ROOT

EX = DATA_DIR / "example_newlangs"

EX_SOURCES = {
    "main.go": 'package main\nimport "log"\nfunc main() { log.Println("hi", 42) }\n',
    "main.rs": 'fn main() { println!("hi {}", 42); }\n',
    "Main.java": 'class Main { static void main(String[] a){ System.out.println("hi"); } }\n',
    "Main.hs": 'module Main where\nmain = putStrLn "hi"\n',
}


# ---------------------------------------------------------------- helpers

class Run:
    def __init__(self, proc, root):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.root = root

    @property
    def lines(self):
        return [json.loads(l) for l in self.stdout.decode("utf-8").splitlines()]

    @property
    def fixes(self):
        return [o for o in self.lines if o.get("event") == "fix"]

    def read(self, rel):
        return (self.root / rel).read_bytes().decode("utf-8")


def run_cli(root, rules_path, *flags):
    cmd = [sys.executable, str(PROGRAM), str(root), "--rules", str(rules_path), *flags]
    proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True, timeout=120)
    return Run(proc, root)


@pytest.fixture
def run(tmp_path):
    def _run(files, rules, *flags):
        root = tmp_path / "repo"
        root.mkdir(exist_ok=True)
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        return run_cli(root, rules_path, *flags)

    return _run


def pos(line, col):
    return {"line": line, "col": col}


def loc(src, needle, occurrence=0):
    """(start, end) positions of the n-th occurrence of needle in src (1-based)."""
    idx = -1
    for _ in range(occurrence + 1):
        idx = src.index(needle, idx + 1)

    def at(off):
        before = src[:off]
        return pos(before.count("\n") + 1, off - (before.rfind("\n") + 1) + 1)

    return at(idx), at(idx + len(needle))


def rng(src, needle, occurrence=0):
    s, e = loc(src, needle, occurrence)
    return {"start": s, "end": e}


def match(rule_id, file, language, src, text, occurrence=0, captures=None):
    s, e = loc(src, text, occurrence)
    o = {"rule_id": rule_id, "file": file, "language": language,
         "start": s, "end": e, "match": text}
    if captures is not None:
        o["captures"] = captures
    return o


def cap(src, text, *occurrences):
    occurrences = occurrences or (0,)
    return {"text": text, "ranges": [rng(src, text, i) for i in occurrences]}


def _rule(rid, kind, key, value, languages, template):
    r = {"id": rid, "kind": kind, key: value}
    if languages is not None:
        r["languages"] = languages
    if template is not None:
        r["fix"] = {"kind": "replace", "template": template}
    return r


def exact(rid, pat, languages=None, template=None):
    return _rule(rid, "exact", "pattern", pat, languages, template)


def prule(rid, pat, languages=None, template=None):
    return _rule(rid, "pattern", "pattern", pat, languages, template)


def selector(rid, sel, languages=None, template=None):
    return _rule(rid, "selector", "selector", sel, languages, template)


def load_jsonl(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------- spec example
# Note: the positions printed in the spec's example are internally inconsistent
# (e.g. a capture range wider than its text); the expected files use positions
# computed from the actual example sources.

def _spec_copy(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(EX / "repo", root)
    return root


def test_spec_example_repo_sources_are_as_specified():
    for name, src in EX_SOURCES.items():
        assert (EX / "repo" / name).read_text(encoding="utf-8") == src


def test_spec_example_dry_run(tmp_path):
    root = _spec_copy(tmp_path)
    res = run_cli(root, EX / "rules.json", "--dry-run")
    assert res.returncode == 0, res.stderr
    assert res.lines == load_jsonl(EX / "expected_dry_run.jsonl")
    for name, src in EX_SOURCES.items():
        assert res.read(name) == src


def test_spec_example_no_flags_prints_only_matches(tmp_path):
    root = _spec_copy(tmp_path)
    res = run_cli(root, EX / "rules.json")
    assert res.returncode == 0, res.stderr
    expected = [o for o in load_jsonl(EX / "expected_dry_run.jsonl") if "event" not in o]
    assert res.lines == expected
    for name, src in EX_SOURCES.items():
        assert res.read(name) == src


def test_spec_example_apply_fixes(tmp_path):
    root = _spec_copy(tmp_path)
    res = run_cli(root, EX / "rules.json", "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert res.lines == load_jsonl(EX / "expected_apply.jsonl")
    assert res.read("main.go") == (
        'package main\nimport "log"\nfunc main() { logger.Println("hi", 42) }\n'
    )
    assert res.read("main.rs") == 'fn main() { log::info!("hi {}", 42); }\n'
    assert res.read("Main.java") == (
        'class Main { static void main(String[] a){ logger.info("hi"); } }\n'
    )
    assert res.read("Main.hs") == 'module Main where\nmain = logInfo "hi"\n'


# ---------------------------------------------------------------- file discovery

@pytest.mark.parametrize("ext,lang", [
    (".rs", "rust"),
    (".java", "java"),
    (".go", "go"),
    (".hs", "haskell"),
    (".lhs", "haskell"),
])
def test_new_extensions_are_scanned(run, ext, lang):
    src = "x needle here\n"
    res = run({"f" + ext: src}, [exact("n", "needle")])
    assert res.returncode == 0, res.stderr
    assert res.lines == [match("n", "f" + ext, lang, src, "needle")]


def test_similar_but_unsupported_extensions_ignored(run):
    files = {
        "a.go": "needle\n",
        "b.rlib": "needle\n",
        "c.class": "needle\n",
        "d.jar": "needle\n",
        "e.hsc": "needle\n",
        "f.rs.bak": "needle\n",
        "g.kt": "needle\n",
        "h.scala": "needle\n",
        "go": "needle\n",
        "j.toml": "needle\n",
        "k.mod": "needle\n",
    }
    res = run(files, [exact("n", "needle")])
    assert res.returncode == 0, res.stderr
    assert res.lines == [match("n", "a.go", "go", "needle\n", "needle")]


ALL7 = {
    "a.py": "needle\n",
    "b.js": "needle\n",
    "c.cpp": "needle\n",
    "d.rs": "needle\n",
    "e.java": "needle\n",
    "f.go": "needle\n",
    "g.hs": "needle\n",
}
LANG_OF = {
    "a.py": "python", "b.js": "javascript", "c.cpp": "cpp", "d.rs": "rust",
    "e.java": "java", "f.go": "go", "g.hs": "haskell",
}


def test_default_languages_cover_all_seven(run):
    res = run(ALL7, [exact("n", "needle")])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("n", f, LANG_OF[f], "needle\n", "needle") for f in sorted(ALL7)
    ]


@pytest.mark.parametrize("lang,file", [
    ("rust", "d.rs"), ("java", "e.java"), ("go", "f.go"), ("haskell", "g.hs"),
])
def test_single_new_language_filter(run, lang, file):
    res = run(ALL7, [exact("n", "needle", languages=[lang])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [match("n", file, lang, "needle\n", "needle")]


def test_mixed_old_and_new_language_filter(run):
    res = run(ALL7, [{"id": "n", "kind": "regex", "pattern": "ne+d",
                      "languages": ["haskell", "python", "go"]}])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"], o["match"]) for o in res.lines] == [
        ("a.py", "python", "need"),
        ("f.go", "go", "need"),
        ("g.hs", "haskell", "need"),
    ]


@pytest.mark.parametrize("bad", [
    "Rust", "rs", "JAVA", "Java", "golang", "Go", "hs", "Haskell", "kotlin",
])
def test_new_language_names_must_be_exact(run, bad):
    res = run(ALL7, [exact("n", "needle", languages=[bad])])
    assert res.returncode != 0
    assert res.stdout == b""


def test_ordering_across_new_languages(run):
    files = {
        "src/Z.java": "needle\n",
        "src/a.rs": "x needle needle\n",
        "lib/b.go": "\nneedle\n",
        "Main.hs": "needle\n",
        "m.py": "needle\n",
    }
    res = run(files, [exact("n", "needle")])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"], o["start"]) for o in res.lines] == [
        ("Main.hs", "haskell", pos(1, 1)),
        ("lib/b.go", "go", pos(2, 1)),
        ("m.py", "python", pos(1, 1)),
        ("src/Z.java", "java", pos(1, 1)),
        ("src/a.rs", "rust", pos(1, 3)),
        ("src/a.rs", "rust", pos(1, 10)),
    ]


def test_undecodable_new_language_file_skipped(run):
    files = {"bad.rs": b"needle \xff\xfe\n", "good.go": "needle\n"}
    res = run(files, [exact("n", "needle")])
    assert res.returncode == 0, res.stderr
    assert [o["file"] for o in res.lines] == ["good.go"]


# ---------------------------------------------------------------- pattern rules

def test_go_pattern_single_argument_and_comments_strings_ignored(run):
    src = (
        "package main\n"
        "// fmt.Println(a)\n"
        "/* fmt.Println(b) */\n"
        "var s = \"fmt.Println(c)\"\n"
        "func main() {\n"
        "\tfmt.Println(x + 1)\n"
        "}\n"
    )
    res = run({"m.go": src}, [prule("p", "fmt.Println($A)", ["go"])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("p", "m.go", "go", src, "fmt.Println(x + 1)",
              captures={"$A": cap(src, "x + 1")}),
    ]


def test_java_pattern_two_metavariables(run):
    src = (
        "class A {\n"
        "  void f() {\n"
        "    // list.add(a, b);\n"
        "    String s = \"list.add(c, d)\";\n"
        "    list.add(0, item);\n"
        "  }\n"
        "}\n"
    )
    res = run({"A.java": src}, [prule("p", "$R.add($I, $V)", ["java"])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("p", "A.java", "java", src, "list.add(0, item)",
              captures={"$I": cap(src, "0"), "$R": cap(src, "list", 2),
                        "$V": cap(src, "item")}),
    ]


def test_rust_pattern_function_call(run):
    src = (
        "fn main() {\n"
        "    // drop(a);\n"
        "    let s = \"drop(b)\";\n"
        "    drop(value);\n"
        "}\n"
    )
    res = run({"m.rs": src}, [prule("p", "drop($X)", ["rust"])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("p", "m.rs", "rust", src, "drop(value)",
              captures={"$X": cap(src, "value")}),
    ]


def test_rust_pattern_unwrap_method_call(run):
    src = "fn f() {\n    let a = foo().unwrap();\n    let b = bar.unwrap();\n}\n"
    res = run({"m.rs": src}, [prule("uw", "$E.unwrap()", ["rust"])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("uw", "m.rs", "rust", src, "foo().unwrap()",
              captures={"$E": cap(src, "foo()")}),
        match("uw", "m.rs", "rust", src, "bar.unwrap()",
              captures={"$E": cap(src, "bar")}),
    ]


def test_haskell_pattern_application(run):
    src = (
        "module Main where\n"
        "-- putStrLn \"a\"\n"
        "main :: IO ()\n"
        "main = do\n"
        "  putStrLn greeting\n"
        "  print 1\n"
    )
    res = run({"Main.hs": src}, [prule("p", "putStrLn $MSG", ["haskell"])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("p", "Main.hs", "haskell", src, "putStrLn greeting",
              captures={"$MSG": cap(src, "greeting")}),
    ]


def test_go_repeated_metavariable(run):
    src = "package main\nfunc f() {\n\tx = x + 1\n\ty = z + 1\n}\n"
    res = run({"m.go": src}, [prule("inc", "$V = $V + 1", ["go"])])
    assert res.returncode == 0, res.stderr
    assert res.lines == [
        match("inc", "m.go", "go", src, "x = x + 1",
              captures={"$V": cap(src, "x", 0, 1)}),
    ]


FOO_FILES = {
    "a.py": "foo(1)\n",
    "b.go": "package main\nfunc f() { foo(1) }\n",
    "c.rs": "fn f() { foo(1); }\n",
    "D.java": "class D { void f() { foo(1); } }\n",
}


def test_pattern_language_filter_with_new_languages(run):
    res = run(FOO_FILES, [prule("p", "foo($A)", ["go", "java"])])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"], o["match"]) for o in res.lines] == [
        ("D.java", "java", "foo(1)"),
        ("b.go", "go", "foo(1)"),
    ]


def test_pattern_default_languages_include_new_ones(run):
    res = run(FOO_FILES, [prule("p", "foo($A)")])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"], o["match"]) for o in res.lines] == [
        ("D.java", "java", "foo(1)"),
        ("a.py", "python", "foo(1)"),
        ("b.go", "go", "foo(1)"),
        ("c.rs", "rust", "foo(1)"),
    ]


# ---------------------------------------------------------------- selector rules

def test_selector_comment_in_new_languages(run):
    files = {
        "a.rs": "fn f() {} /* rs note */\n",
        "B.java": "class B {} /* java note */\n",
        "c.go": "package c /* go note */\n",
        "d.hs": "x = 1 {- hs note -}\n",
    }
    res = run(files, [selector("cmt", "comment")])
    assert res.returncode == 0, res.stderr
    got = [(o["file"], o["language"], o["match"], o["start"], o["end"]) for o in res.lines]
    exp = []
    for f, lang, text in [
        ("B.java", "java", "/* java note */"),
        ("a.rs", "rust", "/* rs note */"),
        ("c.go", "go", "/* go note */"),
        ("d.hs", "haskell", "{- hs note -}"),
    ]:
        s, e = loc(files[f], text)
        exp.append((f, lang, text, s, e))
    assert got == exp
    for o in res.lines:
        assert "captures" not in o


def test_selector_language_filter_new_language(run):
    files = {"a.rs": "/* r */\n", "b.go": "/* g */\npackage b\n", "c.py": "# p\n"}
    res = run(files, [selector("cmt", "comment", languages=["go"])])
    assert res.returncode == 0, res.stderr
    assert [o["file"] for o in res.lines] == ["b.go"]


def test_selector_return_statement_java_and_go(run):
    files = {
        "A.java": "class A {\n  int f() {\n    return 1;\n  }\n}\n",
        "b.go": "package b\nfunc f() int {\n\treturn 2\n}\n",
    }
    res = run(files, [selector("ret", "return_statement")])
    assert res.returncode == 0, res.stderr
    assert [(o["file"], o["language"], o["match"], o["start"], o["end"]) for o in res.lines] == [
        ("A.java", "java", "return 1;", pos(3, 5), pos(3, 14)),
        ("b.go", "go", "return 2", pos(3, 2), pos(3, 10)),
    ]


def test_selector_call_expression_go_nested(run):
    src = "package m\nfunc f() { a(b(c)) }\n"
    res = run({"m.go": src}, [selector("call", "call_expression")])
    assert res.returncode == 0, res.stderr
    assert [(o["match"], o["start"], o["end"]) for o in res.lines] == [
        ("a(b(c))",) + loc(src, "a(b(c))"),
        ("b(c)",) + loc(src, "b(c)"),
    ]


def test_selector_ignores_comments_and_strings_java(run):
    src = 'class A {\n  // return 1;\n  String s = "return 2;";\n}\n'
    res = run({"A.java": src}, [selector("ret", "return_statement")])
    assert res.returncode == 0, res.stderr
    assert res.lines == []


# ---------------------------------------------------------------- fixes

def test_apply_fixes_across_new_languages(run):
    files = dict(FOO_FILES)
    res = run(files, [prule("r", "foo($A)", template="bar($A, $A)")], "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(f["file"], f["language"], f["replacement"], f["applied"], f["skipped_reason"])
            for f in res.fixes] == [
        ("D.java", "java", "bar(1, 1)", True, None),
        ("a.py", "python", "bar(1, 1)", True, None),
        ("b.go", "go", "bar(1, 1)", True, None),
        ("c.rs", "rust", "bar(1, 1)", True, None),
    ]
    assert res.read("D.java") == "class D { void f() { bar(1, 1); } }\n"
    assert res.read("a.py") == "bar(1, 1)\n"
    assert res.read("b.go") == "package main\nfunc f() { bar(1, 1) }\n"
    assert res.read("c.rs") == "fn f() { bar(1, 1); }\n"


def test_dry_run_on_new_language_does_not_write(run):
    src = "fn main() {\n    let v = x.unwrap();\n}\n"
    res = run({"m.rs": src}, [prule("uw", "$E.unwrap()", ["rust"], "$E.expect(\"x\")")],
              "--dry-run")
    assert res.returncode == 0, res.stderr
    s, e = loc(src, "x.unwrap()")
    assert res.fixes == [{
        "event": "fix", "rule_id": "uw", "file": "m.rs", "language": "rust",
        "start": s, "end": e, "replacement": 'x.expect("x")',
        "applied": False, "skipped_reason": None,
    }]
    assert res.read("m.rs") == src


def test_exact_fix_on_haskell_and_lhs(run):
    files = {"A.hs": "main = undefined\n", "B.lhs": "> main = undefined\n"}
    res = run(files, [exact("u", "undefined", ["haskell"], "error \"todo\"")], "--apply-fixes")
    assert res.returncode == 0, res.stderr
    assert [(f["file"], f["language"], f["applied"]) for f in res.fixes] == [
        ("A.hs", "haskell", True),
        ("B.lhs", "haskell", True),
    ]
    assert res.read("A.hs") == 'main = error "todo"\n'
    assert res.read("B.lhs") == '> main = error "todo"\n'
