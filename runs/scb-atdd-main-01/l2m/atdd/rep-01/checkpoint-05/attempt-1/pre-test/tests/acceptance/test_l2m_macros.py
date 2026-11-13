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
    return [l.strip() for l in text.splitlines() if l.strip()]


def assert_error(tmp_path, content, message):
    (tmp_path / "in.tex").write_text(content, encoding="utf-8")
    res = run(tmp_path, "in.tex")
    assert res.returncode == 1
    assert res.stderr.splitlines() == [message]


def doc(preamble, body):
    return (
        "\\documentclass{article}\n"
        + preamble
        + "\\begin{document}\n"
        + body
        + "\\end{document}\n"
    )


CYCLE = "Error: cyclic macro definition"
GRAPHICS = "Error: malformed includegraphics command"
PARBOX = "Error: malformed parbox command"


# ---------- macro expansion ----------

def test_def_macro_expanded(tmp_path):
    out = convert(tmp_path, doc("\\def\\R{\\mathbb{R}}\n", "Let $x \\in \\R$.\n"))
    assert core(out) == "Let $x \\in \\mathbb{R}$."


def test_newcommand_macro_expanded(tmp_path):
    out = convert(tmp_path, doc("\\newcommand{\\N}{\\mathbb{N}}\n", "Take $n \\in \\N$.\n"))
    assert core(out) == "Take $n \\in \\mathbb{N}$."


def test_plain_text_macro_expanded(tmp_path):
    out = convert(tmp_path, doc("\\newcommand{\\name}{Alice}\n", "Hello \\name, bye.\n"))
    assert core(out) == "Hello Alice, bye."


def test_macro_used_multiple_times(tmp_path):
    out = convert(tmp_path, doc("\\def\\X{Q}\n", "\\X, \\X; \\X.\n"))
    assert core(out) == "Q, Q; Q."


def test_macro_exact_name_no_prefix_match(tmp_path):
    out = convert(tmp_path, doc("\\def\\R{X}\n", "Here \\Re, \\R.\n"))
    assert core(out) == "Here \\Re, X."


def test_macro_shared_prefix_both_defined(tmp_path):
    out = convert(
        tmp_path,
        doc("\\def\\R{X}\n\\def\\RR{Y}\n", "A \\RR, \\R, \\RR.\n"),
    )
    assert core(out) == "A Y, X, Y."


def test_parameterized_newcommand_ignored(tmp_path):
    out = convert(
        tmp_path,
        doc("\\newcommand{\\vect}[1]{\\mathbf{#1}}\n", "Vector $\\vect{v}$.\n"),
    )
    assert core(out) == "Vector $\\vect{v}$."


def test_parameterized_ignored_but_simple_still_expanded(tmp_path):
    out = convert(
        tmp_path,
        doc(
            "\\newcommand{\\vect}[1]{\\mathbf{#1}}\n\\newcommand{\\R}{\\mathbb{R}}\n",
            "$\\vect{v} \\in \\R$\n",
        ),
    )
    assert core(out) == "$\\vect{v} \\in \\mathbb{R}$"


def test_no_begin_document_no_macro_extraction(tmp_path):
    out = convert(tmp_path, "\\def\\R{X}\nThe \\R.\n")
    assert "The \\R." in out
    assert "The X." not in out


def test_definition_in_body_not_extracted(tmp_path):
    out = convert(tmp_path, doc("", "\\def\\Q{Z}\nValue \\Q.\n"))
    assert "Value \\Q." in out
    assert "Value Z." not in out


def test_macro_chain_expanded(tmp_path):
    out = convert(tmp_path, doc("\\def\\A{\\B}\n\\def\\B{C}\n", "Got \\A.\n"))
    assert core(out) == "Got C."


def test_macro_chain_defined_in_reverse_order(tmp_path):
    out = convert(
        tmp_path,
        doc("\\newcommand{\\C}{done}\n\\newcommand{\\B}{\\C}\n\\newcommand{\\A}{\\B}\n",
            "Got \\A.\n"),
    )
    assert core(out) == "Got done."


def test_mixed_def_and_newcommand_chain(tmp_path):
    out = convert(
        tmp_path,
        doc("\\def\\A{[\\B]}\n\\newcommand{\\B}{b}\n", "x \\A y\n"),
    )
    assert core(out) == "x [b] y"


def test_expanded_content_is_converted(tmp_path):
    out = convert(tmp_path, doc("\\def\\B{\\textbf{bold}}\n", "Very \\B.\n"))
    assert core(out) == "Very **bold**."


def test_expanded_content_converted_section(tmp_path):
    out = convert(tmp_path, doc("\\newcommand{\\intro}{Introduction}\n", "\\section{\\intro}\n"))
    assert core(out) == "## Introduction"


def test_preamble_not_output(tmp_path):
    out = convert(tmp_path, doc("\\def\\R{X}\n", "Body \\R.\n"))
    assert "\\def" not in out
    assert core(out) == "Body X."


def test_cycle_two_macros(tmp_path):
    assert_error(tmp_path, doc("\\def\\A{\\B}\n\\def\\B{\\A}\n", "Use \\A.\n"), CYCLE)


