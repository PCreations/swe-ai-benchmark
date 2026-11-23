"""QA round 1 regressions.

The QA failures all concern exact output around the document body and
comment removal.  The specification lists a fixed pipeline (comment removal,
body selection, line stripping, conversions, blank-line normalization) and
nothing else: it never says to trim leading/trailing blank lines of the body
or to append a trailing newline.  These tests therefore check the exact
output produced by that pipeline.
"""


# ---------- document body extraction ----------

def test_document_body_extraction_exact(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Hello\n"
        "\\end{document}\n"
    )
    # Text strictly between the markers is "\nHello\n".
    assert convert(src) == "\nHello\n"


def test_document_body_on_same_line_as_markers(convert):
    src = "\\begin{document}Hello\\end{document}"
    assert convert(src) == "Hello"


# ---------- blank normalization edges ----------

def test_leading_and_trailing_blank_runs_collapsed_not_removed(convert):
    assert convert("\n\n\n\nA\n\n\n\n") == "\n\nA\n\n"


def test_exactly_two_newlines_at_edges_kept(convert):
    assert convert("\n\nA\n\n") == "\n\nA\n\n"


def test_no_trailing_newline_added(convert):
    assert convert("A\nB") == "A\nB"


# ---------- comment on begin document line ----------

def test_comment_on_begin_document_line(convert):
    src = (
        "\\begin{document} % start of body\n"
        "Body\n"
        "\\end{document}\n"
    )
    # After comment removal and line stripping the body is "\nBody\n".
    assert convert(src) == "\nBody\n"


# ---------- commented begin document ----------

def test_commented_begin_document_exact(convert):
    src = (
        "% \\begin{document}\n"
        "Preamble\n"
        "\\begin{document}\n"
        "Real\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nReal\n"


def test_only_commented_begin_document_keeps_everything(convert):
    src = "% \\begin{document}\nAll text\n"
    # No real \begin{document}: entire (comment-stripped) input is the body.
    assert convert(src) == "\nAll text\n"


# ---------- commented end document ----------

def test_commented_end_document_exact(convert):
    src = (
        "\\begin{document}\n"
        "First\n"
        "% \\end{document}\n"
        "Second\n"
        "\\end{document}\n"
        "After\n"
    )
    assert convert(src) == "\nFirst\n\nSecond\n"


# ---------- comments and escaped percent ----------

def test_comments_and_escaped_percent_exact(convert):
    src = "Rate 50\\% off % hidden\n% full line\nEnd 10\\%"
    assert convert(src) == "Rate 50\\% off\n\nEnd 10\\%"


def test_escaped_percent_only_line_kept(convert):
    assert convert("\\%\n") == "\\%\n"


# ---------- display math inside document body ----------

def test_display_math_inside_document_body(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\[x + y\\]\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\n$$\nx + y\n$$\n"


def test_display_math_with_text_inside_document_body(convert):
    src = (
        "\\begin{document}\n"
        "Before \\[a\\] after\n"
        "\\end{document}\n"
    )
    assert convert(src) == "\nBefore\n$$\na\n$$\nafter\n"


# ---------- indented full line comment ----------

def test_indented_full_line_comment(convert):
    src = "    % indented comment\nText\n"
    assert convert(src) == "\nText\n"


def test_indented_full_line_comment_between_lines(convert):
    src = "A\n\t  % indented comment\nB\n"
    assert convert(src) == "A\n\nB\n"
