"""Acceptance tests: preamble macro expansion, \\includegraphics, layout
environment unwrapping, \\parbox and \\np."""

import pytest

from conftest import run_l2m


def run_raw(tmp_path, source):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    return run_l2m([str(src), "-o", str(out)], tmp_path)


def doc(preamble, body):
    return (
        "\\documentclass{article}\n"
        + preamble
        + "\\begin{document}\n"
        + body
        + "\\end{document}\n"
    )


def nonempty(text):
    return [l for l in text.strip().split("\n") if l.strip()]


# ---------------------------------------------------------------- macros


def test_def_macro_expanded_in_body(convert):
    out = convert(doc("\\def\\R{\\mathbb{R}}\n", "Let $x \\in \\R$ hold.\n"))
    assert out.strip() == "Let $x \\in \\mathbb{R}$ hold."


def test_newcommand_macro_expanded_in_body(convert):
    out = convert(doc("\\newcommand{\\name}{Alice}\n", "Hello \\name today.\n"))
    assert out.strip() == "Hello Alice today."


def test_multiple_macros_and_repeated_uses(convert):
    pre = "\\def\\A{alpha}\n\\newcommand{\\B}{beta}\n"
    out = convert(doc(pre, "\\A and \\B and \\A.\n"))
    assert out.strip() == "alpha and beta and alpha."


def test_macro_prefix_does_not_partially_match(convert):
    pre = "\\newcommand{\\foo}{X}\n"
    out = convert(doc(pre, "\\foobar and \\foo end\n"))
    assert out.strip() == "\\foobar and X end"


def test_macros_sharing_prefix_each_matched_exactly(convert):
    pre = "\\newcommand{\\foo}{ONE}\n\\newcommand{\\foobar}{TWO}\n"
    out = convert(doc(pre, "\\foobar \\foo \\foobar\n"))
    assert out.strip() == "TWO ONE TWO"


def test_short_macro_does_not_match_longer_preamble_macro_order_reversed(convert):
    pre = "\\newcommand{\\foobar}{TWO}\n\\def\\foo{ONE}\n"
    out = convert(doc(pre, "\\foo, \\foobar.\n"))
    assert out.strip() == "ONE, TWO."


def test_macro_chain_expanded_until_stable(convert):
    pre = "\\def\\A{\\B}\n\\def\\B{\\C}\n\\newcommand{\\C}{done}\n"
    out = convert(doc(pre, "Result: \\A\n"))
    assert out.strip() == "Result: done"


def test_macro_chain_defined_in_reverse_order(convert):
    pre = "\\newcommand{\\C}{final}\n\\newcommand{\\B}{[\\C]}\n\\def\\A{<\\B>}\n"
    out = convert(doc(pre, "\\A\n"))
    assert out.strip() == "<[final]>"


def test_expanded_macro_content_is_converted(convert):
    pre = "\\newcommand{\\imp}{\\textbf{important}}\n"
    out = convert(doc(pre, "This is \\imp.\n"))
    assert out.strip() == "This is **important**."


def test_expanded_macro_content_section(convert):
    pre = "\\def\\intro{\\section{Intro}}\n"
    out = convert(doc(pre, "\\intro\n"))
    assert out.strip() == "## Intro"


def test_parameterized_newcommand_ignored(convert):
    pre = "\\newcommand{\\vect}[1]{\\mathbf{#1}}\n"
    out = convert(doc(pre, "Vector $\\vect{v}$ here\n"))
    assert out.strip() == "Vector $\\vect{v}$ here"


def test_parameterized_self_reference_is_not_a_cycle(tmp_path):
    pre = "\\newcommand{\\loopy}[1]{\\loopy{#1}}\n\\def\\ok{fine}\n"
    proc = run_raw(tmp_path, doc(pre, "\\ok\n"))
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "out.md").read_text(encoding="utf-8").strip() == "fine"


def test_body_definitions_not_extracted(convert):
    src = doc("", "Before \\X after\n")
    out = convert(src)
    assert out.strip() == "Before \\X after"


def test_no_begin_document_no_macro_extraction(convert):
    src = "\\def\\X{REPLACED}\nValue: \\X end\n"
    out = convert(src)
    assert "Value: \\X end" in out
    assert "Value: REPLACED end" not in out


