from conftest import run_l2m


def doc(preamble, body):
    return (
        "\\documentclass{article}\n"
        + preamble
        + "\\begin{document}\n"
        + body
        + "\\end{document}\n"
    )


def content_lines(text):
    return [l.strip() for l in text.strip("\n").split("\n") if l.strip()]


def run_error(tmp_path, source):
    src = tmp_path / "bad.tex"
    src.write_text(source, encoding="utf-8")
    return run_l2m([src, "-o", tmp_path / "out" / "bad.md"], cwd=tmp_path)


# ---- macro expansion ----

def test_def_macro_expanded_in_body(convert):
    out = convert(doc("\\def\\R{\\mathbb{R}}\n", "Let $x \\in \\R$ hold.\n"))
    assert out.strip() == "Let $x \\in \\mathbb{R}$ hold."


def test_newcommand_macro_expanded_in_body(convert):
    out = convert(doc("\\newcommand{\\name}{Alice}\n", "Hello \\name today.\n"))
    assert out.strip() == "Hello Alice today."


def test_macro_definitions_not_in_output(convert):
    out = convert(doc("\\def\\foo{bar}\n\\newcommand{\\baz}{qux}\n", "\\foo \\baz\n"))
    assert "\\def" not in out
    assert "\\newcommand" not in out
    assert out.strip() == "bar qux"


def test_macro_expanded_multiple_times(convert):
    out = convert(doc("\\def\\N{\\mathbb{N}}\n", "$\\N$ and $\\N$\n"))
    assert out.strip() == "$\\mathbb{N}$ and $\\mathbb{N}$"


def test_macro_shared_prefix_no_partial_match(convert):
    out = convert(doc("\\def\\R{X}\n", "Keep \\Rset and use \\R here.\n"))
    assert out.strip() == "Keep \\Rset and use X here."


def test_macros_with_shared_prefix_both_defined(convert):
    out = convert(doc(
        "\\newcommand{\\ab}{ONE}\n\\newcommand{\\abc}{TWO}\n",
        "\\abc then \\ab\n",
    ))
    assert out.strip() == "TWO then ONE"


def test_parameterized_newcommand_ignored(convert):
    out = convert(doc(
        "\\newcommand{\\vect}[1]{\\mathbf{#1}}\n\\def\\K{kay}\n",
        "$\\vect{v}$ \\K\n",
    ))
    assert out.strip() == "$\\vect{v}$ kay"


def test_macro_chain_expanded_fully(convert):
    out = convert(doc(
        "\\def\\first{\\second}\n\\def\\second{\\third}\n\\def\\third{done}\n",
        "Result: \\first\n",
    ))
    assert out.strip() == "Result: done"


def test_macro_chain_order_independent(convert):
    out = convert(doc(
        "\\newcommand{\\outer}{[\\inner]}\n\\newcommand{\\inner}{core}\n",
        "\\outer\n",
    ))
    assert out.strip() == "[core]"


def test_no_document_env_no_macro_extraction(convert):
    src = "\\def\\foo{bar}\nUse \\foo here.\n"
    out = convert(src)
    assert "bar here" not in out
    assert "\\foo here." in out


def test_macro_used_in_preamble_only_does_not_matter(convert):
    out = convert(doc("\\def\\T{Title}\n\\title{\\T}\n", "Body only\n"))
    assert out.strip() == "Body only"


def test_expanded_content_is_converted(convert):
    out = convert(doc("\\def\\imp{\\textbf{key}}\n", "This is \\imp.\n"))
    assert out.strip() == "This is **key**."


def test_expanded_content_section(convert):
    out = convert(doc("\\newcommand{\\intro}{\\section{Intro}}\n", "\\intro\n"))
    assert out.strip() == "## Intro"


def test_cyclic_macro_error(tmp_path):
    src = doc("\\def\\aa{\\bb}\n\\def\\bb{\\aa}\n", "Text \\aa\n")
    res = run_error(tmp_path, src)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cyclic macro definition"]


def test_self_referencing_macro_error(tmp_path):
    src = doc("\\newcommand{\\loop}{x\\loop}\n", "Text\n")
    res = run_error(tmp_path, src)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cyclic macro definition"]


def test_three_way_cycle_error(tmp_path):
    src = doc(
        "\\def\\pa{\\pb}\n\\newcommand{\\pb}{\\pc}\n\\def\\pc{\\pa}\n",
        "Body \\pa\n",
    )
    res = run_error(tmp_path, src)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: cyclic macro definition"]


