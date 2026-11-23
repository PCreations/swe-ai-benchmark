from conftest import content_lines


# ---------- comments ----------

def test_comment_removed_to_end_of_line(convert):
    out = convert("Hello % a comment\nWorld\n")
    assert content_lines(out) == ["Hello", "World"]
    assert "comment" not in out


def test_full_line_comment_removed(convert):
    out = convert("% only a comment\nText\n")
    assert content_lines(out) == ["Text"]


def test_escaped_percent_is_literal(convert):
    out = convert("Rate is 50\\% today % hidden\n")
    assert content_lines(out) == ["Rate is 50\\% today"]
    assert "hidden" not in out


def test_comment_hides_begin_document(convert):
    src = (
        "% \\begin{document}\n"
        "Preamble text\n"
        "\\begin{document}\n"
        "Real body\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["Real body"]


def test_commented_end_document_ignored(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "First\n"
        "% \\end{document}\n"
        "Second\n"
        "\\end{document}\n"
        "After\n"
    )
    out = convert(src)
    assert content_lines(out) == ["First", "Second"]


# ---------- preamble / body ----------

def test_preamble_and_trailer_dropped(convert):
    src = (
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "Body line\n"
        "\\end{document}\n"
        "Trailing junk\n"
    )
    out = convert(src)
    assert content_lines(out) == ["Body line"]
    assert "documentclass" not in out
    assert "Trailing" not in out


def test_no_begin_document_keeps_everything(convert):
    out = convert("Line one\nLine two\n")
    assert content_lines(out) == ["Line one", "Line two"]


# ---------- line stripping ----------

def test_lines_are_stripped_interior_spacing_kept(convert):
    out = convert("   leading\ntrailing   \n\t tabbed  a   b \t\n")
    assert out.strip().split("\n") == ["leading", "trailing", "tabbed  a   b"]


def test_indented_section_converted_after_strip(convert):
    out = convert("    \\section{Indented}\n")
    assert content_lines(out) == ["## Indented"]


# ---------- display math ----------

def test_display_math_single_line(convert):
    out = convert("\\[x^2 + y^2\\]\n")
    assert out.strip().split("\n") == ["$$", "x^2 + y^2", "$$"]


def test_display_math_multi_line(convert):
    out = convert("\\[\na + b\n\\]\n")
    assert out.strip().split("\n") == ["$$", "a + b", "$$"]


def test_display_math_with_surrounding_text(convert):
    out = convert("Before \\[ E = mc^2 \\] after\n")
    assert content_lines(out) == ["Before", "$$", "E = mc^2", "$$", "after"]


def test_multiple_display_math_on_one_line(convert):
    out = convert("A \\[x\\] B \\[y\\] C\n")
    assert content_lines(out) == [
        "A", "$$", "x", "$$", "B", "$$", "y", "$$", "C",
    ]


def test_inline_math_preserved(convert):
    out = convert("Let $a+b=c$ hold.\n")
    assert content_lines(out) == ["Let $a+b=c$ hold."]


# ---------- sections and inline formatting ----------

def test_section_commands(convert):
    src = "\\section{One}\n\\subsection{Two}\n\\subsubsection{Three}\n"
    out = convert(src)
    assert content_lines(out) == ["## One", "### Two", "#### Three"]


def test_emph_and_textbf(convert):
    out = convert("This is \\emph{important} and \\textbf{bold} text.\n")
    assert content_lines(out) == ["This is _important_ and **bold** text."]


def test_multiple_inline_commands_same_line(convert):
    out = convert("\\textbf{a} \\textbf{b} \\emph{c} \\emph{d}\n")
    assert content_lines(out) == ["**a** **b** _c_ _d_"]


# ---------- command deletion ----------

def test_vspace_removed_without_whitespace_cleanup(convert):
    out = convert("Hello\\vspace{2em}World\nA \\vspace{1cm} B\n")
    assert content_lines(out) == ["HelloWorld", "A  B"]


def test_skip_commands_removed(convert):
    out = convert("x\\medskip y \\smallskip z\\bigskip!\n")
    assert content_lines(out) == ["x y  z!"]


def test_skip_command_alone_on_line(convert):
    out = convert("Para one\n\\bigskip\nPara two\n")
    assert "bigskip" not in out
    assert content_lines(out) == ["Para one", "Para two"]


# ---------- blank line normalization ----------

def test_many_blank_lines_collapsed(convert):
    out = convert("A\n\n\n\n\nB\n")
    assert "\n\n\n" not in out
    assert "A\n\nB" in out


def test_exactly_one_blank_line_kept(convert):
    out = convert("A\n\nB\n")
    assert "A\n\nB" in out


def test_single_newline_kept(convert):
    out = convert("A\nB\n")
    assert "A\nB" in out


def test_whitespace_only_lines_become_blank_then_collapse(convert):
    out = convert("A\n   \n\t\n  \nB\n")
    assert "A\n\nB" in out
    assert "\n\n\n" not in out


def test_normalization_after_deletion_and_comments(convert):
    out = convert("A\n\\medskip\n% comment\n\\vspace{1em}\n\nB\n")
    assert "A\n\nB" in out
    assert "\n\n\n" not in out


# ---------- combined document ----------

def test_full_document(convert):
    src = (
        "\\documentclass{article}\n"
        "% preamble comment\n"
        "\\begin{document}\n"
        "  \\section{Introduction}  \n"
        "We study \\emph{things} with $x$. % note\n"
        "\n"
        "\n"
        "\n"
        "\\subsection{Result}\n"
        "\\textbf{Claim:} it costs 5\\%.\n"
        "\\[ f(x) = x \\]\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert "\n\n\n" not in out
    assert content_lines(out) == [
        "## Introduction",
        "We study _things_ with $x$.",
        "### Result",
        "**Claim:** it costs 5\\%.",
        "$$",
        "f(x) = x",
        "$$",
    ]
    assert "with $x$.\n\n### Result" in out
