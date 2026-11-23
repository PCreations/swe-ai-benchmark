"""Acceptance tests for admonition environments (--docusaurus / --mkdocs / plain)."""

import pytest

from conftest import run_l2m

THEOREM_ENVS = [
    ("definition", "tip", "Definition"),
    ("definitions", "tip", "Definitions"),
    ("propriete", "tip", "Propriete"),
    ("proprietes", "tip", "Proprietes"),
    ("theoreme", "tip", "Theoreme"),
    ("theorem", "tip", "Theorem"),
    ("exemple", "note", "Exemple"),
    ("exemples", "note", "Exemples"),
    ("remarque", "note", "Remarque"),
    ("remarques", "note", "Remarques"),
    ("preuve", "note", "Preuve"),
    ("methode", "warning", "Methode"),
]

MODES = {"plain": [], "docusaurus": ["--docusaurus"], "mkdocs": ["--mkdocs"]}


def run_mode(tmp_path, source, mode_args):
    src = tmp_path / "input.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([str(src), "-o", str(out), *mode_args], tmp_path)
    return proc, out


def convert_mode(tmp_path, source, mode_args):
    proc, out = run_mode(tmp_path, source, mode_args)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def nonblank(text):
    return [l for l in text.split("\n") if l.strip()]


# ---------------------------------------------------------------- CLI flags


def test_both_mode_flags_is_error(tmp_path):
    proc, _ = run_mode(tmp_path, "Hello\n", ["--docusaurus", "--mkdocs"])
    assert proc.returncode == 1
    assert proc.stderr == "Error: choose at most one output mode\n"


def test_both_mode_flags_reverse_order_is_error(tmp_path):
    proc, _ = run_mode(tmp_path, "Hello\n", ["--mkdocs", "--docusaurus"])
    assert proc.returncode == 1
    assert proc.stderr == "Error: choose at most one output mode\n"


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_mode_flag_accepted_and_plain_text_unchanged(tmp_path, flag):
    out = convert_mode(tmp_path, "\\section{Intro}\nHello \\textbf{w}\n", [flag])
    assert nonblank(out) == ["## Intro", "Hello **w**"]