# ---- includegraphics ----

def test_includegraphics_basic(convert):
    out = convert("\\includegraphics{figs/plot.png}\n")
    assert out.strip() == "![image](figs/plot.png)"


def test_includegraphics_with_options(convert):
    out = convert("See \\includegraphics[width=0.5\\textwidth]{img/a.pdf} here\n")
    assert out.strip() == "See ![image](img/a.pdf) here"


def test_includegraphics_multiple(convert):
    out = convert("\\includegraphics{a.png} \\includegraphics[scale=2]{b.png}\n")
    assert out.strip() == "![image](a.png) ![image](b.png)"


def test_includegraphics_missing_path_error(tmp_path):
    res = run_error(tmp_path, "Figure \\includegraphics here\n")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: malformed includegraphics command"]


def test_includegraphics_unclosed_brace_error(tmp_path):
    res = run_error(tmp_path, "\\includegraphics[width=3cm]{pic.png\n")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: malformed includegraphics command"]


def test_includegraphics_from_macro(convert):
    out = convert(doc("\\def\\logo{\\includegraphics{logo.svg}}\n", "\\logo\n"))
    assert out.strip() == "![image](logo.svg)"


# ---- environment unwrapping ----

def test_multicols_unwrapped(convert):
    src = "\\begin{multicols}{2}\nLeft text\nRight text\n\\end{multicols}\n"
    out = convert(src)
    assert "multicols" not in out
    assert "\\begin" not in out and "\\end" not in out
    assert content_lines(out) == ["Left text", "Right text"]


def test_minipage_unwrapped(convert):
    src = "\\begin{minipage}{0.45\\textwidth}\nInside \\textbf{box}\n\\end{minipage}\n"
    out = convert(src)
    assert "minipage" not in out
    assert "textwidth" not in out
    assert content_lines(out) == ["Inside **box**"]


def test_parbox_unwrapped(convert):
    out = convert("A \\parbox{3cm}{boxed words} B\n")
    assert out.strip() == "A boxed words B"


def test_parbox_nested_braces(convert):
    out = convert("\\parbox{0.5\\linewidth}{has \\emph{nested} text}\n")
    assert out.strip() == "has _nested_ text"


def test_parbox_missing_content_error(tmp_path):
    res = run_error(tmp_path, "Text \\parbox{3cm} more\n")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: malformed parbox command"]


def test_parbox_no_args_error(tmp_path):
    res = run_error(tmp_path, "Text \\parbox here\n")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: malformed parbox command"]


def test_parbox_unclosed_content_error(tmp_path):
    res = run_error(tmp_path, "\\parbox{2cm}{unterminated\n")
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: malformed parbox command"]


def test_minipage_inside_multicols(convert):
    src = (
        "\\begin{multicols}{3}\n"
        "\\begin{minipage}{4cm}\n"
        "Deep content\n"
        "\\end{minipage}\n"
        "\\end{multicols}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["Deep content"]


# ---- \np ----

def test_np_plain_text(convert):
    out = convert("Population is \\np{12345} people.\n")
    assert out.strip() == "Population is 12345 people."


def test_np_inline_math(convert):
    out = convert("Value $x = \\np{3.14159}$ approx.\n")
    assert out.strip() == "Value $x = 3.14159$ approx."


def test_np_multiple(convert):
    out = convert("\\np{1000} and \\np{2000}\n")
    assert out.strip() == "1000 and 2000"


def test_np_prefix_not_matched(convert):
    out = convert("\\npx{5} stays\n")
    assert out.strip() == "\\npx{5} stays"


# ---- integrated ----

def test_integrated_document(convert):
    src = doc(
        "\\newcommand{\\figpath}{img/fig1.png}\n"
        "\\def\\RR{\\mathbb{R}}\n"
        "\\newcommand{\\vect}[1]{\\mathbf{#1}}\n",
        "\\section{Results}\n"
        "\\begin{multicols}{2}\n"
        "We have \\np{42} samples in $\\RR$.\n"
        "\\parbox{4cm}{\\includegraphics[width=4cm]{\\figpath}}\n"
        "\\end{multicols}\n",
    )
    out = convert(src)
    assert content_lines(out) == [
        "## Results",
        "We have 42 samples in $\\mathbb{R}$.",
        "![image](img/fig1.png)",
    ]
