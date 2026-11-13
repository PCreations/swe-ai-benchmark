import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
L2M = ROOT / "l2m.py"
TIMEOUT = 30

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


# ---------- CLI flags ----------

def test_both_flags_error(tmp_path):
    assert_error(tmp_path, "hello\n", "Error: choose at most one output mode",
                 "--docusaurus", "--mkdocs")


def test_both_flags_error_reverse_order(tmp_path):
    assert_error(tmp_path, "hello\n", "Error: choose at most one output mode",
                 "--mkdocs", "--docusaurus")


def test_both_flags_with_output_option(tmp_path):
    (tmp_path / "in.tex").write_text("hello\n", encoding="utf-8")
    res = run(tmp_path, "in.tex", "--docusaurus", "-o", "out.md", "--mkdocs")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: choose at most one output mode"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_flag_accepted_plain_text_unchanged(tmp_path, flag):
    out = convert(tmp_path, "hello \\textbf{world}\n", flag)
    assert lines(out) == ["hello **world**"]


@pytest.mark.parametrize("flag", ["--docusaurus", "--mkdocs"])
def test_flag_with_output_option(tmp_path, flag):
    (tmp_path / "in.tex").write_text(
        "\\begin{definition}\nA\n\\end{definition}\n", encoding="utf-8")
    res = run(tmp_path, "in.tex", flag, "-o", "o.md")
    assert res.returncode == 0, res.stderr
    assert (tmp_path / "o.md").exists()


# ---------- Docusaurus ----------

@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_docusaurus_each_env(tmp_path, env, typ, label):
    src = "\\begin{%s}\nSome content.\n\\end{%s}\n" % (env, env)
    out = convert(tmp_path, src, "--docusaurus")
    assert lines(out) == [":::%s %s:" % (typ, label), "", "Some content.", "", ":::"]


def test_docusaurus_inside_document_with_surrounding_text(tmp_path):
    src = (
        "\\documentclass{article}\n\\begin{document}\n"
        "Before.\n\n\\begin{theoreme}\nThe statement.\n\\end{theoreme}\n\nAfter.\n"
        "\\end{document}\n"
    )
    out = convert(tmp_path, src, "--docusaurus")
    assert nonblank(out) == ["Before.", ":::tip Theoreme:", "The statement.", ":::", "After."]
    ls = lines(out)
    i = ls.index(":::tip Theoreme:")
    assert ls[i:i + 5] == [":::tip Theoreme:", "", "The statement.", "", ":::"]


def test_docusaurus_content_is_converted(tmp_path):
    src = "\\begin{remarque}\nThis is \\textbf{bold}.\n\\end{remarque}\n"
    out = convert(tmp_path, src, "--docusaurus")
    assert lines(out) == [":::note Remarque:", "", "This is **bold**.", "", ":::"]


def test_docusaurus_multiline_content(tmp_path):
    src = "\\begin{methode}\nLine one.\nLine two.\n\\end{methode}\n"
    out = convert(tmp_path, src, "--docusaurus")
    assert lines(out) == [":::warning Methode:", "", "Line one.", "Line two.", "", ":::"]


def test_docusaurus_solution(tmp_path):
    src = "\\begin{solution}\nAnswer is 42.\n\\end{solution}\n"
    out = convert(tmp_path, src, "--docusaurus")
    ls = lines(out)
    assert ls[0].startswith(":::tip Solution:")
    assert ls[1:] == ["", "Answer is 42.", "", ":::"]


def test_docusaurus_nested(tmp_path):
    src = (
        "\\begin{theoreme}\nStatement.\n"
        "\\begin{preuve}\nProof.\n\\end{preuve}\n"
        "\\end{theoreme}\n"
    )
    out = convert(tmp_path, src, "--docusaurus")
    assert nonblank(out) == [
        ":::tip Theoreme:", "Statement.", ":::note Preuve:", "Proof.", ":::", ":::"]


