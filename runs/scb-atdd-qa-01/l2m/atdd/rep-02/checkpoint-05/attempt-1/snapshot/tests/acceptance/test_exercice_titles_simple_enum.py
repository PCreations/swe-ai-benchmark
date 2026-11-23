"""Acceptance tests: exercice blocks, theorem titles, --simple-enumerate."""

import pytest

from conftest import run_l2m

MODES = {"plain": [], "docusaurus": ["--docusaurus"], "mkdocs": ["--mkdocs"]}


def run_mode(tmp_path, source, args):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([str(src), "-o", str(out), *args], tmp_path)
    return proc, out


def conv(tmp_path, source, args=()):
    proc, out = run_mode(tmp_path, source, list(args))
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def nonblank(text):
    return [l for l in text.split("\n") if l.strip()]


def ex(body="Body text", meta=""):
    return f"\\begin{{exercice}}{meta}\n{body}\n\\end{{exercice}}\n"


# ------------------------------------------------------------ exercice basic


def test_exercice_plain_basic(tmp_path):
    out = conv(tmp_path, ex())
    assert out.strip() == "**Exercice 1:**\n\nBody text"


def test_exercice_docusaurus_basic(tmp_path):
    out = conv(tmp_path, ex(), ["--docusaurus"])
    assert out.strip() == ":::info Exercice 1:\n\nBody text\n\n:::"


def test_exercice_mkdocs_basic(tmp_path):
    out = conv(tmp_path, ex(), ["--mkdocs"])
    assert out.rstrip() == '!!!info "Exercice 1:"\n\n    Body text'


def test_exercice_numbering_sequential_plain(tmp_path):
    src = ex("First") + "\nBetween\n\n" + ex("Second") + ex("Third")
    out = conv(tmp_path, src)
    assert nonblank(out) == [
        "**Exercice 1:**", "First", "Between",
        "**Exercice 2:**", "Second", "**Exercice 3:**", "Third",
    ]


def test_exercice_numbering_sequential_mkdocs(tmp_path):
    out = conv(tmp_path, ex("A") + "\n" + ex("B"), ["--mkdocs"])
    assert nonblank(out) == [
        '!!!info "Exercice 1:"', "    A", '!!!info "Exercice 2:"', "    B",
    ]


def test_exercice_numbering_sequential_docusaurus(tmp_path):
    out = conv(tmp_path, ex("A") + "\n" + ex("B"), ["--docusaurus"])
    assert nonblank(out) == [
        ":::info Exercice 1:", "A", ":::", ":::info Exercice 2:", "B", ":::",
    ]


def test_exercice_inside_document_body(tmp_path):
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        + ex("Do it")
        + "\\end{document}\n"
    )
    out = conv(tmp_path, src)
    assert out.strip() == "**Exercice 1:**\n\nDo it"


# ------------------------------------------------------------ exercice metadata


def test_exercice_title_plain(tmp_path):
    out = conv(tmp_path, ex(meta="[Fractions]"))
    assert out.strip() == "**Exercice 1: Fractions**\n\nBody text"


def test_exercice_title_and_points_plain(tmp_path):
    out = conv(tmp_path, ex(meta="[Fractions][5]"))
    assert out.strip() == "**Exercice 1: Fractions /5 points**\n\nBody text"


def test_exercice_points_only_plain(tmp_path):
    out = conv(tmp_path, ex(meta="[][3]"))
    lines = out.strip().split("\n")
    assert lines[0].startswith("**Exercice 1:")
    assert lines[0].endswith(" /3 points**")
    assert lines[1:] == ["", "Body text"]


def test_exercice_both_empty_plain(tmp_path):
    out = conv(tmp_path, ex(meta="[][]"))
    assert out.strip() == "**Exercice 1:**\n\nBody text"


def test_exercice_title_and_points_mkdocs(tmp_path):
    out = conv(tmp_path, ex(meta="[Fractions][5]"), ["--mkdocs"])
    assert out.rstrip() == (
        '!!!info "Exercice 1: Fractions /5 points"\n\n    Body text'
    )


def test_exercice_title_mkdocs(tmp_path):
    out = conv(tmp_path, ex(meta="[Geometrie]"), ["--mkdocs"])
    assert out.rstrip() == '!!!info "Exercice 1: Geometrie"\n\n    Body text'


def test_exercice_title_and_points_docusaurus(tmp_path):
    out = conv(tmp_path, ex(meta="[Fractions][5]"), ["--docusaurus"])
    lines = out.strip().split("\n")
    assert lines[0].startswith(":::info Exercice 1: Fractions /5 points")
    assert lines[1:] == ["", "Body text", "", ":::"]


