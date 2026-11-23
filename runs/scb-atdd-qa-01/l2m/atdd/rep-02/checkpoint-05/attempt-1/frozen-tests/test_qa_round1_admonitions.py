"""QA round 1 regressions for admonition environments (exact output checks).

Root causes reproduced:
- docusaurus: the solution header must be ``:::tip Solution:`` (the label
  ``Solution:`` already ends with a colon; no extra colon is appended).
- mkdocs: a block ends after its last indented content line; no extra blank
  line is emitted after the block (neither before following text nor inside
  an enclosing block).
"""

import pytest

from conftest import run_l2m


def convert_mode(tmp_path, source, mode_args):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([str(src), "-o", str(out), *mode_args], tmp_path)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


# ------------------------------------------------------------ empty solution


def test_empty_solution_docusaurus(tmp_path):
    src = "\\begin{solution}\n\\end{solution}\n"
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    assert out == ":::tip Solution:\n\n:::\n"


# ------------------------------------------------------------ solution format


def test_solution_docusaurus_exact(tmp_path):
    src = "\\begin{solution}\n$x = \\pm 2$\n\\end{solution}\n"
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    assert out == ":::tip Solution:\n\n$x = \\pm 2$\n\n:::\n"


SOL_SURROUND = "Intro\n\\begin{solution}\nStep 1\n\\end{solution}\nOutro\n"


def test_solution_surrounding_text_docusaurus(tmp_path):
    out = convert_mode(tmp_path, SOL_SURROUND, ["--docusaurus"])
    assert out == "Intro\n:::tip Solution:\n\nStep 1\n\n:::\nOutro\n"


def test_solution_surrounding_text_mkdocs(tmp_path):
    out = convert_mode(tmp_path, SOL_SURROUND, ["--mkdocs"])
    assert out == 'Intro\n!!!tip "Solution:"\n\n    Step 1\nOutro\n'


SOL_PRIOR = (
    "Intro\n"
    "\\begin{solution}\n"
    "\\textbf{Answer}: $12,5$\n"
    "\\begin{enumerate}\n"
    "\\item First\n"
    "\\item Second\n"
    "\\end{enumerate}\n"
    "\\end{solution}\n"
    "Outro\n"
)


def test_solution_preserves_prior_docusaurus(tmp_path):
    out = convert_mode(tmp_path, SOL_PRIOR, ["--docusaurus"])
    assert out == (
        "Intro\n:::tip Solution:\n\n**Answer**: $12,5$\n**1.** First\n\n"
        "**2.** Second\n\n:::\nOutro\n"
    )


def test_solution_preserves_prior_mkdocs(tmp_path):
    out = convert_mode(tmp_path, SOL_PRIOR, ["--mkdocs"])
    assert out == (
        'Intro\n!!!tip "Solution:"\n\n    **Answer**: $12,5$\n'
        "    **1.** First\n    \n    **2.** Second\nOutro\n"
    )


# ------------------------------------------------------------ mkdocs blocks


def test_multiple_envs_mkdocs(tmp_path):
    src = (
        "\\begin{definition}\nA term.\n\\end{definition}\n"
        "\\begin{exemple}\nAn example.\n\\end{exemple}\n"
    )
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out == (
        '!!!tip "Definition"\n\n    A term.\n'
        '!!!note "Exemple"\n\n    An example.\n'
    )


@pytest.mark.parametrize("env,typ,label", [
    ("theorem", "tip", "Theorem"),
    ("remarque", "note", "Remarque"),
    ("methode", "warning", "Methode"),
])
def test_preserves_surrounding_text_mkdocs(tmp_path, env, typ, label):
    src = f"Intro\n\\begin{{{env}}}\nBody\n\\end{{{env}}}\nOutro\n"
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out == f'Intro\n!!!{typ} "{label}"\n\n    Body\nOutro\n'


def test_nested_theorem_like_mkdocs_exact(tmp_path):
    src = (
        "\\begin{definition}\n"
        "Lead\n"
        "\\begin{exemple}\n"
        "Inner theorem\n"
        "\\end{exemple}\n"
        "Tail\n"
        "\\end{definition}\n"
    )
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out == (
        '!!!tip "Definition"\n\n    Lead\n    !!!note "Exemple"\n    \n'
        "        Inner theorem\n    Tail\n"
    )


# ------------------------------------------------------------ nested solution


NESTED_SOLUTION = (
    "\\begin{exemple}\n"
    "Compute 6*7.\n"
    "\\begin{solution}\n"
    "It is 42.\n"
    "\\end{solution}\n"
    "\\end{exemple}\n"
)


def test_nested_solution_docusaurus_exact(tmp_path):
    out = convert_mode(tmp_path, NESTED_SOLUTION, ["--docusaurus"])
    assert out == (
        ":::note Exemple:\n\nCompute 6*7.\n:::tip Solution:\n\nIt is 42.\n\n"
        ":::\n\n:::\n"
    )


def test_nested_solution_mkdocs_exact(tmp_path):
    out = convert_mode(tmp_path, NESTED_SOLUTION, ["--mkdocs"])
    assert out == (
        '!!!note "Exemple"\n\n    Compute 6*7.\n    !!!tip "Solution:"\n    \n'
        "        It is 42.\n"
    )


def test_nested_solution_then_text_mkdocs(tmp_path):
    src = (
        "\\begin{exemple}\n"
        "Q\n"
        "\\begin{solution}\n"
        "A\n"
        "\\end{solution}\n"
        "After\n"
        "\\end{exemple}\n"
    )
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out == (
        '!!!note "Exemple"\n\n    Q\n    !!!tip "Solution:"\n    \n'
        "        A\n    After\n"
    )
