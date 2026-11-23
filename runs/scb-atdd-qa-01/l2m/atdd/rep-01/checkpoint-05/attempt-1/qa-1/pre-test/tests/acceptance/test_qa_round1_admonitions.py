"""QA round 1 regressions for admonition environments (exact output checks)."""



from conftest import run_l2m


def convert_mode(tmp_path, source, *flags):
    src = tmp_path / "doc.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out, *flags], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


# ------------------------------------------------ empty solution, all modes

def test_empty_solution_docusaurus_exact(tmp_path):
    text = convert_mode(tmp_path, "\\begin{solution}\n\\end{solution}\n",
                        "--docusaurus")
    assert text == ":::tip Solution:\n\n:::\n"


# ------------------------------------------------ solution format per mode

def test_solution_docusaurus_format(tmp_path):
    src = "\\begin{solution}\n$x = \\pm 2$\n\\end{solution}\n"
    text = convert_mode(tmp_path, src, "--docusaurus")
    assert text == ":::tip Solution:\n\n$x = \\pm 2$\n\n:::\n"


def test_solution_mkdocs_format(tmp_path):
    src = "\\begin{solution}\n$x = \\pm 2$\n\\end{solution}\n"
    text = convert_mode(tmp_path, src, "--mkdocs")
    assert text == '!!!tip "Solution:"\n\n    $x = \\pm 2$\n'


# ------------------------------------------- solution with surrounding text

SURROUND_SRC = "Intro\n\\begin{solution}\nStep 1\n\\end{solution}\nOutro\n"


def test_solution_surrounding_docusaurus(tmp_path):
    text = convert_mode(tmp_path, SURROUND_SRC, "--docusaurus")
    assert text == "Intro\n:::tip Solution:\n\nStep 1\n\n:::\nOutro\n"


def test_solution_surrounding_mkdocs(tmp_path):
    text = convert_mode(tmp_path, SURROUND_SRC, "--mkdocs")
    assert text == 'Intro\n!!!tip "Solution:"\n\n    Step 1\nOutro\n'


# ------------------------------------- solution preserves prior conversions

PRIOR_SRC = (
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
    text = convert_mode(tmp_path, PRIOR_SRC, "--docusaurus")
    assert text == (
        "Intro\n:::tip Solution:\n\n**Answer**: $12,5$\n**1.** First\n\n"
        "**2.** Second\n\n:::\nOutro\n"
    )


def test_solution_preserves_prior_mkdocs(tmp_path):
    text = convert_mode(tmp_path, PRIOR_SRC, "--mkdocs")
    assert text == (
        'Intro\n!!!tip "Solution:"\n\n    **Answer**: $12,5$\n    **1.** First\n'
        "    \n    **2.** Second\nOutro\n"
    )


# ------------------------------------------------ multiple envs (mkdocs)

def test_multiple_envs_mkdocs(tmp_path):
    src = (
        "\\begin{definition}\nA term.\n\\end{definition}\n"
        "\\begin{exemple}\nAn example.\n\\end{exemple}\n"
    )
    text = convert_mode(tmp_path, src, "--mkdocs")
    assert text == (
        '!!!tip "Definition"\n\n    A term.\n'
        '!!!note "Exemple"\n\n    An example.\n'
    )


# ------------------------------------------- preserves surrounding (mkdocs)

def test_theorem_surrounding_text_mkdocs(tmp_path):
    src = "Before\n\\begin{theoreme}\nBody\n\\end{theoreme}\nAfter\n"
    text = convert_mode(tmp_path, src, "--mkdocs")
    assert text == 'Before\n!!!tip "Theoreme"\n\n    Body\nAfter\n'


# ------------------------------------------ nested theorem-like (mkdocs)

def test_nested_theorem_like_mkdocs(tmp_path):
    src = (
        "\\begin{definition}\nLead\n"
        "\\begin{exemple}\nInner theorem\n\\end{exemple}\n"
        "Tail\n\\end{definition}\n"
    )
    text = convert_mode(tmp_path, src, "--mkdocs")
    assert text == (
        '!!!tip "Definition"\n\n    Lead\n    !!!note "Exemple"\n    \n'
        "        Inner theorem\n    Tail\n"
    )


# ------------------------------------------------------- nested solution

NESTED_SOL_SRC = (
    "\\begin{exemple}\nQuestion\n"
    "\\begin{solution}\nAnswer\n\\end{solution}\n"
    "\\end{exemple}\n"
)


def test_nested_solution_docusaurus(tmp_path):
    text = convert_mode(tmp_path, NESTED_SOL_SRC, "--docusaurus")
    lines = text.splitlines()
    assert lines[0] == ":::note Exemple:"
    assert ":::tip Solution:" in lines
    assert "Solution::" not in text
    i = lines.index(":::tip Solution:")
    assert lines[i - 1] == "Question"
    assert lines[i + 1:i + 5] == ["", "Answer", "", ":::"]
    assert lines[-1] == ":::"


def test_nested_solution_mkdocs(tmp_path):
    text = convert_mode(tmp_path, NESTED_SOL_SRC, "--mkdocs")
    assert text == (
        '!!!note "Exemple"\n\n    Question\n    !!!tip "Solution:"\n    \n'
        "        Answer\n"
    )