def test_mode_flag_before_input(tmp_path):
    src = tmp_path / "doc.tex"
    src.write_text("\\begin{remarque}\nR\n\\end{remarque}\n", encoding="utf-8")
    proc = run_l2m(["--docusaurus", "doc.tex"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    text = (tmp_path / "doc.md").read_text(encoding="utf-8")
    assert text.strip() == ":::note Remarque:\n\nR\n\n:::"


# ---------------------------------------------------------------- docusaurus


@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_docusaurus_each_env(tmp_path, env, typ, label):
    src = f"\\begin{{{env}}}\nBody text\n\\end{{{env}}}\n"
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    assert out.strip() == f":::{typ} {label}:\n\nBody text\n\n:::"


def test_docusaurus_multiline_content_and_inline_conversion(tmp_path):
    src = (
        "Before\n"
        "\\begin{theoreme}\n"
        "Line \\textbf{one}\n"
        "Line \\emph{two}\n"
        "\\end{theoreme}\n"
        "After\n"
    )
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    lines = out.strip().split("\n")
    i = lines.index(":::tip Theoreme:")
    assert lines[i:i + 6] == [
        ":::tip Theoreme:", "", "Line **one**", "Line _two_", "", ":::",
    ]
    assert nonblank(out)[0] == "Before"
    assert nonblank(out)[-1] == "After"


def test_docusaurus_solution_header(tmp_path):
    src = "\\begin{solution}\nAnswer is 42\n\\end{solution}\n"
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    lines = out.strip().split("\n")
    assert lines[0].startswith(":::tip Solution:")
    assert lines[1:] == ["", "Answer is 42", "", ":::"]


def test_docusaurus_inside_document_body(tmp_path):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{methode}\n"
        "Do it\n"
        "\\end{methode}\n"
        "\\end{document}\n"
    )
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    assert out.strip() == ":::warning Methode:\n\nDo it\n\n:::"


# ---------------------------------------------------------------- mkdocs


@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_mkdocs_each_env(tmp_path, env, typ, label):
    src = f"\\begin{{{env}}}\nBody text\n\\end{{{env}}}\n"
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out.rstrip() == f'!!!{typ} "{label}"\n\n    Body text'


def test_mkdocs_multiline_content_indented(tmp_path):
    src = (
        "\\begin{preuve}\n"
        "First \\textbf{step}\n"
        "Second step\n"
        "\\end{preuve}\n"
    )
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out.rstrip() == '!!!note "Preuve"\n\n    First **step**\n    Second step'


def test_mkdocs_solution(tmp_path):
    src = "\\begin{solution}\nAnswer is 42\n\\end{solution}\n"
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert out.rstrip() == '!!!tip "Solution:"\n\n    Answer is 42'


def test_mkdocs_text_after_block_not_indented(tmp_path):
    src = (
        "Intro\n"
        "\\begin{exemple}\n"
        "Ex\n"
        "\\end{exemple}\n"
        "\n"
        "Outro\n"
    )
    out = convert_mode(tmp_path, src, ["--mkdocs"])
    assert nonblank(out) == ["Intro", '!!!note "Exemple"', "    Ex", "Outro"]


# ---------------------------------------------------------------- plain


@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_plain_removes_wrappers(tmp_path, env, typ, label):
    src = f"Before\n\\begin{{{env}}}\nBody text\n\\end{{{env}}}\nAfter\n"
    out = convert_mode(tmp_path, src, [])
    assert nonblank(out) == ["Before", "Body text", "After"]
    assert "begin" not in out and "end{" not in out
    assert ":::" not in out and "!!!" not in out


def test_plain_single_env_exact(tmp_path):
    src = "\\begin{definition}\nA \\textbf{group} is a set.\n\\end{definition}\n"
    out = convert_mode(tmp_path, src, [])
    assert out.strip() == "A **group** is a set."


def test_plain_solution(tmp_path):
    src = "\\begin{solution}\nAnswer is 42\n\\end{solution}\n"
    out = convert_mode(tmp_path, src, [])
    assert out.strip() == "**Solution:**\n\nAnswer is 42"


def test_plain_solution_multiline(tmp_path):
    src = "\\begin{solution}\nStep 1\nStep 2\n\\end{solution}\n"
    out = convert_mode(tmp_path, src, [])
    assert out.strip() == "**Solution:**\n\nStep 1\nStep 2"


# ---------------------------------------------------------------- unknown


UNKNOWN_SRC = (
    "\\begin{lemma}\n"
    "Some text\n"
    "\\end{lemma}\n"
)


@pytest.mark.parametrize("mode", sorted(MODES))
def test_unknown_env_passthrough(tmp_path, mode):
    out = convert_mode(tmp_path, UNKNOWN_SRC, MODES[mode])
    assert out.strip() == UNKNOWN_SRC.strip()


NESTED_IN_UNKNOWN = (
    "\\begin{cadre}\n"
    "Top\n"
    "\\begin{definition}\n"
    "Inner\n"
    "\\end{definition}\n"
    "\\begin{solution}\n"
    "Sol\n"
    "\\end{solution}\n"
    "\\end{cadre}\n"
)


@pytest.mark.parametrize("mode", sorted(MODES))
def test_unknown_env_passthrough_includes_nested_recognized(tmp_path, mode):
    out = convert_mode(tmp_path, NESTED_IN_UNKNOWN, MODES[mode])
    assert out.strip() == NESTED_IN_UNKNOWN.strip()


@pytest.mark.parametrize("mode", ["docusaurus", "mkdocs"])
def test_case_sensitive_names_not_recognized(tmp_path, mode):
    src = "\\begin{Definition}\nX\n\\end{Definition}\n"
    out = convert_mode(tmp_path, src, MODES[mode])
    assert out.strip() == src.strip()


# ---------------------------------------------------------------- nesting


NESTED_THEOREM = (
    "\\begin{definition}\n"
    "Outer\n"
    "\\begin{exemple}\n"
    "Inner\n"
    "\\end{exemple}\n"
    "\\end{definition}\n"
)


def test_nested_theorem_docusaurus(tmp_path):
    out = convert_mode(tmp_path, NESTED_THEOREM, ["--docusaurus"])
    assert nonblank(out) == [
        ":::tip Definition:", "Outer", ":::note Exemple:", "Inner", ":::", ":::",
    ]
    lines = out.strip().split("\n")
    assert lines[:3] == [":::tip Definition:", "", "Outer"]
    assert lines[-2:] == ["", ":::"]
    i = lines.index(":::note Exemple:")
    assert lines[i:i + 5] == [":::note Exemple:", "", "Inner", "", ":::"]


def test_nested_theorem_mkdocs(tmp_path):
    out = convert_mode(tmp_path, NESTED_THEOREM, ["--mkdocs"])
    assert nonblank(out) == [
        '!!!tip "Definition"',
        "    Outer",
        '    !!!note "Exemple"',
        "        Inner",
    ]
    lines = out.split("\n")
    assert lines[:2] == ['!!!tip "Definition"', ""]


def test_nested_theorem_plain(tmp_path):
    out = convert_mode(tmp_path, NESTED_THEOREM, [])
    assert nonblank(out) == ["Outer", "Inner"]


NESTED_SOLUTION = (
    "\\begin{exemple}\n"
    "Compute 6*7.\n"
    "\\begin{solution}\n"
    "It is 42.\n"
    "\\end{solution}\n"
    "\\end{exemple}\n"
)


def test_nested_solution_plain(tmp_path):
    out = convert_mode(tmp_path, NESTED_SOLUTION, [])
    assert nonblank(out) == ["Compute 6*7.", "**Solution:**", "It is 42."]
    lines = out.strip().split("\n")
    i = lines.index("**Solution:**")
    assert lines[i:i + 3] == ["**Solution:**", "", "It is 42."]


def test_nested_solution_mkdocs(tmp_path):
    out = convert_mode(tmp_path, NESTED_SOLUTION, ["--mkdocs"])
    assert nonblank(out) == [
        '!!!note "Exemple"',
        "    Compute 6*7.",
        '    !!!tip "Solution:"',
        "        It is 42.",
    ]


def test_nested_solution_docusaurus(tmp_path):
    out = convert_mode(tmp_path, NESTED_SOLUTION, ["--docusaurus"])
    nb = nonblank(out)
    assert nb[0] == ":::note Exemple:"
    assert nb[1] == "Compute 6*7."
    assert nb[2].startswith(":::tip Solution:")
    assert nb[3:] == ["It is 42.", ":::", ":::"]


def test_same_env_nested_in_itself_docusaurus(tmp_path):
    src = (
        "\\begin{remarque}\n"
        "A\n"
        "\\begin{remarque}\n"
        "B\n"
        "\\end{remarque}\n"
        "C\n"
        "\\end{remarque}\n"
    )
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    assert nonblank(out) == [
        ":::note Remarque:", "A", ":::note Remarque:", "B", ":::", "C", ":::",
    ]


def test_sequential_blocks_docusaurus(tmp_path):
    src = (
        "\\begin{definition}\n"
        "D\n"
        "\\end{definition}\n"
        "\\begin{solution}\n"
        "S\n"
        "\\end{solution}\n"
    )
    out = convert_mode(tmp_path, src, ["--docusaurus"])
    nb = nonblank(out)
    assert nb[:3] == [":::tip Definition:", "D", ":::"]
    assert nb[3].startswith(":::tip Solution:")
    assert nb[4:] == ["S", ":::"]


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("mode", sorted(MODES))
def test_unterminated_theorem_env(tmp_path, mode):
    src = "\\begin{theoreme}\nNo end here\n"
    proc, _ = run_mode(tmp_path, src, MODES[mode])
    assert proc.returncode == 1
    assert proc.stderr == "Error: unterminated environment 'theoreme'\n"


@pytest.mark.parametrize("mode", sorted(MODES))
def test_unterminated_solution(tmp_path, mode):
    src = "Intro\n\\begin{solution}\nNo end here\n"
    proc, _ = run_mode(tmp_path, src, MODES[mode])
    assert proc.returncode == 1
    assert proc.stderr == "Error: unterminated environment 'solution'\n"


def test_unterminated_with_other_env_end(tmp_path):
    src = "\\begin{exemple}\nX\n\\end{remarque}\n"
    proc, _ = run_mode(tmp_path, src, ["--docusaurus"])
    assert proc.returncode == 1
    assert proc.stderr == "Error: unterminated environment 'exemple'\n"


def test_unterminated_inner_env(tmp_path):
    src = (
        "\\begin{definition}\n"
        "\\begin{preuve}\n"
        "X\n"
        "\\end{definition}\n"
    )
    proc, _ = run_mode(tmp_path, src, ["--mkdocs"])
    assert proc.returncode == 1
    assert proc.stderr.count("\n") == 1
    assert proc.stderr.startswith("Error: unterminated environment '")
