"""QA round 3: optional metavariable (`$X?`) scenarios still failing.

When an optional metavariable is absent, the whole syntactic element it belongs
to must be treated as absent, including attached syntax such as a keyword
argument name (`end=`), a return-type arrow (`->`) or an annotation colon.
"""

from test_pattern_rules import cap, pm, rng, search


def test_optional_keyword_argument_value_python(tmp_path):
    src = 'print(a)\nprint(a, end="")\n'
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "kw", "kind": "pattern", "pattern": "print($A, end=$E?)", "languages": ["python"]}],
    )
    assert results == [
        pm("kw", "a.py", "python", 1, 1, 1, 9, "print(a)", {"$A": cap("a", rng(1, 7, 1, 8))}),
        pm("kw", "a.py", "python", 2, 1, 2, 17, 'print(a, end="")', {
            "$A": cap("a", rng(2, 7, 2, 8)),
            "$E": cap('""', rng(2, 14, 2, 16)),
        }),
    ]


def test_optional_keyword_argument_mode_python(tmp_path):
    src = "open(p, mode=m)\nopen(p)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "op", "kind": "pattern", "pattern": "open($P, mode=$M?)", "languages": ["python"]}],
    )
    assert results == [
        pm("op", "a.py", "python", 1, 1, 1, 16, "open(p, mode=m)", {
            "$M": cap("m", rng(1, 14, 1, 15)),
            "$P": cap("p", rng(1, 6, 1, 7)),
        }),
        pm("op", "a.py", "python", 2, 1, 2, 8, "open(p)", {"$P": cap("p", rng(2, 6, 2, 7))}),
    ]


def test_optional_return_annotation_python(tmp_path):
    src = "def f(a) -> int:\n    pass\ndef g(a):\n    pass\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "fn", "kind": "pattern", "pattern": "def $F($P) -> $R?:", "languages": ["python"]}],
    )
    assert results == [
        pm("fn", "a.py", "python", 1, 1, 1, 17, "def f(a) -> int:", {
            "$F": cap("f", rng(1, 5, 1, 6)),
            "$P": cap("a", rng(1, 7, 1, 8)),
            "$R": cap("int", rng(1, 13, 1, 16)),
        }),
        pm("fn", "a.py", "python", 3, 1, 3, 10, "def g(a):", {
            "$F": cap("g", rng(3, 5, 3, 6)),
            "$P": cap("a", rng(3, 7, 3, 8)),
        }),
    ]


def test_optional_variable_annotation_python(tmp_path):
    src = "x: int = 1\ny = 1\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "an", "kind": "pattern", "pattern": "$X: $T? = 1", "languages": ["python"]}],
    )
    assert results == [
        pm("an", "a.py", "python", 1, 1, 1, 11, "x: int = 1", {
            "$T": cap("int", rng(1, 4, 1, 7)),
            "$X": cap("x", rng(1, 1, 1, 2)),
        }),
        pm("an", "a.py", "python", 2, 1, 2, 6, "y = 1", {"$X": cap("y", rng(2, 1, 2, 2))}),
    ]