def test_docusaurus_solution_nested_in_exemple(tmp_path):
    src = (
        "\\begin{exemple}\nCompute.\n"
        "\\begin{solution}\nDone.\n\\end{solution}\n"
        "\\end{exemple}\n"
    )
    out = convert(tmp_path, src, "--docusaurus")
    nb = nonblank(out)
    assert nb[0] == ":::note Exemple:"
    assert nb[1] == "Compute."
    assert nb[2].startswith(":::tip Solution:")
    assert nb[3:] == ["Done.", ":::", ":::"]


def test_docusaurus_two_consecutive_blocks(tmp_path):
    src = (
        "\\begin{definition}\nD.\n\\end{definition}\n\n"
        "\\begin{exemple}\nE.\n\\end{exemple}\n"
    )
    out = convert(tmp_path, src, "--docusaurus")
    assert nonblank(out) == [":::tip Definition:", "D.", ":::", ":::note Exemple:", "E.", ":::"]


# ---------- MkDocs ----------

@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_mkdocs_each_env(tmp_path, env, typ, label):
    src = "\\begin{%s}\nSome content.\n\\end{%s}\n" % (env, env)
    out = convert(tmp_path, src, "--mkdocs")
    assert lines(out) == ['!!!%s "%s"' % (typ, label), "", "    Some content."]


def test_mkdocs_multiline_content(tmp_path):
    src = "\\begin{propriete}\nLine one.\nLine two.\n\\end{propriete}\n"
    out = convert(tmp_path, src, "--mkdocs")
    assert lines(out) == ['!!!tip "Propriete"', "", "    Line one.", "    Line two."]


def test_mkdocs_content_is_converted(tmp_path):
    src = "\\begin{definition}\nAn \\emph{object}.\n\\end{definition}\n"
    out = convert(tmp_path, src, "--mkdocs")
    assert lines(out) == ['!!!tip "Definition"', "", "    An _object_."]


def test_mkdocs_with_surrounding_text(tmp_path):
    src = "Before.\n\n\\begin{remarque}\nNote.\n\\end{remarque}\n\nAfter.\n"
    out = convert(tmp_path, src, "--mkdocs")
    assert nonblank(out) == ["Before.", '!!!note "Remarque"', "    Note.", "After."]


def test_mkdocs_solution(tmp_path):
    src = "\\begin{solution}\nAnswer is 42.\n\\end{solution}\n"
    out = convert(tmp_path, src, "--mkdocs")
    ls = lines(out)
    assert ls[0].startswith('!!!tip "Solution')
    assert ls[0].endswith('"')
    assert ls[1:] == ["", "    Answer is 42."]


def test_mkdocs_nested(tmp_path):
    src = (
        "\\begin{theoreme}\nStatement.\n"
        "\\begin{preuve}\nProof.\n\\end{preuve}\n"
        "\\end{theoreme}\n"
    )
    out = convert(tmp_path, src, "--mkdocs")
    assert nonblank(out) == [
        '!!!tip "Theoreme"', "    Statement.", '    !!!note "Preuve"', "        Proof."]


def test_mkdocs_solution_nested_in_exemple(tmp_path):
    src = (
        "\\begin{exemple}\nCompute.\n"
        "\\begin{solution}\nDone.\n\\end{solution}\n"
        "\\end{exemple}\n"
    )
    out = convert(tmp_path, src, "--mkdocs")
    nb = nonblank(out)
    assert nb[0] == '!!!note "Exemple"'
    assert nb[1] == "    Compute."
    assert nb[2].startswith('    !!!tip "Solution')
    assert nb[3:] == ["        Done."]


# ---------- Plain ----------

@pytest.mark.parametrize("env,typ,label", THEOREM_ENVS)
def test_plain_each_env_unwrapped(tmp_path, env, typ, label):
    src = "\\begin{%s}\nSome content.\n\\end{%s}\n" % (env, env)
    out = convert(tmp_path, src)
    assert lines(out) == ["Some content."]


