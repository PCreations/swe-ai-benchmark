"""Acceptance tests: exercice blocks, theorem titles, --simple-enumerate."""

import pytest

from conftest import content_lines, run_l2m


def run(tmp_path, source, *flags):
    src = tmp_path / "doc.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out, *flags], cwd=tmp_path)
    return proc, out


def convert_mode(tmp_path, source, *flags):
    proc, out = run(tmp_path, source, *flags)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def header_lines(text, prefix):
    return [ln for ln in text.splitlines() if ln.startswith(prefix)]


# ------------------------------------------------------------ exercice plain


def test_exercice_plain_basic(tmp_path):
    src = "\\begin{exercice}\nSolve it.\n\\end{exercice}\n"
    text = convert_mode(tmp_path, src)
    lines = text.strip("\n").splitlines()
    assert lines == ["**Exercice 1:**", "", "Solve it."]


def test_exercice_plain_sequential_numbering(tmp_path):
    src = (
        "\\begin{exercice}\nA\n\\end{exercice}\n\n"
        "Between.\n\n"
        "\\begin{exercice}\nB\n\\end{exercice}\n\n"
        "\\begin{exercice}\nC\n\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src)
    assert content_lines(text) == [
        "**Exercice 1:**", "A", "Between.", "**Exercice 2:**", "B",
        "**Exercice 3:**", "C",
    ]


def test_exercice_plain_title(tmp_path):
    src = "\\begin{exercice}[Fractions]\nBody\n\\end{exercice}\n"
    lines = content_lines(convert_mode(tmp_path, src))
    assert len(lines) == 2
    head = lines[0]
    assert head.startswith("**Exercice 1:") and head.endswith("**")
    assert "Fractions" in head
    assert "points" not in head
    assert "[" not in head
    assert lines[1] == "Body"


def test_exercice_plain_title_and_points(tmp_path):
    src = "\\begin{exercice}[Fractions][4]\nBody\n\\end{exercice}\n"
    lines = content_lines(convert_mode(tmp_path, src))
    head = lines[0]
    assert head.startswith("**Exercice 1:")
    assert head.endswith(" /4 points**")
    assert head.index("Fractions") < head.index("/4 points")
    assert lines[1:] == ["Body"]


def test_exercice_plain_points_only(tmp_path):
    src = "\\begin{exercice}[][3]\nBody\n\\end{exercice}\n"
    lines = content_lines(convert_mode(tmp_path, src))
    head = lines[0]
    assert head.startswith("**Exercice 1:")
    assert head.endswith(" /3 points**")
    assert "[" not in head
    assert lines[1:] == ["Body"]


def test_exercice_plain_empty_brackets_ignored(tmp_path):
    src = "\\begin{exercice}[][]\nBody\n\\end{exercice}\n"
    lines = content_lines(convert_mode(tmp_path, src))
    assert lines == ["**Exercice 1:**", "Body"]


def test_exercice_plain_blank_line_after_heading(tmp_path):
    src = "Intro.\n\n\\begin{exercice}[T]\nBody line\n\\end{exercice}\n"
    lines = convert_mode(tmp_path, src).splitlines()
    i = [k for k, ln in enumerate(lines) if ln.startswith("**Exercice 1:")][0]
    assert lines[i + 1] == ""
    assert lines[i + 2] == "Body line"


# ------------------------------------------------------------ exercice modes


def test_exercice_docusaurus_basic(tmp_path):
    src = "\\begin{exercice}\nSolve it.\n\\end{exercice}\n"
    lines = convert_mode(tmp_path, src, "--docusaurus").strip("\n").splitlines()
    assert lines[0].startswith(":::info Exercice 1:")
    assert lines[1:] == ["", "Solve it.", "", ":::"]


def test_exercice_mkdocs_basic(tmp_path):
    src = "\\begin{exercice}\nSolve it.\n\\end{exercice}\n"
    lines = convert_mode(tmp_path, src, "--mkdocs").strip("\n").splitlines()
    assert lines[0].startswith('!!!info "Exercice 1:')
    assert lines[0].endswith('"')
    assert lines[1:] == ["", "    Solve it."]


@pytest.mark.parametrize("flag,prefix", [
    ("--docusaurus", ":::info "), ("--mkdocs", '!!!info "'),
])
def test_exercice_modes_numbering_and_metadata(tmp_path, flag, prefix):
    src = (
        "\\begin{exercice}[Alpha][5]\nA\n\\end{exercice}\n\n"
        "\\begin{exercice}[Beta]\nB\n\\end{exercice}\n\n"
        "\\begin{exercice}\nC\n\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src, flag)
    heads = header_lines(text, prefix)
    assert len(heads) == 3
    assert heads[0].startswith(prefix + "Exercice 1:")
    assert "Alpha" in heads[0] and "/5 points" in heads[0]
    assert heads[0].index("Alpha") < heads[0].index("/5 points")
    assert heads[1].startswith(prefix + "Exercice 2:")
    assert "Beta" in heads[1] and "points" not in heads[1]
    assert heads[2].startswith(prefix + "Exercice 3:")
    assert "points" not in heads[2]
    assert "[" not in text


def test_exercice_body_conversions_docusaurus(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "Compute \\textbf{this} with \\np{1000}.\n"
        "\\includegraphics{fig.png}\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src, "--docusaurus")
    lines = content_lines(text)
    assert lines[0].startswith(":::info Exercice 1:")
    assert lines[1:] == [
        "Compute **this** with 1000.",
        "![image](fig.png)",
        "**1.** One",
        "**2.** Two",
        ":::",
    ]


def test_exercice_enumerate_mkdocs_inside_body(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src, "--mkdocs")
    lines = text.strip("\n").splitlines()
    assert lines[0].startswith('!!!info "Exercice 1:')
    assert [ln for ln in lines[1:] if ln.strip()] == [
        "    **1.** One", "    **2.** Two",
    ]


def test_exercice_nested_solution_docusaurus(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "Question.\n"
        "\\begin{solution}\n"
        "Answer.\n"
        "\\end{solution}\n"
        "\\end{exercice}\n"
    )
    lines = content_lines(convert_mode(tmp_path, src, "--docusaurus"))
    assert lines[0].startswith(":::info Exercice 1:")
    assert lines[1] == "Question."
    assert lines[2].startswith(":::tip Solution")
    assert lines[3:] == ["Answer.", ":::", ":::"]


def test_exercice_plain_with_lists(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\end{enumerate}\n"
        "\\end{exercice}\n"
    )
    assert content_lines(convert_mode(tmp_path, src)) == [
        "**Exercice 1:**", "**1.** One",
    ]


# ------------------------------------------------------------ malformed / errors


def test_exercice_malformed_metadata_kept_raw(tmp_path):
    src = (
        "Before.\n"
        "\\begin{exercice}[Unclosed\n"
        "Some \\textbf{bold} text.\n"
        "\\end{exercice}\n"
        "After \\textbf{x}.\n"
    )
    text = convert_mode(tmp_path, src, "--docusaurus")
    assert content_lines(text) == [
        "Before.",
        "\\begin{exercice}[Unclosed",
        "Some \\textbf{bold} text.",
        "\\end{exercice}",
        "After **x**.",
    ]


def test_exercice_malformed_then_valid_exercice(tmp_path):
    src = (
        "\\begin{exercice}[Bad\n"
        "X\n"
        "\\end{exercice}\n"
        "\\begin{exercice}\n"
        "Y\n"
        "\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src)
    lines = content_lines(text)
    assert "\\begin{exercice}[Bad" in lines
    assert lines[:3] == ["\\begin{exercice}[Bad", "X", "\\end{exercice}"]
    assert len(lines) == 5
    assert lines[3].startswith("**Exercice ") and lines[3].endswith(":**")
    assert lines[4] == "Y"


@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_exercice_too_many_metadata_fields(tmp_path, flags):
    src = "\\begin{exercice}[A][2][extra]\nBody\n\\end{exercice}\n"
    proc, out = run(tmp_path, src, *flags)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: too many exercice metadata fields"]


# ------------------------------------------------------------ theorem titles


@pytest.mark.parametrize("env,typ,label", [
    ("theoreme", "tip", "Theoreme"),
    ("definition", "tip", "Definition"),
    ("remarque", "note", "Remarque"),
    ("methode", "warning", "Methode"),
])
def test_theorem_title_docusaurus(tmp_path, env, typ, label):
    src = "\\begin{%s}[Pythagore]\nBody.\n\\end{%s}\n" % (env, env)
    lines = convert_mode(tmp_path, src, "--docusaurus").strip("\n").splitlines()
    assert lines[0].startswith(":::%s %s: Pythagore" % (typ, label))
    assert lines[1:] == ["", "Body.", "", ":::"]


def test_theorem_title_mkdocs(tmp_path):
    src = "\\begin{theoreme}[Pythagore]\nBody.\n\\end{theoreme}\n"
    lines = convert_mode(tmp_path, src, "--mkdocs").strip("\n").splitlines()
    assert lines[0].startswith('!!!tip "Theoreme: Pythagore')
    assert lines[1:] == ["", "    Body."]


def test_theorem_title_with_spaces_and_math(tmp_path):
    src = "\\begin{propriete}[Somme des $n$ premiers]\nBody.\n\\end{propriete}\n"
    lines = content_lines(convert_mode(tmp_path, src, "--docusaurus"))
    assert lines[0].startswith(":::tip Propriete: Somme des $n$ premiers")
    assert lines[1:] == ["Body.", ":::"]


def test_theorem_title_plain_mode_only_content(tmp_path):
    src = "Intro.\n\\begin{theoreme}[Pythagore]\nBody.\n\\end{theoreme}\n"
    lines = content_lines(convert_mode(tmp_path, src))
    assert lines == ["Intro.", "Body."]


def test_theorem_without_title_unchanged(tmp_path):
    src = "\\begin{theoreme}\nBody.\n\\end{theoreme}\n"
    lines = convert_mode(tmp_path, src, "--docusaurus").strip("\n").splitlines()
    assert lines == [":::tip Theoreme:", "", "Body.", "", ":::"]


@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_theorem_malformed_title_error(tmp_path, flags):
    src = "\\begin{theoreme}[Pythagore\nBody.\n\\end{theoreme}\n"
    proc, out = run(tmp_path, src, *flags)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed environment title"]


# ------------------------------------------------------------ simple enumerate


def test_simple_enumerate_top_level(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\item Second\n"
        "\\item Third\n"
        "\\end{enumerate}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    assert text.strip("\n").splitlines() == [
        "1.  First", "", "2.  Second", "", "3.  Third",
    ]


def test_simple_enumerate_start_option(tmp_path):
    src = (
        "\\begin{enumerate}[start=4]\n"
        "\\item Four\n"
        "\\item Five\n"
        "\\end{enumerate}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    assert content_lines(text) == ["4.  Four", "5.  Five"]


def test_simple_enumerate_flag_position_and_default_output(tmp_path):
    (tmp_path / "notes.tex").write_text(
        "\\begin{enumerate}\n\\item A\n\\end{enumerate}\n", encoding="utf-8")
    proc = run_l2m(["--simple-enumerate", "notes.tex"], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert content_lines((tmp_path / "notes.md").read_text(encoding="utf-8")) == [
        "1.  A"]


def test_simple_enumerate_nested(tmp_path):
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
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    raw = [ln for ln in text.splitlines() if ln.strip()]
    assert [ln.strip() for ln in raw] == [
        "1.  P1", "1.  x", "2.  y", "2.  P2", "1.  z",
    ]
    # parents are not indented, children are
    assert raw[0] == "1.  P1" and raw[3] == "2.  P2"
    for k in (1, 2, 4):
        assert raw[k][0] in " \t", raw[k]
    assert "**" not in text


def test_simple_enumerate_nested_blank_line_separation(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item P1\n"
        "\\begin{enumerate}\n"
        "\\item x\n"
        "\\item y\n"
        "\\end{enumerate}\n"
        "\\item P2\n"
        "\\end{enumerate}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    lines = text.strip("\n").splitlines()
    stripped = [ln.strip() for ln in lines]
    assert stripped == ["1.  P1", "", "1.  x", "", "2.  y", "", "2.  P2"]


def test_simple_enumerate_inside_itemize_standalone(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\item Other\n"
        "\\end{itemize}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    assert content_lines(text) == ["-   Bullet", "1.  One", "2.  Two", "-   Other"]
    lines = text.splitlines()
    i = lines.index("1.  One")
    assert lines[i:i + 3] == ["1.  One", "", "2.  Two"]


def test_simple_enumerate_itemize_inside_enumerate(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\begin{itemize}\n"
        "\\item a\n"
        "\\item b\n"
        "\\end{itemize}\n"
        "\\item Second\n"
        "\\end{enumerate}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    assert content_lines(text) == ["1.  First", "-   a", "-   b", "2.  Second"]
    lines = text.splitlines()
    i = lines.index("-   b")
    assert lines[i + 1] == "2.  Second"


def test_simple_enumerate_too_deep_still_errors(tmp_path):
    src = (
        "\\begin{enumerate}\n\\item A\n"
        "\\begin{enumerate}\n\\item B\n"
        "\\begin{enumerate}\n\\item C\n"
        "\\end{enumerate}\n\\end{enumerate}\n\\end{enumerate}\n"
    )
    proc, _ = run(tmp_path, src, "--simple-enumerate")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == [
        "Error: enumerate nesting deeper than one level"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_simple_enumerate_combined_with_mode(tmp_path, flag):
    src = (
        "\\begin{exercice}[Lists]\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate", flag)
    lines = content_lines(text)
    assert "Exercice 1:" in lines[0] and "Lists" in lines[0]
    assert "1.  One" in lines and "2.  Two" in lines
    assert "**1.** One" not in text


def test_simple_enumerate_inside_exercice_plain(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "\\begin{enumerate}[start=2]\n"
        "\\item Two\n"
        "\\item Three\n"
        "\\end{enumerate}\n"
        "\\end{exercice}\n"
    )
    text = convert_mode(tmp_path, src, "--simple-enumerate")
    assert text.strip("\n").splitlines() == [
        "**Exercice 1:**", "", "2.  Two", "", "3.  Three",
    ]


def test_without_simple_flag_bold_labels_kept(tmp_path):
    src = "\\begin{enumerate}\n\\item A\n\\end{enumerate}\n"
    assert content_lines(convert_mode(tmp_path, src)) == ["**1.** A"]
