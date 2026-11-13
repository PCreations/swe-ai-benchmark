def lines(text):
    return text.strip("\n").split("\n")


# ---- comments ----

def test_comment_removed_and_escaped_percent_kept(convert):
    out = convert("Progress 50\\% done % secret note\n")
    assert out.strip() == "Progress 50\\% done"


def test_full_line_comment_removed(convert):
    out = convert("Alpha\n% whole line comment\nBeta\n")
    assert "comment" not in out
    assert "Alpha" in out and "Beta" in out


def test_only_first_unescaped_percent_starts_comment(convert):
    out = convert("a \\% b % c \\% d % e\n")
    assert out.strip() == "a \\% b"


# ---- document selection ----

def test_body_selection(convert):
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


def test_no_document_env_uses_whole_input(convert):
    out = convert("First line\nSecond line\n")
    assert lines(out.strip()) == ["First line", "Second line"]


def test_comments_removed_before_document_detection(convert):
    src = (
        "Preamble stuff\n"
        "% \\begin{document}\n"
        "Hidden preamble\n"
        "\\begin{document}\n"
        "Real body\n"
        "% \\end{document}\n"
        "Still body\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert "Preamble" not in out
    assert "Hidden" not in out
    assert "Real body" in out
    assert "Still body" in out


# ---- line stripping ----

def test_line_stripping_preserves_interior_spacing(convert):
    out = convert("   \t lead  and   interior   spaces \t  \n\tnext\n")
    assert lines(out.strip()) == ["lead  and   interior   spaces", "next"]


def test_indented_section_converted(convert):
    out = convert("    \\section{Indented}\n")
    assert out.strip() == "## Indented"


# ---- sections & inline ----

def test_section_commands(convert):
    src = "\\section{One}\n\n\\subsection{Two}\n\n\\subsubsection{Three}\n"
    out = convert(src)
    assert lines(out.strip()) == ["## One", "", "### Two", "", "#### Three"]


def test_emph_and_textbf(convert):
    out = convert("This is \\emph{important} and \\textbf{bold} text.\n")
    assert out.strip() == "This is _important_ and **bold** text."


def test_multiple_inline_on_one_line(convert):
    out = convert("\\textbf{a} \\textbf{b} \\emph{c} \\emph{d}\n")
    assert out.strip() == "**a** **b** _c_ _d_"


def test_inline_math_preserved(convert):
    out = convert("Euler: $e^{i\\pi} + 1 = 0$ indeed.\n")
    assert out.strip() == "Euler: $e^{i\\pi} + 1 = 0$ indeed."


# ---- display math ----

def test_display_math_multiline(convert):
    out = convert("Before\n\\[\nx^2 + y^2 = z^2\n\\]\nAfter\n")
    got = [l.strip() for l in lines(out.strip()) if l.strip()]
    assert got == ["Before", "$$", "x^2 + y^2 = z^2", "$$", "After"]


def test_display_math_single_line_alone(convert):
    out = convert("\\[ a+b \\]\n")
    got = [l.strip() for l in lines(out.strip()) if l.strip()]
    assert got == ["$$", "a+b", "$$"]


def test_display_math_with_surrounding_text(convert):
    out = convert("We have \\[ E = mc^2 \\] which is famous.\n")
    raw = lines(out.strip())
    assert "$$" in raw
    assert raw.count("$$") == 2
    got = [l.strip() for l in raw if l.strip()]
    assert got == ["We have", "$$", "E = mc^2", "$$", "which is famous."]


def test_multiple_display_math_on_one_line(convert):
    out = convert("A \\[x\\] B \\[y\\] C\n")
    raw = lines(out.strip())
    assert raw.count("$$") == 4
    got = [l.strip() for l in raw if l.strip()]
    assert got == ["A", "$$", "x", "$$", "B", "$$", "y", "$$", "C"]


def test_display_delimiters_on_own_lines(convert):
    out = convert("\\[x=1\\]\n")
    for l in lines(out):
        if "$$" in l:
            assert l == "$$"


# ---- command deletion ----

def test_skip_commands_deleted_without_whitespace_cleanup(convert):
    out = convert("foo \\medskip bar\n")
    assert out.strip() == "foo  bar"


def test_vspace_deleted_without_whitespace_cleanup(convert):
    out = convert("left \\vspace{2em} right\n")
    assert out.strip() == "left  right"


def test_all_skip_commands_deleted(convert):
    out = convert("A\\smallskip B\\bigskip C\\medskip D\\vspace{1cm}E\n")
    assert out.strip() == "A B C DE"


def test_deleted_command_line_leaves_blank_line(convert):
    out = convert("Para one\n\\medskip\nPara two\n")
    assert out.strip() == "Para one\n\nPara two"


# ---- blank line normalization ----

def test_collapse_three_or_more_newlines(convert):
    out = convert("A\n\n\n\n\nB\n")
    assert out.strip() == "A\n\nB"


def test_double_newline_kept(convert):
    out = convert("A\n\nB\nC\n")
    assert out.strip() == "A\n\nB\nC"


def test_whitespace_only_lines_collapse_after_stripping(convert):
    out = convert("A\n   \n\t\n  \nB\n")
    assert out.strip() == "A\n\nB"


def test_normalization_after_command_deletion(convert):
    out = convert("A\n\n\\bigskip\n\\vspace{3pt}\n\nB\n")
    assert out.strip() == "A\n\nB"


def test_normalization_after_comment_removal(convert):
    out = convert("A\n\n% c1\n% c2\n\nB\n")
    assert out.strip() == "A\n\nB"


# ---- integrated ----

def test_full_document(convert):
    src = (
        "\\documentclass{article}\n"
        "% preamble comment\n"
        "\\title{Ignored}\n"
        "\\begin{document}\n"
        "  \\section{Introduction}  % intro\n"
        "\n"
        "  This is \\emph{very} \\textbf{important}: 100\\% sure.\n"
        "\\bigskip\n"
        "\n"
        "\n"
        "\\subsection{Math}\n"
        "Inline $a+b$ here.\n"
        "\\[\n"
        "  \\int_0^1 x\\,dx\n"
        "\\]\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert "Ignored" not in out
    assert "comment" not in out and "intro" not in out
    assert "\n\n\n" not in out
    raw = lines(out.strip())
    assert raw[0] == "## Introduction"
    assert "This is _very_ **important**: 100\\% sure." in raw
    assert "### Math" in raw
    assert "Inline $a+b$ here." in raw
    i = raw.index("\\int_0^1 x\\,dx")
    assert raw[i - 1] == "$$" and raw[i + 1] == "$$"
