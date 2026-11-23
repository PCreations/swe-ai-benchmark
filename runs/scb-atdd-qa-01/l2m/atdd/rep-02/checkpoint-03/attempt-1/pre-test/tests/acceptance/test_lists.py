"""Acceptance tests for enumerate / itemize list conversion."""

import string

import pytest

from conftest import run_l2m


def nonblank(text):
    return [l for l in text.split("\n") if l.strip()]


def run_raw(tmp_path, source):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out" / "result.md"
    proc = run_l2m([str(src), "-o", str(out)], tmp_path)
    return proc


def enum(*items, opts=""):
    body = "".join(f"\\item {i}\n" for i in items)
    return f"\\begin{{enumerate}}{opts}\n{body}\\end{{enumerate}}\n"


# ---- enumerate basics ----

def test_enumerate_basic_numbering(convert):
    out = convert(enum("Alpha", "Beta", "Gamma"))
    assert nonblank(out) == ["**1.** Alpha", "**2.** Beta", "**3.** Gamma"]


def test_enumerate_items_separated_by_one_blank_line(convert):
    out = convert(enum("Alpha", "Beta", "Gamma"))
    assert out.strip() == "**1.** Alpha\n\n**2.** Beta\n\n**3.** Gamma"


def test_enumerate_single_item(convert):
    out = convert(enum("Only"))
    assert out.strip() == "**1.** Only"


def test_enumerate_inside_document(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        + enum("One", "Two")
        + "\\end{document}\n"
    )
    out = convert(src)
    assert out.strip() == "**1.** One\n\n**2.** Two"


def test_enumerate_with_surrounding_text(convert):
    out = convert("Intro\n\n" + enum("One", "Two") + "\nOutro\n")
    nb = nonblank(out)
    assert nb == ["Intro", "**1.** One", "**2.** Two", "Outro"]
    assert "**1.** One\n\n**2.** Two" in out


def test_enumerate_indented_items(convert):
    src = "\\begin{enumerate}\n    \\item First\n    \\item Second\n\\end{enumerate}\n"
    out = convert(src)
    assert out.strip() == "**1.** First\n\n**2.** Second"


def test_enumerate_item_inline_formatting(convert):
    out = convert(enum("\\textbf{bold} and \\emph{it}", "math $x^2$"))
    assert nonblank(out) == ["**1.** **bold** and _it_", "**2.** math $x^2$"]


def test_enumerate_item_trailing_comment_removed(convert):
    out = convert(enum("Visible % hidden", "Next"))
    assert "hidden" not in out
    assert nonblank(out) == ["**1.** Visible", "**2.** Next"]


def test_separate_enumerates_restart_numbering(convert):
    out = convert(enum("A", "B") + "\nMiddle\n\n" + enum("C", "D"))
    assert nonblank(out) == ["**1.** A", "**2.** B", "Middle", "**1.** C", "**2.** D"]


def test_adjacent_enumerates_restart_numbering(convert):
    out = convert(enum("A", "B") + enum("C"))
    nb = nonblank(out)
    assert nb == ["**1.** A", "**2.** B", "**1.** C"]


# ---- start=N ----

def test_enumerate_start_option(convert):
    out = convert(enum("A", "B", "C", opts="[start=5]"))
    assert out.strip() == "**5.** A\n\n**6.** B\n\n**7.** C"


def test_enumerate_start_multi_digit(convert):
    out = convert(enum("A", "B", opts="[start=99]"))
    assert nonblank(out) == ["**99.** A", "**100.** B"]


def test_enumerate_start_zero(convert):
    out = convert(enum("A", "B", opts="[start=0]"))
    assert nonblank(out) == ["**0.** A", "**1.** B"]


def test_start_does_not_leak_to_next_enumerate(convert):
    out = convert(enum("A", "B", opts="[start=3]") + "\nText\n\n" + enum("C"))
    assert nonblank(out) == ["**3.** A", "**4.** B", "Text", "**1.** C"]


# ---- nested enumerate ----