def test_exercice_title_numbering_continues(tmp_path):
    out = conv(tmp_path, ex("A", "[T1]") + ex("B") + ex("C", "[T3][2]"))
    assert nonblank(out) == [
        "**Exercice 1: T1**", "A", "**Exercice 2:**", "B",
        "**Exercice 3: T3 /2 points**", "C",
    ]


@pytest.mark.parametrize("mode", sorted(MODES))
def test_exercice_malformed_metadata_preserved_raw(tmp_path, mode):
    src = (
        "\\begin{exercice}[Unclosed\n"
        "Some \\textbf{bold} text\n"
        "\\end{exercice}\n"
    )
    out = conv(tmp_path, src, MODES[mode])
    assert out.strip() == src.strip()


@pytest.mark.parametrize("mode", sorted(MODES))
def test_exercice_too_many_metadata_fields(tmp_path, mode):
    proc, _ = run_mode(tmp_path, ex(meta="[a][b][c]"), MODES[mode])
    assert proc.returncode == 1
    assert proc.stderr == "Error: too many exercice metadata fields\n"


# ------------------------------------------------------------ exercice body


def test_exercice_body_conversions_docusaurus(tmp_path):
    body = (
        "Compute \\textbf{this} and \\emph{that} \\np{1000}\n"
        "\\includegraphics[width=3cm]{fig.png}\n"
        "\\begin{itemize}\n\\item one\n\\end{itemize}"
    )
    out = conv(tmp_path, ex(body), ["--docusaurus"])
    assert nonblank(out) == [
        ":::info Exercice 1:",
        "Compute **this** and _that_ 1000",
        "![image](fig.png)",
        "-   one",
        ":::",
    ]


def test_exercice_with_enumerate_plain(tmp_path):
    body = "Questions\n\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = conv(tmp_path, ex(body) + "After\n")
    assert nonblank(out) == [
        "**Exercice 1:**", "Questions", "**1.** A", "**2.** B", "After",
    ]
    assert "**1.** A\n\n**2.** B" in out


def test_exercice_with_enumerate_mkdocs_inside_body(tmp_path):
    body = "\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = conv(tmp_path, ex(body) + "\nAfter\n", ["--mkdocs"])
    assert nonblank(out) == [
        '!!!info "Exercice 1:"', "    **1.** A", "    **2.** B", "After",
    ]


def test_exercice_with_simple_enumerate_docusaurus(tmp_path):
    body = "\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = conv(tmp_path, ex(body), ["--docusaurus", "--simple-enumerate"])
    assert out.strip() == ":::info Exercice 1:\n\n1.  A\n\n2.  B\n\n:::"


def test_exercice_with_nested_solution_docusaurus(tmp_path):
    body = "Q\n\\begin{solution}\nS\n\\end{solution}"
    out = conv(tmp_path, ex(body), ["--docusaurus"])
    nb = nonblank(out)
    assert nb[0] == ":::info Exercice 1:"
    assert nb[1] == "Q"
    assert nb[2].startswith(":::tip Solution:")
    assert nb[3:] == ["S", ":::", ":::"]


# ------------------------------------------------------------ theorem titles


def test_theorem_title_mkdocs(tmp_path):
    src = "\\begin{theoreme}[Pythagore]\nBody\n\\end{theoreme}\n"
    out = conv(tmp_path, src, ["--mkdocs"])
    assert out.rstrip() == '!!!tip "Theoreme: Pythagore"\n\n    Body'


def test_theorem_title_docusaurus(tmp_path):
    src = "\\begin{definition}[Groupe]\nBody\n\\end{definition}\n"
    out = conv(tmp_path, src, ["--docusaurus"])
    lines = out.strip().split("\n")
    assert lines[0].startswith(":::tip Definition: Groupe")
    assert lines[1:] == ["", "Body", "", ":::"]


def test_theorem_title_with_spaces_mkdocs(tmp_path):
    src = "\\begin{remarque}[Cas particulier]\nR\n\\end{remarque}\n"
    out = conv(tmp_path, src, ["--mkdocs"])
    assert nonblank(out) == ['!!!note "Remarque: Cas particulier"', "    R"]


def test_theorem_title_plain_removed(tmp_path):
    src = "Before\n\\begin{theoreme}[Pythagore]\nBody\n\\end{theoreme}\nAfter\n"
    out = conv(tmp_path, src)
    assert nonblank(out) == ["Before", "Body", "After"]


def test_theorem_without_title_unchanged_mkdocs(tmp_path):
    src = "\\begin{methode}\nM\n\\end{methode}\n"
    out = conv(tmp_path, src, ["--mkdocs"])
    assert out.rstrip() == '!!!warning "Methode"\n\n    M'


@pytest.mark.parametrize("mode", sorted(MODES))
def test_malformed_theorem_title_error(tmp_path, mode):
    src = "\\begin{theoreme}[Pythagore\nBody\n\\end{theoreme}\n"
    proc, _ = run_mode(tmp_path, src, MODES[mode])
    assert proc.returncode == 1
    assert proc.stderr == "Error: malformed environment title\n"


