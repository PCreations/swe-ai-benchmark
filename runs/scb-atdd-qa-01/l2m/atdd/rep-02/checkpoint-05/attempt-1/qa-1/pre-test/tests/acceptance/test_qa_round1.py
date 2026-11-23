"""QA round 1: exact-output scenarios.

The spec says to keep *only the text between* \\begin{document} and
\\end{document}, that comment removal deletes only from '%' to end-of-line
(the line itself stays), and that blank-line normalization only collapses
runs of 3+ newlines to exactly two. Nothing in the spec allows trimming
leading/trailing blank lines of the output, so the output must match exactly.
"""


# ---- document body extraction ----

def test_document_body_extraction_exact(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Hello\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nHello\n"


def test_document_body_extraction_multiple_lines_exact(convert):
    src = (
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "  First line\n"
        "\n"
        "Second line  \n"
        "\\end{document}\n"
        "trailing junk\n"
    )
    assert convert(src) == "\nFirst line\n\nSecond line\n"


# ---- blank normalization edges ----

def test_leading_blank_run_collapsed_to_two(convert):
    assert convert("\n\n\n\nA\n") == "\n\nA\n"


def test_leading_two_newlines_kept(convert):
    assert convert("\n\nA\n") == "\n\nA\n"


def test_trailing_blank_run_collapsed_to_two(convert):
    assert convert("A\n\n\n\n\n") == "A\n\n"


def test_trailing_two_newlines_kept(convert):
    assert convert("A\n\n") == "A\n\n"


# ---- comment on begin document line ----

def test_comment_on_begin_document_line(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document} % start body\n"
        "Hello\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nHello\n"


# ---- commented begin document ----

def test_commented_begin_document_exact(convert):
    src = "% \\begin{document}\nText\n"
    # No real \begin{document}: whole input is body; comment line stays empty.
    assert convert(src) == "\nText\n"


def test_commented_begin_before_real_begin_exact(convert):
    src = (
        "% \\begin{document}\n"
        "Preamble\n"
        "\\begin{document}\n"
        "Body\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nBody\n"


# ---- commented end document ----

def test_commented_end_document_exact(convert):
    src = (
        "\\begin{document}\n"
        "One\n"
        "% \\end{document}\n"
        "Two\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nOne\n\nTwo\n"


# ---- comments and escaped percent ----

def test_comments_and_escaped_percent_exact(convert):
    src = (
        "% leading comment\n"
        "Rate is 50\\% here % trailing comment\n"
        "Plain\n"
    )
    assert convert(src) == "\nRate is 50\\% here\nPlain\n"


# ---- display math inside document body ----

def test_display_math_inside_document_body(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Intro \\[x^2\\] outro\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nIntro\n$$\nx^2\n$$\noutro\n"


def test_display_math_alone_inside_document_body(convert):
    src = (
        "\\begin{document}\n"
        "\\[a+b\\]\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\n$$\na+b\n$$\n"


# ---- indented full line comment ----

def test_indented_full_line_comment(convert):
    src = "    % indented comment\nText\n"
    assert convert(src) == "\nText\n"