def test_nested_enumerate_labels(convert):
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
    assert nonblank(out) == [
        "**1.** Parent one",
        "**1.a)** Child a",
        "**1.b)** Child b",
        "**2.** Parent two",
    ]
    assert "**1.a)** Child a\n\n**1.b)** Child b" in out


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
        "\\item w\n"
        "\\item v\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == [
        "**1.** P1",
        "**1.a)** x",
        "**1.b)** y",
        "**2.** P2",
        "**2.a)** z",
        "**2.b)** w",
        "**2.c)** v",
    ]
    assert "**2.a)** z\n\n**2.b)** w\n\n**2.c)** v" in out


def test_nested_enumerate_uses_start_parent_number(convert):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item P\n"
        "\\begin{enumerate}\n"
        "\\item c1\n"
        "\\end{enumerate}\n"
        "\\item Q\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["**7.** P", "**7.a)** c1", "**8.** Q"]


def test_nested_enumerate_letters_wrap_after_z(convert):
    children = "".join(f"\\item c{i}\n" for i in range(28))
    src = (
        "\\begin{enumerate}\n"
        "\\item Parent\n"
        "\\begin{enumerate}\n"
        + children
        + "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    letters = list(string.ascii_lowercase) + ["a", "b"]
    expected = ["**1.** Parent"] + [f"**1.{letters[i]})** c{i}" for i in range(28)]
    assert nonblank(out) == expected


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
    proc = run_raw(tmp_path, src)
    assert proc.returncode == 1
    assert proc.stderr == "Error: enumerate nesting deeper than one level\n"


# ---- itemize ----

def test_itemize_basic(convert):
    src = "\\begin{itemize}\n\\item one\n\\item two\n\\item three\n\\end{itemize}\n"
    out = convert(src)
    assert nonblank(out) == ["-   one", "-   two", "-   three"]


def test_itemize_inline_formatting(convert):
    src = "\\begin{itemize}\n  \\item \\textbf{b}\n  \\item \\emph{e}\n\\end{itemize}\n"
    out = convert(src)
    assert nonblank(out) == ["-   **b**", "-   _e_"]


def test_itemize_does_not_disturb_surrounding_text(convert):
    src = "Before\n\n\\begin{itemize}\n\\item x\n\\end{itemize}\n\nAfter\n"
    out = convert(src)
    assert nonblank(out) == ["Before", "-   x", "After"]
    assert "\\begin" not in out and "\\end" not in out and "\\item" not in out


# ---- interactions ----

def test_enumerate_inside_itemize_standalone(convert):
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
    out = convert(src)
    assert nonblank(out) == [
        "-   bullet",
        "**1.** first",
        "**2.** second",
        "-   after",
    ]
    assert "**1.** first\n\n**2.** second" in out


def test_enumerate_inside_itemize_with_start(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item bullet\n"
        "\\begin{enumerate}[start=4]\n"
        "\\item first\n"
        "\\item second\n"
        "\\end{enumerate}\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["-   bullet", "**4.** first", "**5.** second"]
    assert "**4.** first\n\n**5.** second" in out


def test_itemize_inside_enumerate_continues_numbering(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\begin{itemize}\n"
        "\\item b1\n"
        "\\item b2\n"
        "\\end{itemize}\n"
        "\\item Two\n"
        "\\item Three\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == [
        "**1.** One",
        "-   b1",
        "-   b2",
        "**2.** Two",
        "**3.** Three",
    ]
    assert "-   b2\n**2.** Two" in out
    assert "**2.** Two\n\n**3.** Three" in out


# ---- option errors ----

@pytest.mark.parametrize(
    "opts",
    [
        "[label=(\\alph*)]",
        "[start=a]",
        "[start=]",
        "[start=-1]",
        "[start=1,label=x]",
        "[ start=1]",
        "[start = 2]",
        "[Start=2]",
        "[start=1.5]",
        "[]",
    ],
)
def test_unsupported_enumerate_options_error(tmp_path, opts):
    proc = run_raw(tmp_path, enum("A", "B", opts=opts))
    assert proc.returncode == 1
    assert proc.stderr == "Error: unsupported enumerate options\n"


def test_unsupported_options_on_nested_enumerate_error(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item A\n"
        "\\begin{enumerate}[label=(i)]\n"
        "\\item B\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    proc = run_raw(tmp_path, src)
    assert proc.returncode == 1
    assert proc.stderr == "Error: unsupported enumerate options\n"
