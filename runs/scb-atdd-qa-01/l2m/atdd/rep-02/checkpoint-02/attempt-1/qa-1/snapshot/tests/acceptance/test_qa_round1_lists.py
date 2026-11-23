"""QA round 1 (enumerate/itemize checkpoint): nested enumerate spacing.

Spec: "Consecutive rendered enumerate items are separated by exactly one
blank line" and "Consecutive rendered nested-enumerate child items are also
separated by exactly one blank line". A parent item followed by its first
nested child are consecutive rendered enumerate items, so a blank line must
separate them, just as one separates the last child from the next parent.
The only exception the spec makes is after a nested *itemize* bullet.
"""


def _nested(open_line="\\begin{enumerate}"):
    return (
        open_line + "\n"
        "\\item Parent one\n"
        "\\begin{enumerate}\n"
        "\\item Child a\n"
        "\\item Child b\n"
        "\\end{enumerate}\n"
        "\\item Parent two\n"
        "\\end{enumerate}\n"
    )


def test_nested_enum_exact_output(convert):
    out = convert(_nested())
    assert out.strip("\n") == (
        "**1.** Parent one\n"
        "\n"
        "**1.a)** Child a\n"
        "\n"
        "**1.b)** Child b\n"
        "\n"
        "**2.** Parent two"
    )


def test_nested_enum_blank_line_between_parent_and_first_child(convert):
    out = convert(_nested())
    assert "**1.** Parent one\n\n**1.a)** Child a" in out
    assert "**1.** Parent one\n**1.a)**" not in out


def test_nested_start_exact_output(convert):
    out = convert(_nested("\\begin{enumerate}[start=5]"))
    assert out.strip("\n") == (
        "**5.** Parent one\n"
        "\n"
        "**5.a)** Child a\n"
        "\n"
        "**5.b)** Child b\n"
        "\n"
        "**6.** Parent two"
    )


def test_nested_restart_exact_output(convert):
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
        "\\item w\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip("\n") == (
        "**1.** P1\n"
        "\n"
        "**1.a)** x\n"
        "\n"
        "**1.b)** y\n"
        "\n"
        "**2.** P2\n"
        "\n"
        "**2.a)** z\n"
        "\n"
        "**2.b)** w"
    )


def test_asymmetric_nesting_plain_then_nested_parent(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item Plain\n"
        "\\item Nested parent\n"
        "\\begin{enumerate}\n"
        "\\item Sub one\n"
        "\\item Sub two\n"
        "\\end{enumerate}\n"
        "\\item After\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip("\n") == (
        "**1.** Plain\n"
        "\n"
        "**2.** Nested parent\n"
        "\n"
        "**2.a)** Sub one\n"
        "\n"
        "**2.b)** Sub two\n"
        "\n"
        "**3.** After"
    )


def test_asymmetric_nesting_nested_parent_last(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item Plain\n"
        "\\item Nested parent\n"
        "\\begin{enumerate}\n"
        "\\item Sub one\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip("\n") == (
        "**1.** Plain\n"
        "\n"
        "**2.** Nested parent\n"
        "\n"
        "**2.a)** Sub one"
    )