def test_no_begin_document_cycle_not_reported(tmp_path):
    src = "\\def\\A{\\B}\n\\def\\B{\\A}\nText\n"
    proc = run_raw(tmp_path, src)
    assert proc.returncode == 0, proc.stderr
    assert "Text" in (tmp_path / "out.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "preamble",
    [
        "\\def\\A{\\B}\n\\def\\B{\\A}\n",
        "\\newcommand{\\A}{x \\A y}\n",
        "\\def\\A{\\B}\n\\newcommand{\\B}{\\C}\n\\def\\C{\\A}\n",
    ],
)
def test_cyclic_macro_definition_error(tmp_path, preamble):
    proc = run_raw(tmp_path, doc(preamble, "Use \\A here\n"))
    assert proc.returncode == 1
    assert proc.stderr == "Error: cyclic macro definition\n"


# ------------------------------------------------------- includegraphics


def test_includegraphics_simple(convert):
    out = convert("\\includegraphics{figs/plot.png}\n")
    assert out.strip() == "![image](figs/plot.png)"


def test_includegraphics_options_discarded(convert):
    out = convert("\\includegraphics[width=0.5\\textwidth]{img/a.jpg}\n")
    assert out.strip() == "![image](img/a.jpg)"


def test_includegraphics_inline_with_text(convert):
    out = convert("See \\includegraphics[scale=2]{x.pdf} now\n")
    assert out.strip() == "See ![image](x.pdf) now"


def test_includegraphics_inside_document(convert):
    out = convert(doc("", "\\includegraphics{a.png}\n\\includegraphics{b.png}\n"))
    assert nonempty(out) == ["![image](a.png)", "![image](b.png)"]


def test_includegraphics_path_from_macro(convert):
    pre = "\\newcommand{\\logo}{\\includegraphics{logo.svg}}\n"
    out = convert(doc(pre, "\\logo\n"))
    assert out.strip() == "![image](logo.svg)"


@pytest.mark.parametrize(
    "body",
    [
        "\\includegraphics\n",
        "\\includegraphics figs/a.png\n",
        "\\includegraphics[width=3cm]\n",
        "\\includegraphics{unterminated.png\n",
    ],
)
def test_malformed_includegraphics_error(tmp_path, body):
    proc = run_raw(tmp_path, body)
    assert proc.returncode == 1
    assert proc.stderr == "Error: malformed includegraphics command\n"


# ------------------------------------------------- environment unwrapping


def test_multicols_unwrapped(convert):
    src = "\\begin{multicols}{2}\nLeft column\nRight column\n\\end{multicols}\n"
    out = convert(src)
    assert "multicols" not in out
    assert nonempty(out) == ["Left column", "Right column"]


def test_minipage_unwrapped(convert):
    src = "\\begin{minipage}{0.5\\textwidth}\nInside \\textbf{box}\n\\end{minipage}\n"
    out = convert(src)
    assert "minipage" not in out
    assert "textwidth" not in out
    assert nonempty(out) == ["Inside **box**"]


def test_nested_minipage_in_multicols(convert):
    src = (
        "\\begin{multicols}{3}\n"
        "\\begin{minipage}{4cm}\n"
        "Alpha\n"
        "\\end{minipage}\n"
        "Beta\n"
        "\\end{multicols}\n"
    )
    out = convert(src)
    assert "multicols" not in out and "minipage" not in out
    assert nonempty(out) == ["Alpha", "Beta"]


def test_parbox_unwrapped(convert):
    out = convert("A \\parbox{3cm}{inner text} B\n")
    assert out.strip() == "A inner text B"


def test_parbox_content_converted(convert):
    out = convert("\\parbox{0.4\\textwidth}{\\emph{soft}}\n")
    assert out.strip() == "_soft_"


@pytest.mark.parametrize(
    "body",
    [
        "\\parbox\n",
        "\\parbox{3cm}\n",
        "\\parbox{3cm} loose text\n",
        "\\parbox{3cm}{unterminated\n",
    ],
)
def test_malformed_parbox_error(tmp_path, body):
    proc = run_raw(tmp_path, body)
    assert proc.returncode == 1
    assert proc.stderr == "Error: malformed parbox command\n"


# -------------------------------------------------------------------- \np


def test_np_in_text(convert):
    out = convert("Total \\np{12345} items\n")
    assert out.strip() == "Total 12345 items"


def test_np_in_inline_math(convert):
    out = convert("Value $x = \\np{3.14159}$ approx\n")
    assert out.strip() == "Value $x = 3.14159$ approx"


def test_np_multiple(convert):
    out = convert("\\np{1000} and $\\np{2.5} + \\np{7}$\n")
    assert out.strip() == "1000 and $2.5 + 7$"


def test_np_from_macro(convert):
    pre = "\\def\\million{\\np{1000000}}\n"
    out = convert(doc(pre, "A \\million number\n"))
    assert out.strip() == "A 1000000 number"