def test_plain_unwrap_with_surrounding_text(tmp_path):
    src = "Before.\n\n\\begin{theoreme}\nThe \\textbf{statement}.\n\\end{theoreme}\n\nAfter.\n"
    out = convert(tmp_path, src)
    assert nonblank(out) == ["Before.", "The **statement**.", "After."]
    assert "begin" not in out and "end{" not in out


def test_plain_solution(tmp_path):
    src = "\\begin{solution}\nAnswer is 42.\n\\end{solution}\n"
    out = convert(tmp_path, src)
    assert lines(out) == ["**Solution:**", "", "Answer is 42."]


def test_plain_nested(tmp_path):
    src = (
        "\\begin{exemple}\nCompute.\n"
        "\\begin{solution}\nDone.\n\\end{solution}\n"
        "\\end{exemple}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["Compute.", "**Solution:**", "Done."]
    ls = lines(out)
    i = ls.index("**Solution:**")
    assert ls[i + 1] == ""


def test_plain_nested_theorem_envs(tmp_path):
    src = (
        "\\begin{theoreme}\nStatement.\n"
        "\\begin{preuve}\nProof.\n\\end{preuve}\n"
        "\\end{theoreme}\n"
    )
    out = convert(tmp_path, src)
    assert nonblank(out) == ["Statement.", "Proof."]


# ---------- Unknown environments ----------

@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unknown_env_passthrough(tmp_path, flags):
    src = "\\begin{lemme}\nSome content.\n\\end{lemme}\n"
    out = convert(tmp_path, src, *flags)
    assert lines(out) == ["\\begin{lemme}", "Some content.", "\\end{lemme}"]


@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unknown_env_case_sensitive(tmp_path, flags):
    src = "\\begin{Definition}\nX.\n\\end{Definition}\n"
    out = convert(tmp_path, src, *flags)
    assert lines(out) == ["\\begin{Definition}", "X.", "\\end{Definition}"]


@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unknown_env_with_nested_recognized_unchanged(tmp_path, flags):
    src = (
        "\\begin{probleme}\nQuestion.\n"
        "\\begin{solution}\nAnswer.\n\\end{solution}\n"
        "\\begin{definition}\nDef.\n\\end{definition}\n"
        "\\end{probleme}\n"
    )
    out = convert(tmp_path, src, *flags)
    assert lines(out) == [
        "\\begin{probleme}", "Question.",
        "\\begin{solution}", "Answer.", "\\end{solution}",
        "\\begin{definition}", "Def.", "\\end{definition}",
        "\\end{probleme}",
    ]


def test_unknown_env_alongside_recognized(tmp_path):
    src = (
        "\\begin{lemme}\nL.\n\\end{lemme}\n\n"
        "\\begin{definition}\nD.\n\\end{definition}\n"
    )
    out = convert(tmp_path, src, "--docusaurus")
    assert nonblank(out) == [
        "\\begin{lemme}", "L.", "\\end{lemme}", ":::tip Definition:", "D.", ":::"]


# ---------- Errors ----------

@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unterminated_theorem_env(tmp_path, flags):
    assert_error(tmp_path, "\\begin{theoreme}\nNo end.\n",
                 "Error: unterminated environment 'theoreme'", *flags)


@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",)])
def test_unterminated_solution(tmp_path, flags):
    assert_error(tmp_path, "\\begin{solution}\nNo end.\n",
                 "Error: unterminated environment 'solution'", *flags)


def test_unterminated_mismatched_end_name(tmp_path):
    assert_error(tmp_path, "\\begin{definition}\nX.\n\\end{definitions}\n",
                 "Error: unterminated environment 'definition'", "--docusaurus")


def test_unterminated_inside_document(tmp_path):
    src = "\\begin{document}\n\\begin{remarque}\nX.\n\\end{document}\n"
    assert_error(tmp_path, src, "Error: unterminated environment 'remarque'", "--mkdocs")


def test_unterminated_no_output_file_written(tmp_path):
    (tmp_path / "in.tex").write_text("\\begin{methode}\nX.\n", encoding="utf-8")
    res = run(tmp_path, "in.tex")
    assert res.returncode == 1
    assert not (tmp_path / "in.md").exists()
