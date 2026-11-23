"""QA round 2 for checkpoint 4.

1. Ordering "match before fix": superseded in QA round 3 (see
   test_qa4_round3.py); the outer-first expectation was dropped.
2. Optional metavariable (checkpoint 3 regression): when the optional element
   is present it must be captured (not swallowed by a neighbouring
   metavariable), and when it is absent the syntax attached to it (`=`, `as`,
   `extends`) is absent too.
"""

from test_fixes import make_repo, read, run, parse, mt, fx
from test_pattern_rules import cap, pm, rng, search


# ---------------------------------------------------------------------------
# Ordering: nested same-rule matches at the same start position
# ---------------------------------------------------------------------------

CALL_RULES = [
    {
        "id": "calls",
        "kind": "selector",
        "selector": "call_expression",
        "languages": ["python"],
        "fix": {"kind": "replace", "template": "X"},
    }
]


# NOTE (QA round 3): these two tests originally required the *enclosing* match
# first (pre-order).  QA still rejected "ordering match before fix" with that
# behaviour, and earlier checkpoints break position ties by end position
# ascending (see test_pattern_rules.py), so a stable sort on the spec keys
# (file, start.line, start.col, rule_id) keeps the shorter, inner match first.
# They now expect inner-first and are covered in test_qa4_round3.py.


# ---------------------------------------------------------------------------
# Optional metavariables (checkpoint 3 regression)
# ---------------------------------------------------------------------------


def test_optional_default_value_captured_when_present_python(tmp_path):
    src = "def f(a):\n    pass\ndef g(a=1):\n    pass\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "fn", "kind": "pattern", "pattern": "def $F($A=$D?):", "languages": ["python"]}],
    )
    assert results == [
        pm("fn", "a.py", "python", 1, 1, 1, 10, "def f(a):", {
            "$A": cap("a", rng(1, 7, 1, 8)),
            "$F": cap("f", rng(1, 5, 1, 6)),
        }),
        pm("fn", "a.py", "python", 3, 1, 3, 12, "def g(a=1):", {
            "$A": cap("a", rng(3, 7, 3, 8)),
            "$D": cap("1", rng(3, 9, 3, 10)),
            "$F": cap("g", rng(3, 5, 3, 6)),
        }),
    ]


def test_optional_keyword_value_with_metavar_name_python(tmp_path):
    src = "foo(x)\nfoo(x=1)\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "kw", "kind": "pattern", "pattern": "foo($K=$V?)", "languages": ["python"]}],
    )
    assert results == [
        pm("kw", "a.py", "python", 1, 1, 1, 7, "foo(x)", {"$K": cap("x", rng(1, 5, 1, 6))}),
        pm("kw", "a.py", "python", 2, 1, 2, 9, "foo(x=1)", {
            "$K": cap("x", rng(2, 5, 2, 6)),
            "$V": cap("1", rng(2, 7, 2, 8)),
        }),
    ]


def test_optional_extends_clause_js(tmp_path):
    src = "class A {}\nclass B extends C {}\n"
    results = search(
        tmp_path, {"a.js": src},
        [{"id": "cls", "kind": "pattern", "pattern": "class $A extends $B? {}", "languages": ["javascript"]}],
    )
    assert results == [
        pm("cls", "a.js", "javascript", 1, 1, 1, 11, "class A {}", {"$A": cap("A", rng(1, 7, 1, 8))}),
        pm("cls", "a.js", "javascript", 2, 1, 2, 21, "class B extends C {}", {
            "$A": cap("B", rng(2, 7, 2, 8)),
            "$B": cap("C", rng(2, 17, 2, 18)),
        }),
    ]


def test_optional_except_alias_python(tmp_path):
    src = "try:\n    pass\nexcept E:\n    pass\ntry:\n    pass\nexcept E as e:\n    pass\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "ex", "kind": "pattern", "pattern": "except $E as $N?:", "languages": ["python"]}],
    )
    assert results == [
        pm("ex", "a.py", "python", 3, 1, 3, 10, "except E:", {"$E": cap("E", rng(3, 8, 3, 9))}),
        pm("ex", "a.py", "python", 7, 1, 7, 15, "except E as e:", {
            "$E": cap("E", rng(7, 8, 7, 9)),
            "$N": cap("e", rng(7, 13, 7, 14)),
        }),
    ]


def test_optional_import_alias_python(tmp_path):
    src = "import os\nimport os as o\n"
    results = search(
        tmp_path, {"a.py": src},
        [{"id": "imp", "kind": "pattern", "pattern": "import os as $A?", "languages": ["python"]}],
    )
    assert results == [
        pm("imp", "a.py", "python", 1, 1, 1, 10, "import os", {}),
        pm("imp", "a.py", "python", 2, 1, 2, 15, "import os as o", {"$A": cap("o", rng(2, 14, 2, 15))}),
    ]
