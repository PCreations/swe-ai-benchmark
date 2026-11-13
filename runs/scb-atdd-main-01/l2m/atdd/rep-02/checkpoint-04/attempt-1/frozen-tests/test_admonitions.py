import pytest

from conftest import run_l2m


TABLE = [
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
    """Lines with trailing whitespace removed (blank-line indentation is ignored)."""
    return [l.rstrip() for l in lines(text)]


def nonblank(text):
    return [l for l in text.split("\n") if l.strip()]


def env(name, body):
    return "\\begin{%s}\n%s\n\\end{%s}\n" % (name, body, name)


# ---- CLI flags ----

def test_both_mode_flags_is_error(tmp_path):
    res, out = run_mode(tmp_path, "Hello\n", "--docusaurus", "--mkdocs")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: choose at most one output mode"]


def test_both_mode_flags_reverse_order_is_error(tmp_path):
    res, out = run_mode(tmp_path, "Hello\n", "--mkdocs", "--docusaurus")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: choose at most one output mode"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_mode_flag_accepted_on_plain_text(tmp_path, flag):
    out = convert_mode(tmp_path, "Hello world\n", flag)
    assert out.strip() == "Hello world"


def test_mode_flag_before_input(tmp_path):
    (tmp_path / "a.tex").write_text(env("definition", "Body"), encoding="utf-8")
    res = run_l2m(["--mkdocs", "a.tex"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    out = (tmp_path / "a.md").read_text(encoding="utf-8")
    assert norm(out) == ['!!!tip "Definition"', "", "    Body"]


# ---- Docusaurus ----

@pytest.mark.parametrize("name,typ,label", TABLE)
def test_docusaurus_each_environment(tmp_path, name, typ, label):
    out = convert_mode(tmp_path, env(name, "Content here"), "--docusaurus")
    assert norm(out) == [":::%s %s:" % (typ, label), "", "Content here", "", ":::"]


def test_docusaurus_surrounding_text_and_inner_conversion(tmp_path):
    src = "Before\n\n" + env("theoreme", "A \\textbf{bold} claim") + "\nAfter\n"
    out = convert_mode(tmp_path, src, "--docusaurus")
    nb = nonblank(out)
    assert nb == ["Before", ":::tip Theoreme:", "A **bold** claim", ":::", "After"]
    raw = norm(out)
    i = raw.index(":::tip Theoreme:")
    assert raw[i + 1] == ""
    assert raw[i + 2] == "A **bold** claim"
    assert raw[i + 3] == ""
    assert raw[i + 4] == ":::"


def test_docusaurus_multiline_content(tmp_path):
    out = convert_mode(tmp_path, env("remarque", "Line one\nLine two"), "--docusaurus")
    assert norm(out) == [":::note Remarque:", "", "Line one", "Line two", "", ":::"]


def test_docusaurus_solution(tmp_path):
    out = convert_mode(tmp_path, env("solution", "The answer"), "--docusaurus")
    raw = norm(out)
    assert raw[0].startswith(":::tip Solution:")
    assert raw[1:] == ["", "The answer", "", ":::"]


# ---- MkDocs ----

@pytest.mark.parametrize("name,typ,label", TABLE)
def test_mkdocs_each_environment(tmp_path, name, typ, label):
    out = convert_mode(tmp_path, env(name, "Content here"), "--mkdocs")
    assert norm(out) == ['!!!%s "%s"' % (typ, label), "", "    Content here"]


def test_mkdocs_multiline_content_indented(tmp_path):
    out = convert_mode(tmp_path, env("methode", "Step one\nStep two"), "--mkdocs")
    assert norm(out) == ['!!!warning "Methode"', "", "    Step one", "    Step two"]


def test_mkdocs_content_followed_by_text(tmp_path):
    src = "Intro\n\n" + env("exemple", "Example body") + "\nOutro\n"
    out = convert_mode(tmp_path, src, "--mkdocs")
    nb = nonblank(out)
    assert nb == ["Intro", '!!!note "Exemple"', "    Example body", "Outro"]


def test_mkdocs_solution(tmp_path):
    out = convert_mode(tmp_path, env("solution", "The answer"), "--mkdocs")
    assert norm(out) == ['!!!tip "Solution:"', "", "    The answer"]


# ---- Plain mode ----

@pytest.mark.parametrize("name,typ,label", TABLE)
def test_plain_mode_strips_wrappers(tmp_path, name, typ, label):
    out = convert_mode(tmp_path, "Before\n" + env(name, "Inner text") + "After\n")
    assert nonblank(out) == ["Before", "Inner text", "After"]
    assert "\\begin" not in out and "\\end" not in out
    assert ":::" not in out and "!!!" not in out


def test_plain_mode_solution(tmp_path):
    out = convert_mode(tmp_path, env("solution", "The answer"))
    assert norm(out) == ["**Solution:**", "", "The answer"]


def test_plain_mode_converts_inner_content(tmp_path):
    out = convert_mode(tmp_path, env("definition", "\\emph{word} means x"))
    assert out.strip() == "_word_ means x"


# ---- Unknown environments ----

@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unknown_environment_passthrough(tmp_path, flags):
    src = "\\begin{lemma}\nSome text\n\\end{lemma}\n"
    out = convert_mode(tmp_path, src, *flags)
    assert lines(out) == ["\\begin{lemma}", "Some text", "\\end{lemma}"]


@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unknown_environment_with_nested_recognized_unchanged(tmp_path, flags):
    src = (
        "\\begin{custombox}\n"
        "\\begin{definition}\n"
        "Inner\n"
        "\\end{definition}\n"
        "\\begin{solution}\n"
        "Sol\n"
        "\\end{solution}\n"
        "\\end{custombox}\n"
    )
    out = convert_mode(tmp_path, src, *flags)
    assert lines(out) == [
        "\\begin{custombox}",
        "\\begin{definition}",
        "Inner",
        "\\end{definition}",
        "\\begin{solution}",
        "Sol",
        "\\end{solution}",
        "\\end{custombox}",
    ]


# ---- Nesting ----

def test_mkdocs_nested_theorem_environments(tmp_path):
    src = (
        "\\begin{definition}\n"
        "Outer text\n"
        "\\begin{remarque}\n"
        "Inner text\n"
        "\\end{remarque}\n"
        "\\end{definition}\n"
    )
    out = convert_mode(tmp_path, src, "--mkdocs")
    nb = nonblank(out)
    assert nb == [
        '!!!tip "Definition"',
        "    Outer text",
        '    !!!note "Remarque"',
        "        Inner text",
    ]
    raw = norm(out)
    i = raw.index('    !!!note "Remarque"')
    assert raw[i + 1] == ""


def test_mkdocs_solution_nested_in_exemple(tmp_path):
    src = (
        "\\begin{exemple}\n"
        "Question\n"
        "\\begin{solution}\n"
        "Answer\n"
        "\\end{solution}\n"
        "\\end{exemple}\n"
    )
    out = convert_mode(tmp_path, src, "--mkdocs")
    assert nonblank(out) == [
        '!!!note "Exemple"',
        "    Question",
        '    !!!tip "Solution:"',
        "        Answer",
    ]


def test_docusaurus_nested_environments(tmp_path):
    src = (
        "\\begin{theorem}\n"
        "Claim\n"
        "\\begin{preuve}\n"
        "Proof text\n"
        "\\end{preuve}\n"
        "\\end{theorem}\n"
    )
    out = convert_mode(tmp_path, src, "--docusaurus")
    assert nonblank(out) == [
        ":::tip Theorem:",
        "Claim",
        ":::note Preuve:",
        "Proof text",
        ":::",
        ":::",
    ]


def test_plain_nested_solution_in_exemple(tmp_path):
    src = (
        "\\begin{exemple}\n"
        "Question\n"
        "\\begin{solution}\n"
        "Answer\n"
        "\\end{solution}\n"
        "\\end{exemple}\n"
    )
    out = convert_mode(tmp_path, src)
    assert nonblank(out) == ["Question", "**Solution:**", "Answer"]
    raw = norm(out)
    i = raw.index("**Solution:**")
    assert raw[i + 1] == ""
    assert raw[i + 2] == "Answer"


# ---- Errors ----

@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unterminated_recognized_environment(tmp_path, flags):
    res, out = run_mode(tmp_path, "\\begin{definition}\nText\n", *flags)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: unterminated environment 'definition'"]


def test_unterminated_solution(tmp_path):
    res, out = run_mode(tmp_path, "\\begin{solution}\nText\n", "--mkdocs")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: unterminated environment 'solution'"]


def test_mismatched_end_is_unterminated(tmp_path):
    src = "\\begin{methode}\nText\n\\end{remarque}\n"
    res, out = run_mode(tmp_path, src, "--docusaurus")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: unterminated environment 'methode'"]

