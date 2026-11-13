import string
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
L2M = ROOT / "l2m.py"
TIMEOUT = 30


def run(cwd, *args):
    return subprocess.run(
        [sys.executable, str(L2M), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def convert(tmp_path, content):
    src = tmp_path / "in.tex"
    src.write_text(content, encoding="utf-8")
    res = run(tmp_path, "in.tex")
    assert res.returncode == 0, res.stderr
    return (tmp_path / "in.md").read_text(encoding="utf-8")


def core(text):
    return text.strip("\n")


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


def lines(text):
    return [l.rstrip() for l in core(text).splitlines()]


def assert_error(tmp_path, content, message):
    (tmp_path / "in.tex").write_text(content, encoding="utf-8")
    res = run(tmp_path, "in.tex")
    assert res.returncode == 1
    assert res.stderr.splitlines() == [message]


# ---------- enumerate ----------

def test_enumerate_basic(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}\n\\item Alpha\n\\item Beta\n\\item Gamma\n\\end{enumerate}\n")
    assert core(out) == "**1.** Alpha\n\n**2.** Beta\n\n**3.** Gamma"


def test_enumerate_indented_items(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}\n    \\item One\n    \\item Two\n\\end{enumerate}\n")
    assert core(out) == "**1.** One\n\n**2.** Two"


def test_enumerate_inside_document(tmp_path):
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{enumerate}\n\\item First\n\\item Second\n\\end{enumerate}\n"
        "\\end{document}\n"
    )
    out = convert(tmp_path, src)
    assert core(out) == "**1.** First\n\n**2.** Second"


def test_enumerate_start_option(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}[start=5]\n\\item A\n\\item B\n\\item C\n\\end{enumerate}\n")
    assert core(out) == "**5.** A\n\n**6.** B\n\n**7.** C"


def test_enumerate_start_multi_digit(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}[start=10]\n\\item A\n\\item B\n\\end{enumerate}\n")
    assert core(out) == "**10.** A\n\n**11.** B"


def test_enumerate_start_zero(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}[start=0]\n\\item A\n\\item B\n\\end{enumerate}\n")
    assert core(out) == "**0.** A\n\n**1.** B"


def test_separate_enumerates_independent_numbering(tmp_path):
    src = (
        "\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}\n\n"
        "Middle\n\n"
        "\\begin{enumerate}\n\\item C\n\\item D\n\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["**1.** A", "**2.** B", "Middle", "**1.** C", "**2.** D"]


def test_separate_enumerates_start_not_carried_over(tmp_path):
    src = (
        "\\begin{enumerate}[start=4]\n\\item A\n\\end{enumerate}\n\n"
        "\\begin{enumerate}\n\\item B\n\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["**4.** A", "**1.** B"]


def test_enumerate_item_formatting_converted(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}\n\\item \\textbf{Bold} and \\emph{it}\n\\end{enumerate}\n")
    assert core(out) == "**1.** **Bold** and _it_"


def test_enumerate_items_separated_by_exactly_one_blank_line(tmp_path):
    out = convert(tmp_path, "\\begin{enumerate}\n\\item A\n\n\n\\item B\n\\end{enumerate}\n")
    assert core(out) == "**1.** A\n\n**2.** B"


# ---------- nested enumerate ----------

def test_nested_enumerate_labels(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item Parent one\n"
        "\\begin{enumerate}\n\\item Child a\n\\item Child b\n\\end{enumerate}\n"
        "\\item Parent two\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == [
        "**1.** Parent one",
        "**1.a)** Child a",
        "**1.b)** Child b",
        "**2.** Parent two",
    ]


def test_nested_enumerate_children_separated_by_one_blank_line(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item P\n"
        "\\begin{enumerate}\n\\item X\n\\item Y\n\\item Z\n\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert "**1.a)** X\n\n**1.b)** Y\n\n**1.c)** Z" in out


def test_nested_enumerate_letters_restart_per_block(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item P1\n"
        "\\begin{enumerate}\n\\item X\n\\item Y\n\\end{enumerate}\n"
        "\\item P2\n"
        "\\begin{enumerate}\n\\item Z\n\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == [
        "**1.** P1",
        "**1.a)** X",
        "**1.b)** Y",
        "**2.** P2",
        "**2.a)** Z",
    ]


def test_nested_enumerate_uses_parent_start_number(tmp_path):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item P\n"
        "\\begin{enumerate}\n\\item X\n\\end{enumerate}\n"
        "\\item Q\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["**7.** P", "**7.a)** X", "**8.** Q"]


