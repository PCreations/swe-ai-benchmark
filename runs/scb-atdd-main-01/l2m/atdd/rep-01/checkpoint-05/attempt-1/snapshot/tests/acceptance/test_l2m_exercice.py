import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
L2M = ROOT / "l2m.py"
TIMEOUT = 30

MODES = [(), ("--docusaurus",), ("--mkdocs",)]


def run(cwd, *args):
    return subprocess.run(
        [sys.executable, str(L2M), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def convert(tmp_path, content, *flags):
    src = tmp_path / "in.tex"
    src.write_text(content, encoding="utf-8")
    res = run(tmp_path, "in.tex", *flags)
    assert res.returncode == 0, res.stderr
    return (tmp_path / "in.md").read_text(encoding="utf-8")


def lines(text):
    return [l.rstrip() for l in text.strip("\n").splitlines()]


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


def assert_error(tmp_path, content, message, *flags):
    (tmp_path / "in.tex").write_text(content, encoding="utf-8")
    res = run(tmp_path, "in.tex", *flags)
    assert res.returncode == 1
    assert res.stderr.splitlines() == [message]
    assert not (tmp_path / "in.md").exists()


def ex(meta="", body="Question."):
    return "\\begin{exercice}%s\n%s\n\\end{exercice}\n" % (meta, body)


# ---------- exercice: basic rendering per mode ----------

def test_exercice_docusaurus_basic(tmp_path):
    out = convert(tmp_path, ex(), "--docusaurus")
    assert lines(out) == [":::info Exercice 1:", "", "Question.", "", ":::"]


def test_exercice_mkdocs_basic(tmp_path):
    out = convert(tmp_path, ex(), "--mkdocs")
    assert lines(out) == ['!!!info "Exercice 1:"', "", "    Question."]


def test_exercice_plain_basic(tmp_path):
    out = convert(tmp_path, ex())
    assert lines(out) == ["**Exercice 1:**", "", "Question."]


def test_exercice_plain_multiline_body(tmp_path):
    out = convert(tmp_path, ex(body="Line one.\nLine two."))
    assert lines(out) == ["**Exercice 1:**", "", "Line one.", "Line two."]


def test_exercice_with_surrounding_text_docusaurus(tmp_path):
    src = "Before.\n\n" + ex() + "\nAfter.\n"
    out = convert(tmp_path, src, "--docusaurus")
    assert nonblank(out) == ["Before.", ":::info Exercice 1:", "Question.", ":::", "After."]


def test_exercice_inside_document(tmp_path):
    src = ("\\documentclass{article}\n\\begin{document}\n" + ex()
           + "\\end{document}\n")
    out = convert(tmp_path, src, "--mkdocs")
    assert lines(out) == ['!!!info "Exercice 1:"', "", "    Question."]


# ---------- numbering ----------

@pytest.mark.parametrize("flags,fmt", [
    ((), "**Exercice %d:**"),
    (("--docusaurus",), ":::info Exercice %d:"),
    (("--mkdocs",), '!!!info "Exercice %d:"'),
])
def test_exercice_sequential_numbering(tmp_path, flags, fmt):
    src = ex(body="Q1.") + "\nText.\n\n" + ex(body="Q2.") + "\n" + ex(body="Q3.")
    out = convert(tmp_path, src, *flags)
    ls = lines(out)
    for n in (1, 2, 3):
        assert fmt % n in ls
    assert ls.index(fmt % 1) < ls.index(fmt % 2) < ls.index(fmt % 3)
    assert fmt % 4 not in ls


def test_exercice_numbering_across_nested_blocks(tmp_path):
    src = (
        "\\begin{definition}\nD.\n\\end{definition}\n\n"
        + ex(body="Q1.") + "\n"
        + "\\begin{remarque}\nR.\n\\end{remarque}\n\n"
        + ex(body="Q2.")
    )
    out = convert(tmp_path, src, "--docusaurus")
    assert nonblank(out) == [
        ":::tip Definition:", "D.", ":::",
        ":::info Exercice 1:", "Q1.", ":::",
        ":::note Remarque:", "R.", ":::",
        ":::info Exercice 2:", "Q2.", ":::",
    ]


# ---------- metadata ----------

def test_exercice_title_plain(tmp_path):
    out = convert(tmp_path, ex("[Fractions]"))
    assert lines(out) == ["**Exercice 1: Fractions**", "", "Question."]


def test_exercice_title_mkdocs(tmp_path):
    out = convert(tmp_path, ex("[Fractions]"), "--mkdocs")
    assert lines(out) == ['!!!info "Exercice 1: Fractions"', "", "    Question."]


def test_exercice_title_docusaurus(tmp_path):
    out = convert(tmp_path, ex("[Fractions]"), "--docusaurus")
    ls = lines(out)
    assert ls[0].startswith(":::info Exercice 1: Fractions")
    assert "points" not in ls[0]
    assert ls[1:] == ["", "Question.", "", ":::"]


def test_exercice_title_and_points_plain(tmp_path):
    out = convert(tmp_path, ex("[Fractions][4]"))
    assert lines(out) == ["**Exercice 1: Fractions /4 points**", "", "Question."]


def test_exercice_title_and_points_mkdocs(tmp_path):
    out = convert(tmp_path, ex("[Fractions][4]"), "--mkdocs")
    assert lines(out)[0] == '!!!info "Exercice 1: Fractions /4 points"'


def test_exercice_title_and_points_docusaurus(tmp_path):
    out = convert(tmp_path, ex("[Fractions][4]"), "--docusaurus")
    ls = lines(out)
    assert ls[0].startswith(":::info Exercice 1: Fractions /4 points")
    assert ls[1:] == ["", "Question.", "", ":::"]


def test_exercice_points_only_plain(tmp_path):
    out = convert(tmp_path, ex("[][3]"))
    assert lines(out) == ["**Exercice 1: /3 points**", "", "Question."]


def test_exercice_points_only_mkdocs(tmp_path):
    out = convert(tmp_path, ex("[][3]"), "--mkdocs")
    assert lines(out)[0] == '!!!info "Exercice 1: /3 points"'


def test_exercice_empty_points_ignored(tmp_path):
    out = convert(tmp_path, ex("[Fractions][]"))
    assert lines(out) == ["**Exercice 1: Fractions**", "", "Question."]


def test_exercice_both_empty(tmp_path):
    out = convert(tmp_path, ex("[][]"))
    assert lines(out) == ["**Exercice 1:**", "", "Question."]


def test_exercice_metadata_with_numbering(tmp_path):
    src = ex("[A]", "Q1.") + "\n" + ex("", "Q2.") + "\n" + ex("[C][2]", "Q3.")
    out = convert(tmp_path, src, "--mkdocs")
    heads = [l for l in lines(out) if l.startswith("!!!")]
    assert heads == [
        '!!!info "Exercice 1: A"',
        '!!!info "Exercice 2:"',
        '!!!info "Exercice 3: C /2 points"',
    ]


def test_exercice_title_with_spaces(tmp_path):
    out = convert(tmp_path, ex("[Calcul de fractions][2.5]"))
    assert lines(out)[0] == "**Exercice 1: Calcul de fractions /2.5 points**"


# ---------- malformed metadata ----------

@pytest.mark.parametrize("flags", MODES)
def test_exercice_malformed_metadata_preserved(tmp_path, flags):
    src = "\\begin{exercice}[Fractions\nQuestion.\n\\end{exercice}\n"
    out = convert(tmp_path, src, *flags)
    assert lines(out) == ["\\begin{exercice}[Fractions", "Question.", "\\end{exercice}"]


@pytest.mark.parametrize("flags", MODES)
def test_exercice_malformed_metadata_body_not_converted(tmp_path, flags):
    src = ("\\begin{exercice}[Fractions\n"
           "Compute \\textbf{this}.\n"
           "\\begin{solution}\nAnswer.\n\\end{solution}\n"
           "\\end{exercice}\n")
    out = convert(tmp_path, src, *flags)
    assert lines(out) == [
        "\\begin{exercice}[Fractions",
        "Compute \\textbf{this}.",
        "\\begin{solution}", "Answer.", "\\end{solution}",
        "\\end{exercice}",
    ]


# ---------- body conversion ----------

@pytest.mark.parametrize("flags", MODES)
def test_exercice_body_inline_conversions(tmp_path, flags):
    body = "Compute \\textbf{this} and \\emph{that} with \\np{12345}.\n\\includegraphics[width=3cm]{fig.png}"
    out = convert(tmp_path, ex(body=body), *flags)
    text = "\n".join(nonblank(out))
    assert "Exercice 1:" in text
    assert "\\begin{exercice}" not in text and "\\end{exercice}" not in text
    assert "Compute **this** and _that_ with 12345." in text
    assert "![image](fig.png)" in text
    assert "\\textbf" not in text and "\\np" not in text and "includegraphics" not in text


def test_exercice_nested_solution_docusaurus(tmp_path):
    body = "Question.\n\\begin{solution}\nAnswer.\n\\end{solution}"
    out = convert(tmp_path, ex(body=body), "--docusaurus")
    nb = nonblank(out)
    assert nb[0] == ":::info Exercice 1:"
    assert nb[1] == "Question."
    assert nb[2].startswith(":::tip Solution:")
    assert nb[3:] == ["Answer.", ":::", ":::"]


def test_exercice_nested_solution_mkdocs(tmp_path):
    body = "Question.\n\\begin{solution}\nAnswer.\n\\end{solution}"
    out = convert(tmp_path, ex(body=body), "--mkdocs")
    nb = nonblank(out)
    assert nb[0] == '!!!info "Exercice 1:"'
    assert nb[1] == "    Question."
    assert nb[2].startswith('    !!!tip "Solution')
    assert nb[3:] == ["        Answer."]


def test_exercice_nested_solution_plain(tmp_path):
    body = "Question.\n\\begin{solution}\nAnswer.\n\\end{solution}"
    out = convert(tmp_path, ex(body=body))
    assert nonblank(out) == ["**Exercice 1:**", "Question.", "**Solution:**", "Answer."]


def test_exercice_with_enumerate_docusaurus(tmp_path):
    body = "Questions:\n\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = convert(tmp_path, ex(body=body), "--docusaurus")
    nb = nonblank(out)
    assert nb == [":::info Exercice 1:", "Questions:", "**1.** A", "**2.** B", ":::"]
    assert "**1.** A\n\n**2.** B" in out


def test_exercice_with_enumerate_mkdocs(tmp_path):
    body = "Questions:\n\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = convert(tmp_path, ex(body=body), "--mkdocs")
    nb = nonblank(out)
    assert nb == ['!!!info "Exercice 1:"', "    Questions:", "    **1.** A", "    **2.** B"]


def test_exercice_with_enumerate_plain(tmp_path):
    body = "\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = convert(tmp_path, ex(body=body))
    assert nonblank(out) == ["**Exercice 1:**", "**1.** A", "**2.** B"]


# ---------- errors ----------

@pytest.mark.parametrize("flags", MODES)
def test_exercice_too_many_metadata(tmp_path, flags):
    assert_error(tmp_path, ex("[A][2][x]"),
                 "Error: too many exercice metadata fields", *flags)


def test_exercice_too_many_empty_metadata(tmp_path):
    assert_error(tmp_path, ex("[][][]"), "Error: too many exercice metadata fields")


# ---------- theorem titles ----------

THEOREM_ENVS = [
    ("definition", "tip", "Definition"),
    ("theoreme", "tip", "Theoreme"),
    ("propriete", "tip", "Propriete"),
    ("exemple", "note", "Exemple"),
    ("remarque", "note", "Remarque"),
    ("methode", "warning", "Methode"),
]


@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_theorem_title_mkdocs(tmp_path, env, typ, label):
    src = "\\begin{%s}[Pythagore]\nBody.\n\\end{%s}\n" % (env, env)
    out = convert(tmp_path, src, "--mkdocs")
    assert lines(out) == ['!!!%s "%s: Pythagore"' % (typ, label), "", "    Body."]


@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_theorem_title_docusaurus(tmp_path, env, typ, label):
    src = "\\begin{%s}[Pythagore]\nBody.\n\\end{%s}\n" % (env, env)
    out = convert(tmp_path, src, "--docusaurus")
    ls = lines(out)
    assert ls[0].startswith(":::%s %s: Pythagore" % (typ, label))
    assert ls[1:] == ["", "Body.", "", ":::"]


@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_theorem_title_plain_dropped(tmp_path, env, typ, label):
    src = "\\begin{%s}[Pythagore]\nBody.\n\\end{%s}\n" % (env, env)
    out = convert(tmp_path, src)
    assert lines(out) == ["Body."]


def test_theorem_title_with_spaces_mkdocs(tmp_path):
    src = "\\begin{theoreme}[Theoreme de Thales]\nBody.\n\\end{theoreme}\n"
    out = convert(tmp_path, src, "--mkdocs")
    assert lines(out)[0] == '!!!tip "Theoreme: Theoreme de Thales"'


def test_theorem_without_title_unchanged(tmp_path):
    src = "\\begin{definition}\nBody.\n\\end{definition}\n"
    out = convert(tmp_path, src, "--docusaurus")
    assert lines(out) == [":::tip Definition:", "", "Body.", "", ":::"]


def test_theorem_title_nested_mkdocs(tmp_path):
    src = ("\\begin{theoreme}[T]\nStatement.\n"
           "\\begin{preuve}[P]\nProof.\n\\end{preuve}\n"
           "\\end{theoreme}\n")
    out = convert(tmp_path, src, "--mkdocs")
    assert nonblank(out) == [
        '!!!tip "Theoreme: T"', "    Statement.", '    !!!note "Preuve: P"', "        Proof."]


@pytest.mark.parametrize("flags", MODES)
def test_theorem_malformed_title_error(tmp_path, flags):
    src = "\\begin{theoreme}[Pythagore\nBody.\n\\end{theoreme}\n"
    assert_error(tmp_path, src, "Error: malformed environment title", *flags)


def test_theorem_malformed_title_error_definition(tmp_path):
    src = "\\begin{definition}[Unclosed title\nBody.\n\\end{definition}\n"
    assert_error(tmp_path, src, "Error: malformed environment title", "--docusaurus")


# ---------- --simple-enumerate ----------

def test_simple_enumerate_basic(tmp_path):
    src = "\\begin{enumerate}\n\\item Alpha\n\\item Beta\n\\item Gamma\n\\end{enumerate}\n"
    out = convert(tmp_path, src, "--simple-enumerate")
    assert out.strip("\n") == "1.  Alpha\n\n2.  Beta\n\n3.  Gamma"


def test_simple_enumerate_start_option(tmp_path):
    src = "\\begin{enumerate}[start=5]\n\\item A\n\\item B\n\\end{enumerate}\n"
    out = convert(tmp_path, src, "--simple-enumerate")
    assert out.strip("\n") == "5.  A\n\n6.  B"


def test_simple_enumerate_formatting(tmp_path):
    src = "\\begin{enumerate}\n\\item \\textbf{Bold} \\emph{it}\n\\end{enumerate}\n"
    out = convert(tmp_path, src, "--simple-enumerate")
    assert out.strip("\n") == "1.  **Bold** _it_"


def test_simple_enumerate_with_output_option(tmp_path):
    (tmp_path / "in.tex").write_text(
        "\\begin{enumerate}\n\\item A\n\\end{enumerate}\n", encoding="utf-8")
    res = run(tmp_path, "in.tex", "--simple-enumerate", "-o", "sub/o.md")
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "sub" / "o.md").read_text(encoding="utf-8").strip("\n") == "1.  A"


NESTED_RE = re.compile(r"^\s+(\d+)\.\s+(\S.*)$")


def test_simple_enumerate_nested(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item P1\n"
        "\\begin{enumerate}\n\\item X\n\\item Y\n\\end{enumerate}\n"
        "\\item P2\n"
        "\\begin{enumerate}\n\\item Z\n\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src, "--simple-enumerate")
    nb = nonblank(out)
    assert len(nb) == 5
    assert nb[0] == "1.  P1"
    assert nb[3] == "2.  P2"
    nested = [NESTED_RE.match(nb[i]) for i in (1, 2, 4)]
    assert all(nested), nb
    assert [(m.group(1), m.group(2)) for m in nested] == [("1", "X"), ("2", "Y"), ("1", "Z")]
    assert "**" not in out and "a)" not in out


def test_simple_enumerate_nested_with_start(tmp_path):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item P\n"
        "\\begin{enumerate}\n\\item X\n\\end{enumerate}\n"
        "\\item Q\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src, "--simple-enumerate")
    nb = nonblank(out)
    assert nb[0] == "7.  P"
    m = NESTED_RE.match(nb[1])
    assert m and m.group(1) == "1" and m.group(2) == "X"
    assert nb[2] == "8.  Q"
    assert len(nb) == 3


def test_simple_enumerate_inside_itemize(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}\n\\item N1\n\\item N2\n\\end{enumerate}\n"
        "\\item Bullet two\n"
        "\\end{itemize}\n"
    )
    out = convert(tmp_path, src, "--simple-enumerate")
    assert nonblank(out) == ["-   Bullet", "1.  N1", "2.  N2", "-   Bullet two"]
    assert "1.  N1\n\n2.  N2" in out


def test_simple_itemize_inside_enumerate(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\begin{itemize}\n\\item x\n\\item y\n\\end{itemize}\n"
        "\\item Two\n"
        "\\item Three\n"
        "\\end{enumerate}\n"
    )
    out = convert(tmp_path, src, "--simple-enumerate")
    assert nonblank(out) == ["1.  One", "-   x", "-   y", "2.  Two", "3.  Three"]
    assert "2.  Two\n\n3.  Three" in out


def test_simple_enumerate_with_docusaurus(tmp_path):
    src = ("\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}\n\n"
           "\\begin{definition}\nD.\n\\end{definition}\n")
    out = convert(tmp_path, src, "--simple-enumerate", "--docusaurus")
    assert nonblank(out) == ["1.  A", "2.  B", ":::tip Definition:", "D.", ":::"]


def test_simple_enumerate_flag_order_with_mkdocs(tmp_path):
    src = "\\begin{definition}\nD.\n\\end{definition}\n"
    out = convert(tmp_path, src, "--mkdocs", "--simple-enumerate")
    assert lines(out) == ['!!!tip "Definition"', "", "    D."]


def test_simple_enumerate_both_modes_still_error(tmp_path):
    assert_error(tmp_path, "hello\n", "Error: choose at most one output mode",
                 "--simple-enumerate", "--docusaurus", "--mkdocs")


def test_simple_enumerate_nesting_too_deep_error(tmp_path):
    src = (
        "\\begin{enumerate}\n\\item A\n"
        "\\begin{enumerate}\n\\item B\n"
        "\\begin{enumerate}\n\\item C\n\\end{enumerate}\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    assert_error(tmp_path, src, "Error: enumerate nesting deeper than one level",
                 "--simple-enumerate")


def test_simple_enumerate_inside_exercice_docusaurus(tmp_path):
    body = "Questions:\n\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = convert(tmp_path, ex(body=body), "--simple-enumerate", "--docusaurus")
    assert nonblank(out) == [":::info Exercice 1:", "Questions:", "1.  A", "2.  B", ":::"]
    assert "1.  A\n\n2.  B" in out


def test_simple_enumerate_inside_exercice_mkdocs(tmp_path):
    body = "\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = convert(tmp_path, ex(body=body), "--simple-enumerate", "--mkdocs")
    assert nonblank(out) == ['!!!info "Exercice 1:"', "    1.  A", "    2.  B"]


def test_simple_enumerate_inside_exercice_plain(tmp_path):
    body = "\\begin{enumerate}\n\\item A\n\\item B\n\\end{enumerate}"
    out = convert(tmp_path, ex(body=body), "--simple-enumerate")
    assert nonblank(out) == ["**Exercice 1:**", "1.  A", "2.  B"]
