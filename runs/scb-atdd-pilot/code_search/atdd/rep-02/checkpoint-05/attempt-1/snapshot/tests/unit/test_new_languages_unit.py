import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import code_search  # noqa: E402
import selectors_map  # noqa: E402
import structural  # noqa: E402

NEW_LANGUAGES = ("rust", "java", "go", "haskell")


def _search(kind, language, text, **kw):
    rule = code_search._parse_rule({"id": "r", "kind": kind, "languages": [language], **kw}, 0)
    return [m.data for m in code_search.search_file("f", text, language, [rule])]


@pytest.mark.parametrize("language", NEW_LANGUAGES)
def test_selector_tables_only_reference_existing_node_types(language):
    lang = structural._LANGUAGES[language]
    for selector, (types, _) in selectors_map.TABLES[language].items():
        for t in types:
            assert lang.id_for_node_kind(t, True) is not None, (selector, t)


@pytest.mark.parametrize("selector,language,text,expected", [
    ("method_declaration", "rust", "impl S { fn m(&self) {} }\nfn f() {}\n", ["fn m(&self) {}"]),
    ("struct_declaration", "go", "package p\ntype P struct { X int }\n", ["P struct { X int }"]),
    ("else_clause", "java", "class A { void m() { if (x) { } else { y(); } } }\n",
     ["{ y(); }"]),
    ("import", "haskell", "module M where\nimport Data.List\n", ["import Data.List"]),
    ("constant_declaration", "java", "class A { static final int K = 1; int j = 2; }\n",
     ["static final int K = 1;"]),
])
def test_new_language_selectors(selector, language, text, expected):
    assert [d["match"] for d in _search("selector", language, text, selector=selector)] == expected


def test_go_statement_sequence_pattern():
    got = _search("pattern", "go", "package p\nfunc f() { x := g(1); y := g(2) }\n",
                  pattern="$A := g($B)\n$C := g($D)")
    assert [d["match"] for d in got] == ["x := g(1); y := g(2)"]


def test_sole_metavariable_captures_all_arguments_in_new_languages():
    got = _search("pattern", "java", "class A { void m() { f(1, 2); f(); } }\n", pattern="f($X)")
    assert [(d["match"], d["captures"]["$X"]["text"]) for d in got] == [("f(1, 2)", "1, 2")]


def test_two_metavariables_still_require_exact_argument_count():
    got = _search("pattern", "rust", "fn m() { f(1, 2, 3); f(1, 2); }\n", pattern="f($A, $B)")
    assert [d["match"] for d in got] == ["f(1, 2)"]


@pytest.mark.parametrize("language,pattern", [
    ("go", "func $F() {}"), ("java", "void $M() {}"), ("rust", "fn $F() {}"),
    ("haskell", "$F x = x"),
])
def test_declaration_patterns_compile(language, pattern):
    assert structural.compile_pattern(pattern, language) is not None