def test_nested_enumerate_letters_wrap_after_z(tmp_path):
    items = "".join("\\item c%d\n" % i for i in range(28))
    src = (
        "\\begin{enumerate}\n\\item P\n"
        "\\begin{enumerate}\n" + items + "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    letters = list(string.ascii_lowercase) + ["a", "b"]
    expected = ["**1.** P"] + ["**1.%s)** c%d" % (letters[i], i) for i in range(28)]
    assert nonblank(out) == expected


def test_enumerate_nesting_too_deep_error(tmp_path):
    src = (
        "\\begin{enumerate}\n\\item A\n"
        "\\begin{enumerate}\n\\item B\n"
        "\\begin{enumerate}\n\\item C\n\\end{enumerate}\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    assert_error(tmp_path, src, "Error: enumerate nesting deeper than one level")


# ---------- itemize ----------

def test_itemize_basic(tmp_path):
    out = convert(tmp_path, "\\begin{itemize}\n\\item Apple\n\\item Banana\n\\end{itemize}\n")
    assert nonblank(out) == ["-   Apple", "-   Banana"]


def test_itemize_single_item_exact(tmp_path):
    out = convert(tmp_path, "\\begin{itemize}\n\\item Only\n\\end{itemize}\n")
    assert core(out) == "-   Only"


def test_itemize_item_formatting(tmp_path):
    out = convert(tmp_path, "\\begin{itemize}\n\\item \\emph{x} y\n\\end{itemize}\n")
    assert core(out) == "-   _x_ y"


# ---------- interactions ----------

def test_enumerate_inside_itemize(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}\n\\item N1\n\\item N2\n\\end{enumerate}\n"
        "\\item Bullet two\n"
        "\\end{itemize}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["-   Bullet", "**1.** N1", "**2.** N2", "-   Bullet two"]
    assert "**1.** N1\n\n**2.** N2" in out


def test_enumerate_inside_itemize_start_option(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}[start=3]\n\\item N1\n\\item N2\n\\end{enumerate}\n"
        "\\end{itemize}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["-   Bullet", "**3.** N1", "**4.** N2"]
    assert "**3.** N1\n\n**4.** N2" in out


def test_itemize_inside_enumerate(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\begin{itemize}\n\\item x\n\\item y\n\\end{itemize}\n"
        "\\item Two\n"
        "\\item Three\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["**1.** One", "-   x", "-   y", "**2.** Two", "**3.** Three"]
    assert "-   y\n**2.** Two" in out
    assert "**2.** Two\n\n**3.** Three" in out


# ---------- option errors ----------

@pytest.mark.parametrize("opt", [
    "[start=abc]",
    "[label=(a)]",
    "[start=-1]",
    "[start=]",
    "[start=3,label=a]",
    "[start = 3]",
    "[]",
    "[3]",
])
def test_unsupported_enumerate_options(tmp_path, opt):
    src = "\\begin{enumerate}" + opt + "\n\\item A\n\\end{enumerate}\n"
    assert_error(tmp_path, src, "Error: unsupported enumerate options")


def test_unsupported_options_on_nested_enumerate(tmp_path):
    src = (
        "\\begin{enumerate}\n\\item A\n"
        "\\begin{enumerate}[label=i]\n\\item B\n\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    assert_error(tmp_path, src, "Error: unsupported enumerate options")


# ---------- prior behavior around lists ----------

def test_text_around_list_preserved(tmp_path):
    src = (
        "\\section{Items}\n\nIntro text.\n\n"
        "\\begin{itemize}\n\\item a\n\\end{itemize}\n\n"
        "Outro text.\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["## Items", "Intro text.", "-   a", "Outro text."]
    assert "\n\n\n" not in out
