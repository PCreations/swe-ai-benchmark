"""QA round 1 for checkpoint 5 (Rust, Java, Go, Haskell).

Reproduced problems:
* Haskell: a `$`-led match (Template Haskell splice `$(bar)`, matched by the
  literal-dollar pattern `$$($S)`) is reported with the preceding whitespace
  included (`" $(bar)"`, start column one too early). Rules without
  `languages` default to all languages, so this also breaks the earlier
  checkpoints' literal-dollar / optional-metavar / language-filtering
  scenarios as soon as the scanned tree contains a `.hs` file, and fixes then
  overwrite the space before the match.
* Go: `struct_declaration` / `interface_declaration` selectors report only the
  inner `struct {...}` / `interface {...}` type literal instead of the
  `type Name struct {...}` declaration (as Rust `struct Name {...}` and C++
  `struct Name {...}` do), and `type_declaration` reports the same declaration
  twice (outer declaration plus inner type literal).
"""
from pathlib import Path

from test_more_langs import fx, m, parse, run, write

HS_SRC = "module Main where\nx = f $(bar)\n"


# ---------------------------------------------------------------- literal dollar escape new langs

def test_literal_dollar_haskell_splice_match_excludes_leading_space(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    rules = [{"id": "jq", "kind": "pattern", "languages": ["haskell"], "pattern": "$$($S)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("jq", "Main.hs", "haskell", 2, 7, 2, 13, "$(bar)",
          {"$S": {"text": "bar", "ranges": [{"start": {"line": 2, "col": 9}, "end": {"line": 2, "col": 12}}]}}),
    ]


# ---------------------------------------------------------------- checkpoint 3 regressions (default languages)

def test_cp3_literal_dollar_default_languages_mixed_tree(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", '$("#a").hide();\n')
    write(repo / "Main.hs", HS_SRC)
    rules = [{"id": "jq", "kind": "pattern", "pattern": "$$($S)"}]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("jq", "Main.hs", "haskell", 2, 7, 2, 13, "$(bar)",
          {"$S": {"text": "bar", "ranges": [{"start": {"line": 2, "col": 9}, "end": {"line": 2, "col": 12}}]}}),
        m("jq", "a.js", "javascript", 1, 1, 1, 8, '$("#a")',
          {"$S": {"text": '"#a"', "ranges": [{"start": {"line": 1, "col": 3}, "end": {"line": 1, "col": 7}}]}}),
    ]


def test_cp3_language_filtering_and_optional_metavar_default_languages(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "a.js", "function f() { return; }\n")
    write(repo / "Main.hs", HS_SRC)
    rules = [
        {"id": "jq", "kind": "pattern", "pattern": "$$($S)"},
        {"id": "ret", "kind": "pattern", "languages": ["javascript"], "pattern": "return $X?"},
    ]
    out = parse(run(repo, rules, tmp_path))
    assert out == [
        m("jq", "Main.hs", "haskell", 2, 7, 2, 13, "$(bar)",
          {"$S": {"text": "bar", "ranges": [{"start": {"line": 2, "col": 9}, "end": {"line": 2, "col": 12}}]}}),
        m("ret", "a.js", "javascript", 1, 16, 1, 23, "return;", {}),
    ]


# ---------------------------------------------------------------- fixes (cp4 literal dollar / cp5 fix dry-run & apply)

FIX_RULE = {"id": "jq", "kind": "pattern", "pattern": "$$($S)",
            "fix": {"kind": "replace", "template": "$$(wrap $S)"}}


def test_fix_dry_run_haskell_literal_dollar(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    out = parse(run(repo, [FIX_RULE], tmp_path, ["--dry-run"]))
    assert out == [
        m("jq", "Main.hs", "haskell", 2, 7, 2, 13, "$(bar)",
          {"$S": {"text": "bar", "ranges": [{"start": {"line": 2, "col": 9}, "end": {"line": 2, "col": 12}}]}}),
        fx("jq", "Main.hs", "haskell", 2, 7, 2, 13, "$(wrap bar)", False),
    ]
    assert (repo / "Main.hs").read_text(encoding="utf-8") == HS_SRC


def test_fix_apply_haskell_literal_dollar_keeps_preceding_space(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "Main.hs", HS_SRC)
    out = parse(run(repo, [FIX_RULE], tmp_path, ["--apply-fixes"]))
    assert [o for o in out if "event" in o] == [
        fx("jq", "Main.hs", "haskell", 2, 7, 2, 13, "$(wrap bar)", True),
    ]
    assert (repo / "Main.hs").read_text(encoding="utf-8") == "module Main where\nx = f $(wrap bar)\n"


# ---------------------------------------------------------------- go struct and interface

GO_SRC = (
    "package main\n"
    "\n"
    "type Point struct {\n"
    "\tX int\n"
    "}\n"
    "\n"
    "type Shape interface {\n"
    "\tArea() float64\n"
    "}\n"
)
POINT = "type Point struct {\n\tX int\n}"
SHAPE = "type Shape interface {\n\tArea() float64\n}"


def test_go_struct_declaration_selector_reports_type_declaration(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "m.go", GO_SRC)
    rules = [{"id": "s", "kind": "selector", "languages": ["go"], "selector": "struct_declaration"}]
    assert parse(run(repo, rules, tmp_path)) == [m("s", "m.go", "go", 3, 1, 5, 2, POINT)]


def test_go_interface_declaration_selector_reports_type_declaration(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "m.go", GO_SRC)
    rules = [{"id": "i", "kind": "selector", "languages": ["go"], "selector": "interface_declaration"}]
    assert parse(run(repo, rules, tmp_path)) == [m("i", "m.go", "go", 7, 1, 9, 2, SHAPE)]


def test_go_type_declaration_selector_reports_each_declaration_once(tmp_path):
    repo = tmp_path / "repo"
    write(repo / "m.go", GO_SRC)
    rules = [{"id": "t", "kind": "selector", "languages": ["go"], "selector": "type_declaration"}]
    assert parse(run(repo, rules, tmp_path)) == [
        m("t", "m.go", "go", 3, 1, 5, 2, POINT),
        m("t", "m.go", "go", 7, 1, 9, 2, SHAPE),
    ]
