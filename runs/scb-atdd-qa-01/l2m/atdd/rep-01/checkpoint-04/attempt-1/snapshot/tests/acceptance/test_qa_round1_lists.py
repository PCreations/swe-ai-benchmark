"""QA round 1 (list checkpoint) regressions: nested enumerate layout.

The spec says consecutive rendered enumerate items (top-level and nested
child items alike) are separated by exactly one blank line.  The only
exception is the last bullet of an itemize nested inside an enumerate.
So a parent item and its first nested child, and a last nested child and
the next parent item, are also separated by exactly one blank line.
Earlier tests only compared non-blank lines and missed this.
"""

from test_lists import item_region


def test_nested_enum_exact_layout(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item Parent one\n"
        "\\begin{enumerate}\n"
        "\\item Child a\n"
        "\\item Child b\n"
        "\\end{enumerate}\n"
        "\\item Parent two\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "**1.** Parent one", "**2.** Parent two") == [
        "**1.** Parent one", "",
        "**1.a)** Child a", "",
        "**1.b)** Child b", "",
        "**2.** Parent two",
    ]


def test_asymmetric_nesting_plain_then_nested_parent(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item Plain\n"
        "\\item Nested parent\n"
        "\\begin{enumerate}\n"
        "\\item Kid one\n"
        "\\item Kid two\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "**1.** Plain", "**2.b)** Kid two") == [
        "**1.** Plain", "",
        "**2.** Nested parent", "",
        "**2.a)** Kid one", "",
        "**2.b)** Kid two",
    ]


def test_nested_restart_exact_layout(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item P1\n"
        "\\begin{enumerate}\n"
        "\\item x\n"
        "\\item y\n"
        "\\end{enumerate}\n"
        "\\item P2\n"
        "\\begin{enumerate}\n"
        "\\item z\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "**1.** P1", "**2.a)** z") == [
        "**1.** P1", "",
        "**1.a)** x", "",
        "**1.b)** y", "",
        "**2.** P2", "",
        "**2.a)** z",
    ]


def test_nested_start_exact_layout(convert):
    src = (
        "\\begin{enumerate}[start=5]\n"
        "\\item P\n"
        "\\begin{enumerate}\n"
        "\\item c1\n"
        "\\item c2\n"
        "\\end{enumerate}\n"
        "\\item Q\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "**5.** P", "**6.** Q") == [
        "**5.** P", "",
        "**5.a)** c1", "",
        "**5.b)** c2", "",
        "**6.** Q",
    ]