def test_cycle_self_reference(tmp_path):
    assert_error(tmp_path, doc("\\newcommand{\\A}{x\\A}\n", "Use \\A.\n"), CYCLE)


def test_cycle_three_macros_newcommand(tmp_path):
    assert_error(
        tmp_path,
        doc("\\newcommand{\\A}{\\B}\n\\newcommand{\\B}{\\C}\n\\newcommand{\\C}{\\A}\n",
            "Use \\A.\n"),
        CYCLE,
    )


def test_cycle_error_produces_no_stdout_success(tmp_path):
    (tmp_path / "in.tex").write_text(
        doc("\\def\\A{\\B}\n\\def\\B{\\A}\n", "Use \\A.\n"), encoding="utf-8")
    res = run(tmp_path, "in.tex")
    assert res.returncode == 1
    assert res.stderr.splitlines() == [CYCLE]


def test_prefix_names_not_cycle(tmp_path):
    # \A references \AB, which is a different command; no cycle.
    out = convert(tmp_path, doc("\\def\\A{\\AB}\n\\def\\AB{z}\n", "v \\A.\n"))
    assert core(out) == "v z."


# ---------- includegraphics ----------

def test_includegraphics_basic(tmp_path):
    out = convert(tmp_path, "\\includegraphics{fig.png}\n")
    assert core(out) == "![image](fig.png)"


def test_includegraphics_with_options(tmp_path):
    out = convert(tmp_path, "\\includegraphics[width=0.5\\textwidth]{img/plot.pdf}\n")
    assert core(out) == "![image](img/plot.pdf)"


def test_includegraphics_inline_text(tmp_path):
    out = convert(tmp_path, "See \\includegraphics[scale=2]{a.jpg} here.\n")
    assert core(out) == "See ![image](a.jpg) here."


def test_includegraphics_in_document_body(tmp_path):
    out = convert(tmp_path, doc("\\usepackage{graphicx}\n", "\\includegraphics{x.png}\n"))
    assert core(out) == "![image](x.png)"


def test_includegraphics_via_macro(tmp_path):
    out = convert(tmp_path, doc("\\newcommand{\\logo}{\\includegraphics{logo.png}}\n", "\\logo\n"))
    assert core(out) == "![image](logo.png)"


@pytest.mark.parametrize("src", [
    "\\includegraphics\n",
    "\\includegraphics[width=3cm]\n",
    "\\includegraphics{fig.png\n",
    "\\includegraphics[width=3cm]{fig.png\n",
])
def test_includegraphics_malformed(tmp_path, src):
    assert_error(tmp_path, src, GRAPHICS)


# ---------- environment unwrapping ----------

def test_multicols_unwrapped(tmp_path):
    out = convert(tmp_path, "\\begin{multicols}{2}\nLeft text\n\nRight text\n\\end{multicols}\n")
    assert nonblank(out) == ["Left text", "Right text"]
    assert "multicols" not in out


def test_minipage_unwrapped(tmp_path):
    out = convert(tmp_path, "\\begin{minipage}{0.5\\textwidth}\nInside box\n\\end{minipage}\n")
    assert nonblank(out) == ["Inside box"]
    assert "minipage" not in out


def test_minipage_content_still_converted(tmp_path):
    out = convert(tmp_path, "\\begin{minipage}{3cm}\n\\textbf{Hi}\n\\end{minipage}\n")
    assert nonblank(out) == ["**Hi**"]


def test_multicols_with_surrounding_text(tmp_path):
    out = convert(tmp_path, "Before\n\n\\begin{multicols}{3}\nMiddle\n\\end{multicols}\n\nAfter\n")
    assert nonblank(out) == ["Before", "Middle", "After"]


def test_parbox_unwrapped(tmp_path):
    out = convert(tmp_path, "A \\parbox{3cm}{boxed text} B\n")
    assert core(out) == "A boxed text B"


def test_parbox_textwidth(tmp_path):
    out = convert(tmp_path, "\\parbox{0.4\\textwidth}{Hello}\n")
    assert core(out) == "Hello"


@pytest.mark.parametrize("src", [
    "\\parbox{3cm}\n",
    "\\parbox\n",
    "\\parbox{3cm}{unclosed\n",
    "\\parbox{3cm text}\n",
])
def test_parbox_malformed(tmp_path, src):
    assert_error(tmp_path, src, PARBOX)


# ---------- \np ----------

def test_np_plain_text(tmp_path):
    out = convert(tmp_path, "Total \\np{12345} items.\n")
    assert core(out) == "Total 12345 items."


def test_np_inline_math(tmp_path):
    out = convert(tmp_path, "Value $x = \\np{3.14159}$ here.\n")
    assert core(out) == "Value $x = 3.14159$ here."


def test_np_multiple(tmp_path):
    out = convert(tmp_path, "\\np{1}, \\np{20} and $\\np{300}$\n")
    assert core(out) == "1, 20 and $300$"


def test_np_via_macro(tmp_path):
    out = convert(tmp_path, doc("\\def\\bignum{\\np{1000000}}\n", "Big: \\bignum.\n"))
    assert core(out) == "Big: 1000000."
