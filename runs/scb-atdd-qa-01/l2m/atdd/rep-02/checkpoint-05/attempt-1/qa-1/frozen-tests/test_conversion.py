def lines(text):
    """Non-empty-trimmed comparison helper: outer whitespace removed."""
    return text.strip().split("\n")


# ---- comments ----



def test_comment_removal(convert):
    out = convert("Hello % a comment\nWorld\n")
    assert lines(out) == ["Hello", "World"]


def test_full_line_comment_leaves_no_text(convert):
    out = convert("A\n% only comment\nB\n")
    assert "only comment" not in out
    assert "A" in out and "B" in out


def test_escaped_percent_not_comment(convert):
    out = convert("Rate is 50\\% of total % hidden\n")
    assert "hidden" not in out
    assert "of total" in out
    assert "50" in out
    assert "%" in out


# ---- document selection ----

def test_preamble_dropped(convert):
    src = (
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "Body text\n"
        "\\end{document}\n"
        "After end\n"
    )
    out = convert(src)
    assert out.strip() == "Body text"


def test_commented_begin_document_ignored(convert):
    src = (
        "Preamble line\n"
        "% \\begin{document}\n"
        "Second\n"
    )
    out = convert(src)
    # The comment-only line becomes an empty line (only text up to EOL is removed).
    assert lines(out) == ["Preamble line", "", "Second"]


def test_commented_begin_document_before_real_one(convert):
    src = (
        "Pre % \\begin{document}\n"
        "Junk\n"
        "\\begin{document}\n"
        "Real\n"
        "\\end{document}\n"
    )
    assert convert(src).strip() == "Real"


def test_commented_end_document_ignored(convert):
    src = (
        "\\begin{document}\n"
        "One\n"
        "% \\end{document}\n"
        "Two\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert "One" in out and "Two" in out


def test_no_document_whole_input_is_body(convert):
    out = convert("First\nSecond\n")
    assert lines(out) == ["First", "Second"]


# ---- line stripping ----

def test_lines_stripped_interior_spacing_kept(convert):
    out = convert("   \t a   b  \t\n\t\tc d\n")
    assert lines(out) == ["a   b", "c d"]


def test_indented_section_converted(convert):
    out = convert("    \\section{Indented}\n")
    assert out.strip() == "## Indented"


# ---- display math ----

def test_display_math_alone(convert):
    out = convert("\\[x^2 + y^2\\]\n")
    assert lines(out) == ["$$", "x^2 + y^2", "$$"]


def test_display_math_multiline(convert):
    out = convert("\\[\na + b\n= c\n\\]\n")
    assert lines(out) == ["$$", "a + b", "= c", "$$"]


def test_display_math_with_surrounding_text(convert):
    out = convert("Before \\[E=mc^2\\] after\n")
    got = [l.strip() for l in lines(out) if l.strip()]
    assert got == ["Before", "$$", "E=mc^2", "$$", "after"]


def test_multiple_display_math_same_line(convert):
    out = convert("\\[a\\]\\[b\\]\n")
    got = [l.strip() for l in lines(out) if l.strip()]
    assert got == ["$$", "a", "$$", "$$", "b", "$$"]


def test_multiple_display_math_with_text_between(convert):
    out = convert("x \\[a\\] y \\[b\\] z\n")
    got = [l.strip() for l in lines(out) if l.strip()]
    assert got == ["x", "$$", "a", "$$", "y", "$$", "b", "$$", "z"]


def test_inline_math_preserved(convert):
    out = convert("Let $x_1 + \\alpha$ be given.\n")
    assert out.strip() == "Let $x_1 + \\alpha$ be given."


# ---- sections and formatting ----

def test_sections(convert):
    out = convert(
        "\\section{Alpha}\n\n\\subsection{Beta}\n\n\\subsubsection{Gamma}\n"
    )
    assert lines(out) == ["## Alpha", "", "### Beta", "", "#### Gamma"]


def test_emph_and_textbf(convert):
    out = convert("This is \\emph{very} \\textbf{bold} text.\n")
    assert out.strip() == "This is _very_ **bold** text."


def test_multiple_formatting_on_line(convert):
    out = convert("\\textbf{a} and \\textbf{b}, \\emph{c} \\emph{d}\n")
    assert out.strip() == "**a** and **b**, _c_ _d_"


def test_formatting_with_spaces_in_argument(convert):
    out = convert("\\section{Two Words Here}\n\\emph{some words}\n")
    assert lines(out) == ["## Two Words Here", "_some words_"]


# ---- command deletion ----

def test_vspace_removed_without_whitespace_cleanup(convert):
    out = convert("foo \\vspace{1em} bar\n")
    assert out.strip() == "foo  bar"


def test_skip_commands_removed_without_whitespace_cleanup(convert):
    out = convert("a \\medskip b \\smallskip c \\bigskip d\n")
    assert out.strip() == "a  b  c  d"


def test_skip_on_own_line_leaves_blank_line(convert):
    out = convert("Para one\n\\bigskip\nPara two\n")
    assert out.strip() == "Para one\n\nPara two"


def test_vspace_between_words_no_spaces(convert):
    out = convert("x\\vspace{2cm}y\n")
    assert out.strip() == "xy"


# ---- blank line normalization ----

def test_three_plus_newlines_collapsed(convert):
    out = convert("A\n\n\n\n\nB\n")
    assert out.strip() == "A\n\nB"


def test_two_newlines_kept(convert):
    out = convert("A\n\nB\nC\n")
    assert out.strip() == "A\n\nB\nC"


def test_whitespace_only_lines_collapse_after_stripping(convert):
    out = convert("A\n   \n\t\n  \nB\n")
    assert out.strip() == "A\n\nB"


def test_collapse_after_deletions_and_comments(convert):
    out = convert("A\n\n\\medskip\n% c\n\nB\n")
    assert out.strip() == "A\n\nB"


def test_no_triple_newlines_anywhere(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n\n\n"
        "\\section{S}\n\n\n\n"
        "Text \\[z\\] more\n\n\n"
        "\\vspace{3pt}\n\n\n"
        "End\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert "\n\n\n" not in out
    assert "## S" in out and "End" in out