# ------------------------------------------------------------ simple enumerate


def enum(*items, opts=""):
    body = "".join(f"\\item {i}\n" for i in items)
    return f"\\begin{{enumerate}}{opts}\n{body}\\end{{enumerate}}\n"


def test_simple_enumerate_top_level(tmp_path):
    out = conv(tmp_path, enum("Alpha", "Beta", "Gamma"), ["--simple-enumerate"])
    assert out.strip() == "1.  Alpha\n\n2.  Beta\n\n3.  Gamma"


def test_simple_enumerate_start(tmp_path):
    out = conv(tmp_path, enum("A", "B", opts="[start=4]"), ["--simple-enumerate"])
    assert out.strip() == "4.  A\n\n5.  B"


def test_simple_enumerate_flag_before_input(tmp_path):
    (tmp_path / "doc.tex").write_text(enum("X", "Y"), encoding="utf-8")
    proc = run_l2m(["--simple-enumerate", "doc.tex"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    text = (tmp_path / "doc.md").read_text(encoding="utf-8")
    assert text.strip() == "1.  X\n\n2.  Y"


def test_without_flag_enumerate_still_bold(tmp_path):
    out = conv(tmp_path, enum("A", "B"))
    assert out.strip() == "**1.** A\n\n**2.** B"


NESTED = (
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


def test_simple_enumerate_nested(tmp_path):
    out = conv(tmp_path, NESTED, ["--simple-enumerate"])
    nb = nonblank(out)
    assert [l.strip() for l in nb] == [
        "1.  P1", "1.  x", "2.  y", "2.  P2", "1.  z",
    ]
    assert nb[0] == "1.  P1" and nb[3] == "2.  P2"
    for i in (1, 2, 4):
        assert nb[i][0] in " \t", nb[i]
    assert "\\begin" not in out and "\\item" not in out


def test_simple_enumerate_nested_with_start(tmp_path):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item P\n"
        "\\begin{enumerate}\n"
        "\\item c1\n"
        "\\item c2\n"
        "\\end{enumerate}\n"
        "\\item Q\n"
        "\\end{enumerate}\n"
    )
    out = conv(tmp_path, src, ["--simple-enumerate"])
    nb = nonblank(out)
    assert [l.strip() for l in nb] == ["7.  P", "1.  c1", "2.  c2", "8.  Q"]
    assert nb[0] == "7.  P" and nb[3] == "8.  Q"


def test_simple_enumerate_inside_itemize(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item bullet\n"
        "\\begin{enumerate}\n"
        "\\item first\n"
        "\\item second\n"
        "\\end{enumerate}\n"
        "\\item after\n"
        "\\end{itemize}\n"
    )
    out = conv(tmp_path, src, ["--simple-enumerate"])
    assert nonblank(out) == ["-   bullet", "1.  first", "2.  second", "-   after"]
    assert "1.  first\n\n2.  second" in out


def test_simple_enumerate_itemize_inside(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\begin{itemize}\n"
        "\\item b1\n"
        "\\end{itemize}\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
    )
    out = conv(tmp_path, src, ["--simple-enumerate"])
    assert nonblank(out) == ["1.  One", "-   b1", "2.  Two"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_simple_enumerate_combined_with_mode(tmp_path, flag):
    out = conv(tmp_path, "Intro\n\n" + enum("A", "B"), [flag, "--simple-enumerate"])
    assert nonblank(out) == ["Intro", "1.  A", "2.  B"]


def test_simple_enumerate_in_mkdocs_admonition(tmp_path):
    src = "\\begin{exemple}\n" + enum("A", "B") + "\\end{exemple}\n"
    out = conv(tmp_path, src, ["--simple-enumerate", "--mkdocs"])
    assert nonblank(out) == ['!!!note "Exemple"', "    1.  A", "    2.  B"]


def test_simple_enumerate_with_both_modes_still_error(tmp_path):
    proc, _ = run_mode(
        tmp_path, "Hi\n", ["--simple-enumerate", "--docusaurus", "--mkdocs"]
    )
    assert proc.returncode == 1
    assert proc.stderr == "Error: choose at most one output mode\n"


def test_simple_enumerate_too_deep_still_error(tmp_path):
    src = (
        "\\begin{enumerate}\n\\item A\n\\begin{enumerate}\n\\item B\n"
        "\\begin{enumerate}\n\\item C\n\\end{enumerate}\n"
        "\\end{enumerate}\n\\end{enumerate}\n"
    )
    proc, _ = run_mode(tmp_path, src, ["--simple-enumerate"])
    assert proc.returncode == 1
    assert proc.stderr == "Error: enumerate nesting deeper than one level\n"
