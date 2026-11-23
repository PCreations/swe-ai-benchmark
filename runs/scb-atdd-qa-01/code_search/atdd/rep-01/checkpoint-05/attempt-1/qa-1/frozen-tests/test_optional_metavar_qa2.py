"""QA round 2: optional metavariable (`$X?`) scenarios still failing.

When an optional metavariable is absent, the pattern must still match the
code without that element (including its attached syntax such as `= value`),
and every match must be a well-formed code element (a metavariable in an
identifier position must not swallow several statements).
"""

from test_pattern_rules import cap, pm, rng, search


def test_optional_initializer_js_let(tmp_path):
    src = "let x;\nlet y = 2;\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "decl", "kind": "pattern", "pattern": "let $X = $Y?;", "languages": ["javascript"]}],
    )
    assert results == [
        pm("decl", "a.js", "javascript", 1, 1, 1, 7, "let x;", {"$X": cap("x", rng(1, 5, 1, 6))}),
        pm("decl", "a.js", "javascript", 2, 1, 2, 11, "let y = 2;", {
            "$X": cap("y", rng(2, 5, 2, 6)),
            "$Y": cap("2", rng(2, 9, 2, 10)),
        }),
    ]


def test_optional_initializer_cpp_declaration(tmp_path):
    src = "int x;\nint y = 3;\n"
    results = search(
        tmp_path, {"a.cpp": src},
        [{"id": "decl", "kind": "pattern", "pattern": "int $X = $Y?;", "languages": ["cpp"]}],
    )
    assert results == [
        pm("decl", "a.cpp", "cpp", 1, 1, 1, 7, "int x;", {"$X": cap("x", rng(1, 5, 1, 6))}),
        pm("decl", "a.cpp", "cpp", 2, 1, 2, 11, "int y = 3;", {
            "$X": cap("y", rng(2, 5, 2, 6)),
            "$Y": cap("3", rng(2, 9, 2, 10)),
        }),
    ]


def test_optional_parameter_consecutive_js_functions(tmp_path):
    src = "function f() {}\nfunction g(a) {}\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "fn", "kind": "pattern", "pattern": "function $F($P?) {}", "languages": ["javascript"]}],
    )
    assert results == [
        pm("fn", "a.js", "javascript", 1, 1, 1, 16, "function f() {}", {"$F": cap("f", rng(1, 10, 1, 11))}),
        pm("fn", "a.js", "javascript", 2, 1, 2, 17, "function g(a) {}", {
            "$F": cap("g", rng(2, 10, 2, 11)),
            "$P": cap("a", rng(2, 12, 2, 13)),
        }),
    ]
