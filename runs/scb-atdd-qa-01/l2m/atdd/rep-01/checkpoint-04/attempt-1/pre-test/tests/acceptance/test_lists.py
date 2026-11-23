"""Acceptance tests for enumerate / itemize list conversion."""

import pytest

from conftest import content_lines, run_l2m


def item_region(text, first, last):
    """Exact lines from the line equal to `first` through the line equal to `last`."""
    lines = text.split("\n")
    i = lines.index(first)
    j = len(lines) - 1 - lines[::-1].index(last)
    assert i <= j
    return lines[i:j + 1]


def run_error(tmp_path, source):
    src = tmp_path / "doc.tex"
    src.write_text(source, encoding="utf-8")
    return run_l2m([src, "-o", tmp_path / "out.md"], cwd=tmp_path)


# ---------- enumerate ----------

def test_enumerate_basic(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\item Second\n"
        "\\item Third\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["**1.** First", "**2.** Second", "**3.** Third"]
    assert "\\item" not in out
    assert "\\begin" not in out and "\\end" not in out


def test_enumerate_items_separated_by_exactly_one_blank_line(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\item Second\n"
        "\\item Third\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "**1.** First", "**3.** Third") == [
        "**1.** First", "", "**2.** Second", "", "**3.** Third",
    ]


def test_enumerate_items_with_blank_lines_in_source(convert):
    src = (
        "\\begin{enumerate}\n"
        "\n"
        "\\item First\n"
        "\n\n\n"
        "\\item Second\n"
        "\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "**1.** First", "**2.** Second") == [
        "**1.** First", "", "**2.** Second",
    ]


def test_enumerate_indented_items(convert):
    src = (
        "\\begin{enumerate}\n"
        "    \\item Alpha\n"
        "\t\\item Beta\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["**1.** Alpha", "**2.** Beta"]


def test_enumerate_start_option(convert):
    src = (
        "\\begin{enumerate}[start=5]\n"
        "\\item Five\n"
        "\\item Six\n"
        "\\item Seven\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["**5.** Five", "**6.** Six", "**7.** Seven"]
    assert "start=" not in out


def test_enumerate_start_multi_digit(convert):
    src = (
        "\\begin{enumerate}[start=10]\n"
        "\\item Ten\n"
        "\\item Eleven\n"
        "\\end{enumerate}\n"
    )
    assert content_lines(convert(src)) == ["**10.** Ten", "**11.** Eleven"]


def test_enumerate_start_zero(convert):
    src = (
        "\\begin{enumerate}[start=0]\n"
        "\\item Zero\n"
        "\\item One\n"
        "\\end{enumerate}\n"
    )
    assert content_lines(convert(src)) == ["**0.** Zero", "**1.** One"]


def test_separate_enumerates_number_independently(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item A\n"
        "\\item B\n"
        "\\end{enumerate}\n"
        "Between\n"
        "\\begin{enumerate}\n"
        "\\item C\n"
        "\\item D\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert content_lines(out) == [
        "**1.** A", "**2.** B", "Between", "**1.** C", "**2.** D",
    ]


def test_start_option_does_not_leak_to_next_enumerate(convert):
    src = (
        "\\begin{enumerate}[start=3]\n"
        "\\item A\n"
        "\\end{enumerate}\n"
        "\\begin{enumerate}\n"
        "\\item B\n"
        "\\end{enumerate}\n"
    )
    assert content_lines(convert(src)) == ["**3.** A", "**1.** B"]


def test_enumerate_surrounding_text_preserved(convert):
    src = (
        "\\section{List}\n"
        "Intro text\n"
        "\\begin{enumerate}\n"
        "\\item \\textbf{Bold} item\n"
        "\\item \\emph{Em} item\n"
        "\\end{enumerate}\n"
        "Outro text\n"
    )
    out = convert(src)
    assert content_lines(out) == [
        "## List", "Intro text", "**1.** **Bold** item", "**2.** _Em_ item",
        "Outro text",
    ]


def test_enumerate_inside_document_body(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{enumerate}\n"
        "\\item One % comment\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["**1.** One", "**2.** Two"]
    assert "comment" not in out


# ---------- nested enumerate ----------

NESTED = (
    "\\begin{enumerate}\n"
    "\\item Parent one\n"
    "\\item Parent two\n"
    "\\begin{enumerate}\n"
    "\\item Child a\n"
    "\\item Child b\n"
    "\\item Child c\n"
    "\\end{enumerate}\n"
    "\\item Parent three\n"
    "\\end{enumerate}\n"
)


def test_nested_enumerate_labels(convert):
    out = convert(NESTED)
    assert content_lines(out) == [
        "**1.** Parent one",
        "**2.** Parent two",
        "**2.a)** Child a",
        "**2.b)** Child b",
        "**2.c)** Child c",
        "**3.** Parent three",
    ]


def test_nested_enumerate_children_separated_by_one_blank_line(convert):
    out = convert(NESTED)
    assert item_region(out, "**2.a)** Child a", "**2.c)** Child c") == [
        "**2.a)** Child a", "", "**2.b)** Child b", "", "**2.c)** Child c",
    ]


def test_nested_enumerate_letters_restart_per_block(convert):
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
    assert content_lines(convert(src)) == [
        "**1.** P1", "**1.a)** x", "**1.b)** y", "**2.** P2", "**2.a)** z",
    ]


def test_nested_enumerate_uses_parent_start_number(convert):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item P\n"
        "\\begin{enumerate}\n"
        "\\item c1\n"
        "\\end{enumerate}\n"
        "\\item Q\n"
        "\\end{enumerate}\n"
    )
    assert content_lines(convert(src)) == ["**7.** P", "**7.a)** c1", "**8.** Q"]


def test_nested_enumerate_letters_wrap_after_z(convert):
    children = "".join("\\item c%d\n" % i for i in range(28))
    src = (
        "\\begin{enumerate}\n"
        "\\item P\n"
        "\\begin{enumerate}\n"
        + children
        + "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    letters = "abcdefghijklmnopqrstuvwxyz"
    expected = ["**1.** P"] + [
        "**1.%s)** c%d" % (letters[i % 26], i) for i in range(28)
    ]
    assert content_lines(convert(src)) == expected


def test_enumerate_nesting_too_deep_errors(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item A\n"
        "\\begin{enumerate}\n"
        "\\item B\n"
        "\\begin{enumerate}\n"
        "\\item C\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    proc = run_error(tmp_path, src)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == [
        "Error: enumerate nesting deeper than one level"
    ]


# ---------- itemize ----------

def test_itemize_basic(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item Apple\n"
        "\\item Banana\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["-   Apple", "-   Banana"]
    assert "\\item" not in out
    assert "\\begin" not in out and "\\end" not in out


def test_itemize_exact_dash_three_spaces(convert):
    src = "\\begin{itemize}\n\\item X\n\\end{itemize}\n"
    lines = [ln for ln in convert(src).split("\n") if ln]
    assert lines == ["-   X"]


def test_itemize_inline_formatting(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item \\textbf{Key} point\n"
        "\\end{itemize}\n"
    )
    assert content_lines(convert(src)) == ["-   **Key** point"]


# ---------- interactions ----------

def test_enumerate_inside_itemize_is_top_level(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\item Other bullet\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert content_lines(out) == [
        "-   Bullet", "**1.** One", "**2.** Two", "-   Other bullet",
    ]
    assert item_region(out, "**1.** One", "**2.** Two") == [
        "**1.** One", "", "**2.** Two",
    ]


def test_enumerate_inside_itemize_with_start(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}[start=4]\n"
        "\\item Four\n"
        "\\item Five\n"
        "\\end{enumerate}\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["-   Bullet", "**4.** Four", "**5.** Five"]
    assert item_region(out, "**4.** Four", "**5.** Five") == [
        "**4.** Four", "", "**5.** Five",
    ]


def test_itemize_inside_enumerate_continues_numbering(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\begin{itemize}\n"
        "\\item bullet a\n"
        "\\item bullet b\n"
        "\\end{itemize}\n"
        "\\item Second\n"
        "\\item Third\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert content_lines(out) == [
        "**1.** First", "-   bullet a", "-   bullet b", "**2.** Second",
        "**3.** Third",
    ]


def test_no_blank_line_between_nested_bullet_and_next_item(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\begin{itemize}\n"
        "\\item bullet a\n"
        "\\item bullet b\n"
        "\\end{itemize}\n"
        "\\item Second\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert item_region(out, "-   bullet b", "**2.** Second") == [
        "-   bullet b", "**2.** Second",
    ]


# ---------- option errors ----------

@pytest.mark.parametrize(
    "opening",
    [
        "\\begin{enumerate}[label=(\\alph*)]",
        "\\begin{enumerate}[start=a]",
        "\\begin{enumerate}[start=-1]",
        "\\begin{enumerate}[start=]",
        "\\begin{enumerate}[start = 3]",
        "\\begin{enumerate}[start=3,label=a]",
        "\\begin{enumerate}[]",
        "\\begin{enumerate}[Start=2]",
        "\\begin{enumerate}[start=\u0663]",
    ],
)
def test_unsupported_enumerate_options_error(tmp_path, opening):
    src = opening + "\n\\item A\n\\end{enumerate}\n"
    proc = run_error(tmp_path, src)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: unsupported enumerate options"]


def test_unsupported_options_on_nested_enumerate_error(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item A\n"
        "\\begin{enumerate}[label=\\roman*]\n"
        "\\item B\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    proc = run_error(tmp_path, src)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: unsupported enumerate options"]
