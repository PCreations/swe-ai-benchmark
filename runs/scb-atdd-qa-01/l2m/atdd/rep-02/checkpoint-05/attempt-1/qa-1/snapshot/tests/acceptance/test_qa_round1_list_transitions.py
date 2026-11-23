"""QA round 1 (exercice / simple-enumerate checkpoint): list transitions.

QA's expected output for the "enumerate itemize render modes" scenario is

    :::info Exercice 1:\n\nIntro\n\n:::\n-   Bullet\n4.  Step A\n\n5.  Step B\n\n-   Tail bullet\n

i.e. a rendered enumerate item that is followed by an itemize bullet is
separated from it by one blank line (the enumerate blank-line separator
rules), while a bullet directly followed by an enumerate item is not
(the earlier exception "after a nested itemize bullet"). The current code
emits no blank line between an enumerate item and the next bullet.
"""

import pytest

from conftest import run_l2m


def conv(tmp_path, source, extra=()):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out" / "result.md"
    proc = run_l2m([str(src), "-o", str(out), *extra], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    return out.read_text(encoding="utf-8")


ENUM_IN_ITEMIZE_START = (
    "\\begin{itemize}\n"
    "\\item Bullet\n"
    "\\begin{enumerate}[start=4]\n"
    "\\item Step A\n"
    "\\item Step B\n"
    "\\end{enumerate}\n"
    "\\item Tail bullet\n"
    "\\end{itemize}\n"
)


@pytest.mark.parametrize(
    "extra_args, expected",
    [
        (
            ["--docusaurus", "--simple-enumerate"],
            ":::info Exercice 1:\n\nIntro\n\n:::\n"
            "-   Bullet\n4.  Step A\n\n5.  Step B\n\n-   Tail bullet\n",
        ),
        (
            ["--mkdocs", "--simple-enumerate"],
            '!!!info "Exercice 1:"\n\n    Intro\n'
            "-   Bullet\n4.  Step A\n\n5.  Step B\n\n-   Tail bullet\n",
        ),
    ],
)
def test_enumerate_itemize_render_modes(tmp_path, extra_args, expected):
    src = "\\begin{exercice}\nIntro\n\\end{exercice}\n" + ENUM_IN_ITEMIZE_START
    assert conv(tmp_path, src, extra_args) == expected


def test_enumerate_in_itemize_simple_with_start(tmp_path):
    out = conv(tmp_path, ENUM_IN_ITEMIZE_START, ["--simple-enumerate"])
    assert out.strip("\n") == (
        "-   Bullet\n4.  Step A\n\n5.  Step B\n\n-   Tail bullet"
    )


def test_enumerate_in_itemize_start_attr(tmp_path):
    out = conv(tmp_path, ENUM_IN_ITEMIZE_START)
    assert out.strip("\n") == (
        "-   Bullet\n**4.** Step A\n\n**5.** Step B\n\n-   Tail bullet"
    )


def test_enumerate_inside_itemize_standalone(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item bullet\n"
        "\\begin{enumerate}\n"
        "\\item first\n"
        "\\item second\n"
        "\\end{enumerate}\n"
        "\\item after\n"
        "\\end{itemize}\n"
    )
    out = conv(tmp_path, src)
    assert "**2.** second\n\n-   after" in out
    assert out.strip("\n") == (
        "-   bullet\n**1.** first\n\n**2.** second\n\n-   after"
    )


ITEMIZE_IN_ENUM = (
    "\\begin{enumerate}[start=3]\n"
    "\\item One\n"
    "\\begin{itemize}\n"
    "\\item b1\n"
    "\\item b2\n"
    "\\end{itemize}\n"
    "\\item Two\n"
    "\\end{enumerate}\n"
)


def test_itemize_inside_enumerate_bullets(tmp_path):
    out = conv(tmp_path, ITEMIZE_IN_ENUM)
    assert out.strip("\n") == (
        "**3.** One\n\n-   b1\n-   b2\n**4.** Two"
    )


def test_itemize_inside_simple_enumerate_with_start(tmp_path):
    out = conv(tmp_path, ITEMIZE_IN_ENUM, ["--simple-enumerate"])
    assert out.strip("\n") == "3.  One\n\n-   b1\n-   b2\n4.  Two"


def test_simple_enumerate_itemize_interaction_no_simple(tmp_path):
    simple = conv(tmp_path, ITEMIZE_IN_ENUM, ["--simple-enumerate"])
    plain = conv(tmp_path, ITEMIZE_IN_ENUM)
    # Same blank-line layout in both modes; only the labels differ.
    assert plain.replace("**3.** ", "3.  ").replace("**4.** ", "4.  ") == simple
    assert "**3.** One\n\n-   b1" in plain


def test_nested_enumerate_simple_then_itemize(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\begin{enumerate}\n"
        "\\item c1\n"
        "\\item c2\n"
        "\\end{enumerate}\n"
        "\\begin{itemize}\n"
        "\\item b1\n"
        "\\end{itemize}\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
    )
    out = conv(tmp_path, src, ["--simple-enumerate"])
    assert out.strip("\n") == (
        "1.  One\n\n    1.  c1\n\n    2.  c2\n\n-   b1\n2.  Two"
    )


def test_nested_enumerate_simple_then_top_level_itemize(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\begin{enumerate}\n"
        "\\item c1\n"
        "\\item c2\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
        "\\begin{itemize}\n"
        "\\item b1\n"
        "\\end{itemize}\n"
    )
    out = conv(tmp_path, src, ["--simple-enumerate"])
    assert out.strip("\n") == (
        "1.  One\n\n    1.  c1\n\n    2.  c2\n\n-   b1"
    )
