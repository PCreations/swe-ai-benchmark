import re

import pytest

from conftest import run_l2m


def run_mode(tmp_path, source, *flags):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    res = run_l2m([src, "-o", out, *flags], cwd=tmp_path)
    return res, out


def convert_mode(tmp_path, source, *flags):
    res, out = run_mode(tmp_path, source, *flags)
    assert res.returncode == 0, res.stderr
    return out.read_text(encoding="utf-8")


def lines(text):
    return text.strip("\n").split("\n")


def norm(text):
    return [l.rstrip() for l in lines(text)]


def nonblank(text):
    return [l.rstrip() for l in text.split("\n") if l.strip()]


def stripped(text):
    return [l.strip() for l in text.split("\n") if l.strip()]


ALL_MODES = [(), ("--docusaurus",), ("--mkdocs",)]


# ---------------------------------------------------------------------------
# exercice: plain mode
# ---------------------------------------------------------------------------

def test_exercice_plain_basic(tmp_path):
    src = "\\begin{exercice}\nSolve it\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src)
    assert norm(out) == ["**Exercice 1:**", "", "Solve it"]
    assert "\\begin" not in out and "\\end" not in out


def test_exercice_plain_sequential_numbering(tmp_path):
    src = (
        "\\begin{exercice}\nFirst\n\\end{exercice}\n"
        "\nBetween\n\n"
        "\\begin{exercice}\nSecond\n\\end{exercice}\n"
        "\\begin{exercice}\nThird\n\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src)
    assert nonblank(out) == [
        "**Exercice 1:**", "First", "Between",
        "**Exercice 2:**", "Second",
        "**Exercice 3:**", "Third",
    ]
    raw = norm(out)
    for n in (1, 2, 3):
        i = raw.index("**Exercice %d:**" % n)
        assert raw[i + 1] == ""


def test_exercice_plain_title(tmp_path):
    src = "\\begin{exercice}[Fractions]\nBody\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src)
    nb = nonblank(out)
    assert len(nb) == 2
    assert re.fullmatch(r"\*\*Exercice 1:\s*Fractions\*\*", nb[0]), nb[0]
    assert nb[1] == "Body"
    assert "[" not in out


def test_exercice_plain_title_and_points(tmp_path):
    src = "\\begin{exercice}[Fractions][5]\nBody\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src)
    nb = nonblank(out)
    assert re.fullmatch(r"\*\*Exercice 1:\s*Fractions /5 points\*\*", nb[0]), nb[0]
    assert nb[1:] == ["Body"]


def test_exercice_plain_points_only(tmp_path):
    src = "\\begin{exercice}[][3]\nBody\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src)
    nb = nonblank(out)
    assert re.fullmatch(r"\*\*Exercice 1:\s*/3 points\*\*", nb[0]), nb[0]
    assert nb[1:] == ["Body"]
    assert "[" not in out


def test_exercice_plain_empty_metadata(tmp_path):
    src = "\\begin{exercice}[][]\nBody\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src)
    nb = nonblank(out)
    assert re.fullmatch(r"\*\*Exercice 1:\s*\*\*", nb[0]), nb[0]
    assert "points" not in out
    assert nb[1:] == ["Body"]


def test_exercice_plain_surrounding_text(tmp_path):
    src = "Intro\n\n\\begin{exercice}\nQ\n\\end{exercice}\n\nOutro\n"
    out = convert_mode(tmp_path, src)
    assert nonblank(out) == ["Intro", "**Exercice 1:**", "Q", "Outro"]


# ---------------------------------------------------------------------------
# exercice: admonition modes
# ---------------------------------------------------------------------------

def test_exercice_docusaurus_basic(tmp_path):
    src = "\\begin{exercice}\nSolve it\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src, "--docusaurus")
    raw = norm(out)
    assert raw[0].startswith(":::info Exercice 1:")
    assert raw[1:] == ["", "Solve it", "", ":::"]


def test_exercice_mkdocs_basic(tmp_path):
    src = "\\begin{exercice}\nSolve it\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src, "--mkdocs")
    raw = norm(out)
    assert re.fullmatch(r'!!!info "Exercice 1:\s*"', raw[0]), raw[0]
    assert raw[1:] == ["", "    Solve it"]


def test_exercice_mkdocs_title_and_points(tmp_path):
    src = "\\begin{exercice}[Geometry][10]\nLine one\nLine two\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src, "--mkdocs")
    raw = norm(out)
    assert re.fullmatch(r'!!!info "Exercice 1:\s*Geometry /10 points"', raw[0]), raw[0]
    assert raw[1:] == ["", "    Line one", "    Line two"]


def test_exercice_docusaurus_title(tmp_path):
    src = "\\begin{exercice}[Geometry]\nBody\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src, "--docusaurus")
    raw = norm(out)
    assert raw[0].startswith(":::info Exercice 1:")
    assert "Geometry" in raw[0]
    assert "points" not in raw[0]
    assert raw[1:] == ["", "Body", "", ":::"]


def test_exercice_docusaurus_points(tmp_path):
    src = "\\begin{exercice}[Geometry][4]\nBody\n\\end{exercice}\n"
    out = convert_mode(tmp_path, src, "--docusaurus")
    head = norm(out)[0]
    assert re.match(r":::info Exercice 1:\s*Geometry /4 points", head), head


def test_exercice_docusaurus_numbering(tmp_path):
    src = (
        "\\begin{exercice}\nA\n\\end{exercice}\n"
        "\\begin{exercice}[T]\nB\n\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src, "--docusaurus")
    heads = [l for l in nonblank(out) if l.startswith(":::info")]
    assert len(heads) == 2
    assert heads[0].startswith(":::info Exercice 1:")
    assert heads[1].startswith(":::info Exercice 2:")


def test_exercice_numbering_counts_across_nested_content(tmp_path):
    src = (
        "\\begin{definition}\nD\n\\end{definition}\n"
        "\\begin{exercice}\nA\n\\end{exercice}\n"
        "\\begin{remarque}\nR\n\\end{remarque}\n"
        "\\begin{exercice}\nB\n\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src, "--mkdocs")
    heads = [l for l in nonblank(out) if l.startswith("!!!info")]
    assert len(heads) == 2
    assert heads[0].startswith('!!!info "Exercice 1:')
    assert heads[1].startswith('!!!info "Exercice 2:')


@pytest.mark.parametrize("flags", ALL_MODES)
def test_exercice_body_inline_conversions(tmp_path, flags):
    src = (
        "\\begin{exercice}\n"
        "Compute \\textbf{this} and \\emph{that} with \\np{12345}\n"
        "\\includegraphics[width=3cm]{fig.png}\n"
        "\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src, *flags)
    body = stripped(out)
    assert "Compute **this** and _that_ with 12345" in body
    assert "![image](fig.png)" in body
    assert "\\textbf" not in out and "\\np" not in out


def test_exercice_nested_solution_mkdocs(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "Question\n"
        "\\begin{solution}\n"
        "Answer\n"
        "\\end{solution}\n"
        "\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src, "--mkdocs")
    nb = nonblank(out)
    assert nb[0].startswith('!!!info "Exercice 1:')
    assert nb[1:] == ["    Question", '    !!!tip "Solution:"', "        Answer"]


def test_exercice_nested_solution_plain(tmp_path):
    src = (
        "\\begin{exercice}\n"
        "Question\n"
        "\\begin{solution}\n"
        "Answer\n"
        "\\end{solution}\n"
        "\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src)
    assert nonblank(out) == ["**Exercice 1:**", "Question", "**Solution:**", "Answer"]


# ---------------------------------------------------------------------------
# exercice: malformed / error metadata
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("flags", ALL_MODES)
def test_exercice_malformed_metadata_preserved_raw(tmp_path, flags):
    src = (
        "\\begin{exercice}[Unclosed\n"
        "Some \\textbf{bold} text\n"
        "\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src, *flags)
    assert lines(out) == [
        "\\begin{exercice}[Unclosed",
        "Some \\textbf{bold} text",
        "\\end{exercice}",
    ]


def test_exercice_malformed_preserves_lists_raw(tmp_path):
    src = (
        "\\begin{exercice}[Oops\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\end{enumerate}\n"
        "\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src, "--docusaurus")
    assert lines(out) == [
        "\\begin{exercice}[Oops",
        "\\begin{enumerate}",
        "\\item One",
        "\\end{enumerate}",
        "\\end{exercice}",
    ]


def test_exercice_malformed_does_not_consume_number(tmp_path):
    src = (
        "\\begin{exercice}[Bad\n"
        "Raw\n"
        "\\end{exercice}\n"
        "\n"
        "\\begin{exercice}\n"
        "Good\n"
        "\\end{exercice}\n"
    )
    out = convert_mode(tmp_path, src)
    nb = nonblank(out)
    assert nb[:3] == ["\\begin{exercice}[Bad", "Raw", "\\end{exercice}"]
    assert nb[3] in ("**Exercice 1:**", "**Exercice 2:**")
    assert nb[4:] == ["Good"]


@pytest.mark.parametrize("flags", ALL_MODES)
def test_exercice_too_many_metadata_fields(tmp_path, flags):
    src = "\\begin{exercice}[A][5][extra]\nBody\n\\end{exercice}\n"
    res, out = run_mode(tmp_path, src, *flags)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: too many exercice metadata fields"]


# ---------------------------------------------------------------------------
# Theorem-like titles
# ---------------------------------------------------------------------------

def test_theorem_title_mkdocs(tmp_path):
    src = "\\begin{theoreme}[Pythagore]\nStatement\n\\end{theoreme}\n"
    out = convert_mode(tmp_path, src, "--mkdocs")
    assert norm(out) == ['!!!tip "Theoreme: Pythagore"', "", "    Statement"]


def test_definition_title_mkdocs(tmp_path):
    src = "\\begin{definition}[Limite]\nText\n\\end{definition}\n"
    out = convert_mode(tmp_path, src, "--mkdocs")
    assert norm(out) == ['!!!tip "Definition: Limite"', "", "    Text"]


def test_theorem_title_docusaurus(tmp_path):
    src = "\\begin{theoreme}[Pythagore]\nStatement\n\\end{theoreme}\n"
    out = convert_mode(tmp_path, src, "--docusaurus")
    raw = norm(out)
    assert raw[0].startswith(":::tip Theoreme: Pythagore")
    assert raw[1:] == ["", "Statement", "", ":::"]


def test_methode_title_docusaurus(tmp_path):
    src = "\\begin{methode}[Factoriser]\nSteps\n\\end{methode}\n"
    out = convert_mode(tmp_path, src, "--docusaurus")
    raw = norm(out)
    assert raw[0].startswith(":::warning Methode: Factoriser")
    assert raw[1:] == ["", "Steps", "", ":::"]


def test_theorem_without_title_unchanged_mkdocs(tmp_path):
    src = "\\begin{propriete}\nP\n\\end{propriete}\n"
    out = convert_mode(tmp_path, src, "--mkdocs")
    assert norm(out) == ['!!!tip "Propriete"', "", "    P"]


def test_theorem_title_plain_mode_dropped(tmp_path):
    src = "Before\n\\begin{theoreme}[Pythagore]\nStatement\n\\end{theoreme}\nAfter\n"
    out = convert_mode(tmp_path, src)
    assert nonblank(out) == ["Before", "Statement", "After"]
    assert "Pythagore" not in out


@pytest.mark.parametrize("flags", ALL_MODES)
def test_theorem_malformed_title_error(tmp_path, flags):
    src = "\\begin{theoreme}[Unclosed title\nStatement\n\\end{theoreme}\n"
    res, out = run_mode(tmp_path, src, *flags)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: malformed environment title"]


# ---------------------------------------------------------------------------
# --simple-enumerate
# ---------------------------------------------------------------------------

def test_simple_enumerate_basic(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\item Second\n"
        "\\item Third\n"
        "\\end{enumerate}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    assert out.strip() == "1.  First\n\n2.  Second\n\n3.  Third"


def test_simple_enumerate_start(tmp_path):
    src = (
        "\\begin{enumerate}[start=4]\n"
        "\\item Four\n"
        "\\item Five\n"
        "\\end{enumerate}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    assert out.strip() == "4.  Four\n\n5.  Five"


def test_simple_enumerate_flag_before_input(tmp_path):
    (tmp_path / "a.tex").write_text(
        "\\begin{enumerate}\n\\item X\n\\end{enumerate}\n", encoding="utf-8")
    res = run_l2m(["--simple-enumerate", "a.tex"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "a.md").read_text(encoding="utf-8").strip() == "1.  X"


def test_without_flag_enumerate_unchanged(tmp_path):
    src = "\\begin{enumerate}\n\\item X\n\\item Y\n\\end{enumerate}\n"
    out = convert_mode(tmp_path, src)
    assert out.strip() == "**1.** X\n\n**2.** Y"


NESTED_RE = re.compile(r"^\s+(\d+)\.\s+(.*)$")


def test_simple_enumerate_nested(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item Parent one\n"
        "\\begin{enumerate}\n"
        "\\item Child a\n"
        "\\item Child b\n"
        "\\end{enumerate}\n"
        "\\item Parent two\n"
        "\\begin{enumerate}\n"
        "\\item Child c\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    nb = nonblank(out)
    assert len(nb) == 5
    assert nb[0] == "1.  Parent one"
    assert nb[3] == "2.  Parent two"
    nested = [(nb[1], "1", "Child a"), (nb[2], "2", "Child b"), (nb[4], "1", "Child c")]
    for line, num, text in nested:
        m = NESTED_RE.match(line)
        assert m, line
        assert m.group(1) == num and m.group(2) == text
    assert "**" not in out and "a)" not in out


def test_simple_enumerate_nested_with_parent_start(tmp_path):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item Seven\n"
        "\\begin{enumerate}\n"
        "\\item sub\n"
        "\\end{enumerate}\n"
        "\\item Eight\n"
        "\\end{enumerate}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    nb = nonblank(out)
    assert nb[0] == "7.  Seven"
    m = NESTED_RE.match(nb[1])
    assert m and m.group(1) == "1" and m.group(2) == "sub"
    assert nb[2] == "8.  Eight"


def test_simple_enumerate_inside_itemize_standalone(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet one\n"
        "\\begin{enumerate}\n"
        "\\item Num one\n"
        "\\item Num two\n"
        "\\end{enumerate}\n"
        "\\item Bullet two\n"
        "\\end{itemize}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    assert nonblank(out) == ["-   Bullet one", "1.  Num one", "2.  Num two", "-   Bullet two"]
    raw = lines(out)
    i = raw.index("1.  Num one")
    assert raw[i + 1] == "" and raw[i + 2] == "2.  Num two"


def test_simple_itemize_inside_enumerate(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\begin{itemize}\n"
        "\\item bullet x\n"
        "\\end{itemize}\n"
        "\\item Second\n"
        "\\end{enumerate}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    nb = stripped(out)
    assert nb == ["1.  First", "-   bullet x", "2.  Second"]


def test_simple_enumerate_inline_formatting(tmp_path):
    src = "\\begin{enumerate}\n\\item \\textbf{Bold} item\n\\end{enumerate}\n"
    out = convert_mode(tmp_path, src, "--simple-enumerate")
    assert out.strip() == "1.  **Bold** item"


@pytest.mark.parametrize("mode", ["--docusaurus", "--mkdocs"])
def test_simple_enumerate_combined_with_mode(tmp_path, mode):
    src = (
        "\\begin{definition}\n"
        "\\begin{enumerate}\n"
        "\\item A\n"
        "\\item B\n"
        "\\end{enumerate}\n"
        "\\end{definition}\n"
    )
    out = convert_mode(tmp_path, src, "--simple-enumerate", mode)
    body = stripped(out)
    assert "1.  A" in body and "2.  B" in body
    assert "**1.**" not in out


def test_simple_enumerate_with_both_modes_still_error(tmp_path):
    res, out = run_mode(tmp_path, "Hi\n", "--simple-enumerate", "--docusaurus", "--mkdocs")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: choose at most one output mode"]


# ---------------------------------------------------------------------------
# enumerate inside exercice
# ---------------------------------------------------------------------------

EX_ENUM = (
    "\\begin{exercice}[Lists]\n"
    "Answer:\n"
    "\\begin{enumerate}\n"
    "\\item One\n"
    "\\item Two\n"
    "\\end{enumerate}\n"
    "\\end{exercice}\n"
)


def test_exercice_enumerate_plain_default(tmp_path):
    out = convert_mode(tmp_path, EX_ENUM)
    nb = nonblank(out)
    assert re.fullmatch(r"\*\*Exercice 1:\s*Lists\*\*", nb[0]), nb[0]
    assert nb[1:] == ["Answer:", "**1.** One", "**2.** Two"]


def test_exercice_enumerate_mkdocs_default(tmp_path):
    out = convert_mode(tmp_path, EX_ENUM, "--mkdocs")
    nb = nonblank(out)
    assert nb[0].startswith('!!!info "Exercice 1:')
    assert nb[1:] == ["    Answer:", "    **1.** One", "    **2.** Two"]


def test_exercice_enumerate_mkdocs_simple(tmp_path):
    out = convert_mode(tmp_path, EX_ENUM, "--mkdocs", "--simple-enumerate")
    nb = nonblank(out)
    assert nb[0].startswith('!!!info "Exercice 1:')
    assert nb[1:] == ["    Answer:", "    1.  One", "    2.  Two"]


def test_exercice_enumerate_docusaurus_simple(tmp_path):
    out = convert_mode(tmp_path, EX_ENUM, "--simple-enumerate", "--docusaurus")
    raw = norm(out)
    assert raw[0].startswith(":::info Exercice 1:")
    assert raw[-1] == ":::"
    nb = nonblank(out)
    assert nb[1:] == ["Answer:", "1.  One", "2.  Two", ":::"]
    i = raw.index("1.  One")
    assert raw[i + 1] == "" and raw[i + 2] == "2.  Two"


def test_exercice_enumerate_plain_simple(tmp_path):
    out = convert_mode(tmp_path, EX_ENUM, "--simple-enumerate")
    nb = nonblank(out)
    assert re.fullmatch(r"\*\*Exercice 1:\s*Lists\*\*", nb[0]), nb[0]
    assert nb[1:] == ["Answer:", "1.  One", "2.  Two"]
