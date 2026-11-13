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


# ---------- CLI ----------

def test_default_output_name_in_cwd(tmp_path):
    (tmp_path / "doc.tex").write_text("hello\n", encoding="utf-8")
    res = run(tmp_path, "doc.tex")
    assert res.returncode == 0
    assert core((tmp_path / "doc.md").read_text(encoding="utf-8")) == "hello"


def test_default_output_replaces_only_final_extension(tmp_path):
    (tmp_path / "my.notes.tex").write_text("x\n", encoding="utf-8")
    res = run(tmp_path, "my.notes.tex")
    assert res.returncode == 0
    assert (tmp_path / "my.notes.md").exists()
    assert not (tmp_path / "my.md").exists()


def test_default_output_written_to_cwd_not_input_dir(tmp_path):
    sub = tmp_path / "src"
    sub.mkdir()
    (sub / "a.tex").write_text("content\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    res = run(work, str(sub / "a.tex"))
    assert res.returncode == 0
    assert core((work / "a.md").read_text(encoding="utf-8")) == "content"
    assert not (sub / "a.md").exists()


def test_output_option_creates_parent_dirs(tmp_path):
    (tmp_path / "a.tex").write_text("body\n", encoding="utf-8")
    res = run(tmp_path, "a.tex", "-o", "out/deep/result.txt")
    assert res.returncode == 0
    out = tmp_path / "out" / "deep" / "result.txt"
    assert core(out.read_text(encoding="utf-8")) == "body"
    assert not (tmp_path / "a.md").exists()


def test_missing_input_error(tmp_path):
    res = run(tmp_path, "missing.tex")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cannot read 'missing.tex'"]


def test_missing_input_error_uses_path_as_given(tmp_path):
    res = run(tmp_path, "./nodir/../x.tex")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cannot read './nodir/../x.tex'"]


# ---------- comments ----------

def test_comment_removed(tmp_path):
    out = convert(tmp_path, "keep this% drop this\nnext line\n")
    assert core(out) == "keep this\nnext line"
    assert "drop" not in out


def test_full_line_comment_removed(tmp_path):
    out = convert(tmp_path, "a\n% whole line comment\nb\n")
    assert "whole line" not in out
    assert nonblank(out) == ["a", "b"]


def test_escaped_percent_not_comment(tmp_path):
    out = convert(tmp_path, "50\\% done % hidden\n")
    assert "done" in out
    assert "hidden" not in out


def test_comment_hides_begin_document(tmp_path):
    src = (
        "\\documentclass{article}\n"
        "% \\begin{document} fake\n"
        "preamble stuff\n"
        "\\begin{document}\n"
        "real body\n"
        "\\end{document}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["real body"]


# ---------- body selection ----------

def test_preamble_and_postamble_dropped(tmp_path):
    src = (
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\begin{document}\n"
        "Inside text.\n"
        "\\end{document}\n"
        "after end\n"
    )
    out = convert(tmp_path, src)
    assert core(out) == "Inside text."


def test_no_document_env_uses_whole_input(tmp_path):
    out = convert(tmp_path, "first\nsecond\n")
    assert core(out) == "first\nsecond"


# ---------- line stripping ----------

def test_line_stripping_preserves_interior(tmp_path):
    out = convert(tmp_path, "   hello   world \t\n\t  next\n")
    assert core(out) == "hello   world\nnext"


def test_indented_section_converted(tmp_path):
    out = convert(tmp_path, "    \\section{Intro}\n")
    assert core(out) == "## Intro"


# ---------- display math ----------

def test_display_math_multiline(tmp_path):
    out = convert(tmp_path, "\\[\nx + y = z\n\\]\n")
    assert nonblank(out) == ["$$", "x + y = z", "$$"]


def test_display_math_single_line(tmp_path):
    out = convert(tmp_path, "\\[a^2 + b^2\\]\n")
    assert nonblank(out) == ["$$", "a^2 + b^2", "$$"]


def test_display_math_with_surrounding_text(tmp_path):
    out = convert(tmp_path, "Before \\[E = mc^2\\] after\n")
    assert nonblank(out) == ["Before", "$$", "E = mc^2", "$$", "after"]


def test_multiple_display_math_same_line(tmp_path):
    out = convert(tmp_path, "\\[a\\] and \\[b\\]\n")
    assert nonblank(out) == ["$$", "a", "$$", "and", "$$", "b", "$$"]


def test_inline_math_preserved(tmp_path):
    out = convert(tmp_path, "Let $x^2 + 1$ be given.\n")
    assert core(out) == "Let $x^2 + 1$ be given."


# ---------- sections & formatting ----------

@pytest.mark.parametrize(
    "src,expected",
    [
        ("\\section{Title One}", "## Title One"),
        ("\\subsection{Sub Title}", "### Sub Title"),
        ("\\subsubsection{Deep}", "#### Deep"),
    ],
)
def test_sections(tmp_path, src, expected):
    assert core(convert(tmp_path, src + "\n")) == expected


def test_emph_and_textbf(tmp_path):
    out = convert(tmp_path, "An \\emph{important} and \\textbf{bold} word.\n")
    assert core(out) == "An _important_ and **bold** word."


def test_multiple_formatting_same_line(tmp_path):
    out = convert(tmp_path, "\\textbf{a} \\textbf{b} \\emph{c} \\emph{d}\n")
    assert core(out) == "**a** **b** _c_ _d_"


# ---------- command deletion ----------

def test_skip_commands_removed_without_whitespace_cleanup(tmp_path):
    out = convert(tmp_path, "A \\medskip B\nC \\smallskip D\nE \\bigskip F\n")
    assert core(out) == "A  B\nC  D\nE  F"


def test_vspace_removed(tmp_path):
    out = convert(tmp_path, "X \\vspace{2em} Y\n")
    assert core(out) == "X  Y"


# ---------- blank line normalization ----------

def test_collapse_many_blank_lines(tmp_path):
    out = convert(tmp_path, "a\n\n\n\n\nb\n")
    assert core(out) == "a\n\nb"


def test_double_newline_kept(tmp_path):
    out = convert(tmp_path, "a\n\nb\n")
    assert core(out) == "a\n\nb"


def test_whitespace_only_lines_collapse(tmp_path):
    out = convert(tmp_path, "a\n   \n\t\n  \nb\n")
    assert core(out) == "a\n\nb"


def test_collapse_after_command_deletion(tmp_path):
    out = convert(tmp_path, "a\n\n\\bigskip\n\\vspace{1cm}\n\nb\n")
    assert core(out) == "a\n\nb"


def test_collapse_after_comment_lines(tmp_path):
    out = convert(tmp_path, "a\n\n% c1\n% c2\n\nb\n")
    assert core(out) == "a\n\nb"


def test_no_triple_newlines_anywhere(tmp_path):
    src = (
        "\\begin{document}\n\n\n"
        "\\section{S}\n\n\n\n"
        "text \\[m\\] more\n\n\n\n"
        "\\medskip\n\n\n"
        "\\end{document}\n"
    )
    out = convert(tmp_path, src)
    assert "\n\n\n" not in out
    assert nonblank(out) == ["## S", "text", "$$", "m", "$$", "more"]
