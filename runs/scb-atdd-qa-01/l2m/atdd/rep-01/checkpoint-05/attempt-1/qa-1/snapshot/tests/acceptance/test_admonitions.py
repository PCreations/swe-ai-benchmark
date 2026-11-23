import pytest

from conftest import content_lines, run_l2m

ENVS = [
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


def convert_mode(tmp_path, source, *flags):
    src = tmp_path / "doc.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out, *flags], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def block(lines, start_marker):
    """Return the list of lines from the one equal to start_marker onward."""
    assert start_marker in lines, lines
    return lines[lines.index(start_marker):]


# ---------------------------------------------------------------- CLI flags


def test_both_mode_flags_is_error(tmp_path):
    src = tmp_path / "doc.tex"
    src.write_text("Hello\n", encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out, "--docusaurus", "--mkdocs"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: choose at most one output mode"]


def test_both_mode_flags_reverse_order_is_error(tmp_path):
    src = tmp_path / "doc.tex"
    src.write_text("Hello\n", encoding="utf-8")
    proc = run_l2m(["--mkdocs", src, "--docusaurus"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: choose at most one output mode"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_mode_flag_accepted_without_environments(tmp_path, flag):
    text = convert_mode(tmp_path, "\\section{Intro}\nHello\n", flag)
    assert content_lines(text) == ["## Intro", "Hello"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_mode_flag_before_input_with_default_output(tmp_path, flag):
    (tmp_path / "notes.tex").write_text("Body\n", encoding="utf-8")
    proc = run_l2m([flag, "notes.tex"], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "notes.md").read_text(encoding="utf-8").strip() == "Body"


# ---------------------------------------------------------------- Docusaurus


@pytest.mark.parametrize("env,typ,label", ENVS)
def test_docusaurus_each_environment(tmp_path, env, typ, label):
    src = "\\begin{%s}\nSome content here.\n\\end{%s}\n" % (env, env)
    text = convert_mode(tmp_path, src, "--docusaurus")
    lines = text.strip("\n").splitlines()
    assert lines == [":::%s %s:" % (typ, label), "", "Some content here.", "", ":::"]


def test_docusaurus_multiline_content_and_surrounding_text(tmp_path):
    src = (
        "Before text.\n\n"
        "\\begin{theoreme}\n"
        "Line one with $x^2$.\n"
        "Line \\textbf{two}.\n"
        "\\end{theoreme}\n\n"
        "After text.\n"
    )
    text = convert_mode(tmp_path, src, "--docusaurus")
    lines = text.splitlines()
    assert content_lines(text) == [
        "Before text.",
        ":::tip Theoreme:",
        "Line one with $x^2$.",
        "Line **two**.",
        ":::",
        "After text.",
    ]
    b = block(lines, ":::tip Theoreme:")
    assert b[:6] == [
        ":::tip Theoreme:",
        "",
        "Line one with $x^2$.",
        "Line **two**.",
        "",
        ":::",
    ]


def test_docusaurus_solution(tmp_path):
    src = "\\begin{solution}\nThe answer is 42.\n\\end{solution}\n"
    text = convert_mode(tmp_path, src, "--docusaurus")
    lines = text.strip("\n").splitlines()
    assert lines[0].startswith(":::tip Solution:")
    assert lines[1:] == ["", "The answer is 42.", "", ":::"]


def test_docusaurus_display_math_inside(tmp_path):
    src = "\\begin{definition}\nLet\n\\[ f(x)=x \\]\n\\end{definition}\n"
    text = convert_mode(tmp_path, src, "--docusaurus")
    assert content_lines(text) == [
        ":::tip Definition:", "Let", "$$", "f(x)=x", "$$", ":::",
    ]


# ---------------------------------------------------------------- MkDocs


@pytest.mark.parametrize("env,typ,label", ENVS)
def test_mkdocs_each_environment(tmp_path, env, typ, label):
    src = "\\begin{%s}\nSome content here.\n\\end{%s}\n" % (env, env)
    text = convert_mode(tmp_path, src, "--mkdocs")
    lines = text.strip("\n").splitlines()
    assert lines == ['!!!%s "%s"' % (typ, label), "", "    Some content here."]


def test_mkdocs_multiline_content_indented(tmp_path):
    src = (
        "Intro.\n\n"
        "\\begin{methode}\n"
        "Step one.\n"
        "Step \\emph{two}.\n"
        "\\end{methode}\n\n"
        "Outro.\n"
    )
    text = convert_mode(tmp_path, src, "--mkdocs")
    lines = text.splitlines()
    b = block(lines, '!!!warning "Methode"')
    assert b[:4] == [
        '!!!warning "Methode"',
        "",
        "    Step one.",
        "    Step _two_.",
    ]
    assert lines[0] == "Intro."
    assert [ln for ln in b[4:] if ln.strip()] == ["Outro."]
    assert "Outro." in lines and not any(ln.startswith(" ") and "Outro" in ln for ln in lines)


def test_mkdocs_solution(tmp_path):
    src = "\\begin{solution}\nThe answer is 42.\n\\end{solution}\n"
    text = convert_mode(tmp_path, src, "--mkdocs")
    lines = text.strip("\n").splitlines()
    assert lines == ['!!!tip "Solution:"', "", "    The answer is 42."]


def test_mkdocs_display_math_indented(tmp_path):
    src = "\\begin{exemple}\n\\[ a+b \\]\n\\end{exemple}\n"
    text = convert_mode(tmp_path, src, "--mkdocs")
    lines = text.strip("\n").splitlines()
    assert lines == ['!!!note "Exemple"', "", "    $$", "    a+b", "    $$"]


# ---------------------------------------------------------------- Plain mode


@pytest.mark.parametrize("env,typ,label", ENVS)
def test_plain_strips_wrapper(tmp_path, env, typ, label):
    src = "Before.\n\n\\begin{%s}\nInner text.\n\\end{%s}\n\nAfter.\n" % (env, env)
    text = convert_mode(tmp_path, src)
    assert content_lines(text) == ["Before.", "Inner text.", "After."]
    assert "\\begin" not in text and "\\end" not in text
    assert ":::" not in text and "!!!" not in text


def test_plain_solution_has_bold_heading(tmp_path):
    src = "\\begin{solution}\nThe answer is 42.\n\\end{solution}\n"
    text = convert_mode(tmp_path, src)
    lines = text.strip("\n").splitlines()
    assert lines == ["**Solution:**", "", "The answer is 42."]


def test_plain_multiline_content(tmp_path):
    src = "\\begin{remarque}\nFirst \\textbf{bold}.\nSecond.\n\\end{remarque}\n"
    text = convert_mode(tmp_path, src)
    assert content_lines(text) == ["First **bold**.", "Second."]


# ---------------------------------------------------------------- Unknown


UNKNOWN_SRC = (
    "\\begin{foobar}\n"
    "Hello there.\n"
    "\\end{foobar}\n"
)


@pytest.mark.parametrize("flags", [[], ["--docusaurus"], ["--mkdocs"]])
def test_unknown_environment_passthrough(tmp_path, flags):
    text = convert_mode(tmp_path, UNKNOWN_SRC, *flags)
    assert content_lines(text) == ["\\begin{foobar}", "Hello there.", "\\end{foobar}"]


@pytest.mark.parametrize("flags", [[], ["--docusaurus"], ["--mkdocs"]])
def test_unknown_environment_with_nested_recognized_passthrough(tmp_path, flags):
    src = (
        "\\begin{exercise}\n"
        "Question.\n"
        "\\begin{solution}\n"
        "Answer.\n"
        "\\end{solution}\n"
        "\\begin{definition}\n"
        "Def.\n"
        "\\end{definition}\n"
        "\\end{exercise}\n"
    )
    text = convert_mode(tmp_path, src, *flags)
    assert content_lines(text) == [
        "\\begin{exercise}",
        "Question.",
        "\\begin{solution}",
        "Answer.",
        "\\end{solution}",
        "\\begin{definition}",
        "Def.",
        "\\end{definition}",
        "\\end{exercise}",
    ]


def test_similar_name_not_recognized(tmp_path):
    src = "\\begin{definitionx}\nText.\n\\end{definitionx}\n"
    text = convert_mode(tmp_path, src, "--docusaurus")
    assert content_lines(text) == ["\\begin{definitionx}", "Text.", "\\end{definitionx}"]


# ---------------------------------------------------------------- Nesting


NESTED_SOLUTION = (
    "\\begin{exemple}\n"
    "Compute.\n"
    "\\begin{solution}\n"
    "Result.\n"
    "\\end{solution}\n"
    "\\end{exemple}\n"
)


def test_nested_solution_docusaurus(tmp_path):
    text = convert_mode(tmp_path, NESTED_SOLUTION, "--docusaurus")
    cl = content_lines(text)
    assert cl[0] == ":::note Exemple:"
    assert cl[1] == "Compute."
    assert cl[2].startswith(":::tip Solution:")
    assert cl[3:] == ["Result.", ":::", ":::"]
    assert "\\begin" not in text and "\\end" not in text


def test_nested_solution_mkdocs(tmp_path):
    text = convert_mode(tmp_path, NESTED_SOLUTION, "--mkdocs")
    lines = text.strip("\n").splitlines()
    nonblank = [ln for ln in lines if ln.strip()]
    assert nonblank == [
        '!!!note "Exemple"',
        "    Compute.",
        '    !!!tip "Solution:"',
        "        Result.",
    ]
    assert lines[0] == '!!!note "Exemple"'
    assert lines[1] == ""
    i = lines.index('    !!!tip "Solution:"')
    assert lines[i + 1].strip() == ""
    assert lines[i + 2] == "        Result."


def test_nested_solution_plain(tmp_path):
    text = convert_mode(tmp_path, NESTED_SOLUTION)
    lines = text.splitlines()
    assert content_lines(text) == ["Compute.", "**Solution:**", "Result."]
    i = lines.index("**Solution:**")
    assert lines[i + 1] == ""
    assert lines[i + 2] == "Result."


NESTED_THEOREMS = (
    "\\begin{theorem}\n"
    "Statement.\n"
    "\\begin{preuve}\n"
    "Proof body.\n"
    "\\end{preuve}\n"
    "\\end{theorem}\n"
)


def test_nested_theorems_docusaurus(tmp_path):
    text = convert_mode(tmp_path, NESTED_THEOREMS, "--docusaurus")
    assert content_lines(text) == [
        ":::tip Theorem:",
        "Statement.",
        ":::note Preuve:",
        "Proof body.",
        ":::",
        ":::",
    ]


def test_nested_theorems_mkdocs(tmp_path):
    text = convert_mode(tmp_path, NESTED_THEOREMS, "--mkdocs")
    nonblank = [ln for ln in text.splitlines() if ln.strip()]
    assert nonblank == [
        '!!!tip "Theorem"',
        "    Statement.",
        '    !!!note "Preuve"',
        "        Proof body.",
    ]


def test_nested_theorems_plain(tmp_path):
    text = convert_mode(tmp_path, NESTED_THEOREMS)
    assert content_lines(text) == ["Statement.", "Proof body."]


def test_nested_same_environment_name(tmp_path):
    src = (
        "\\begin{remarque}\n"
        "Outer.\n"
        "\\begin{remarque}\n"
        "Inner.\n"
        "\\end{remarque}\n"
        "Outer tail.\n"
        "\\end{remarque}\n"
    )
    text = convert_mode(tmp_path, src, "--mkdocs")
    nonblank = [ln for ln in text.splitlines() if ln.strip()]
    assert nonblank == [
        '!!!note "Remarque"',
        "    Outer.",
        '    !!!note "Remarque"',
        "        Inner.",
        "    Outer tail.",
    ]


def test_sequential_environments_docusaurus(tmp_path):
    src = (
        "\\begin{definition}\nA.\n\\end{definition}\n\n"
        "\\begin{exemple}\nB.\n\\end{exemple}\n"
    )
    text = convert_mode(tmp_path, src, "--docusaurus")
    assert content_lines(text) == [
        ":::tip Definition:", "A.", ":::",
        ":::note Exemple:", "B.", ":::",
    ]


def test_inside_document_body_with_preamble(tmp_path):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\begin{propriete}\n"
        "Prop.\n"
        "\\end{propriete}\n"
        "\\end{document}\n"
    )
    text = convert_mode(tmp_path, src, "--docusaurus")
    assert content_lines(text) == [":::tip Propriete:", "Prop.", ":::"]


# ---------------------------------------------------------------- Errors


@pytest.mark.parametrize("flags", [[], ["--docusaurus"], ["--mkdocs"]])
def test_unterminated_recognized_environment(tmp_path, flags):
    src = tmp_path / "doc.tex"
    src.write_text("\\begin{definition}\nNo end.\n", encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out, *flags], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: unterminated environment 'definition'"]


def test_unterminated_solution(tmp_path):
    src = tmp_path / "doc.tex"
    src.write_text("\\begin{solution}\nNo end.\n", encoding="utf-8")
    proc = run_l2m([src, "-o", tmp_path / "out.md", "--mkdocs"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: unterminated environment 'solution'"]


def test_mismatched_end_is_unterminated(tmp_path):
    src = tmp_path / "doc.tex"
    src.write_text(
        "\\begin{theoreme}\nText.\n\\end{theorem}\n", encoding="utf-8")
    proc = run_l2m([src, "-o", tmp_path / "out.md", "--docusaurus"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: unterminated environment 'theoreme'"]


def test_unterminated_inner_environment(tmp_path):
    src = tmp_path / "doc.tex"
    src.write_text(
        "\\begin{exemple}\nA.\n\\begin{solution}\nB.\n\\end{exemple}\n",
        encoding="utf-8",
    )
    proc = run_l2m([src, "-o", tmp_path / "out.md"], cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: unterminated environment 'solution'"]
