from conftest import content_lines, run_l2m


def doc(preamble, body):
    return (
        "\\documentclass{article}\n"
        + preamble
        + "\\begin{document}\n"
        + body
        + "\\end{document}\n"
    )


def run_error(tmp_path, source):
    src = tmp_path / "doc.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out], cwd=tmp_path)
    return proc, out


# ---------- macro expansion ----------

def test_def_macro_expanded(convert):
    out = convert(doc("\\def\\proj{Apollo}\n", "Project \\proj is great\n"))
    assert content_lines(out) == ["Project Apollo is great"]


def test_newcommand_macro_expanded(convert):
    out = convert(doc("\\newcommand{\\org}{ACME Corp}\n", "Welcome to \\org.\n"))
    assert content_lines(out) == ["Welcome to ACME Corp."]


def test_preamble_definitions_not_in_output(convert):
    out = convert(doc("\\def\\a{X}\n\\newcommand{\\b}{Y}\n", "Body\n"))
    assert content_lines(out) == ["Body"]


def test_macro_used_multiple_times(convert):
    out = convert(doc("\\def\\x{Z}\n", "\\x and \\x\n\\x\n"))
    assert content_lines(out) == ["Z and Z", "Z"]


def test_macro_exact_name_no_prefix_match(convert):
    src = doc(
        "\\def\\foo{ONE}\n\\newcommand{\\foobar}{TWO}\n",
        "\\foo then \\foobar\n",
    )
    out = convert(src)
    assert content_lines(out) == ["ONE then TWO"]


def test_macro_prefix_of_undefined_command_not_replaced(convert):
    out = convert(doc("\\def\\ab{Q}\n", "Keep \\abc here and \\ab\n"))
    assert content_lines(out) == ["Keep \\abc here and Q"]


def test_parameterized_newcommand_ignored(convert):
    src = doc(
        "\\newcommand{\\vect}[1]{\\mathbf{#1}}\n",
        "Vector \\vect{v} here\n",
    )
    out = convert(src)
    assert content_lines(out) == ["Vector \\vect{v} here"]


def test_parameterized_ignored_but_param_free_expanded(convert):
    src = doc(
        "\\newcommand{\\vect}[1]{\\mathbf{#1}}\n\\newcommand{\\nm}{Name}\n",
        "\\nm and \\vect{v}\n",
    )
    out = convert(src)
    assert content_lines(out) == ["Name and \\vect{v}"]


def test_macro_chain_expanded_fully(convert):
    src = doc(
        "\\def\\a{\\b}\n\\def\\b{\\c}\n\\newcommand{\\c}{final}\n",
        "Value: \\a\n",
    )
    out = convert(src)
    assert content_lines(out) == ["Value: final"]


def test_macro_chain_defined_in_reverse_order(convert):
    src = doc(
        "\\newcommand{\\inner}{core}\n\\newcommand{\\outer}{[\\inner]}\n",
        "\\outer\n",
    )
    out = convert(src)
    assert content_lines(out) == ["[core]"]


def test_macro_expansion_then_converted(convert):
    src = doc("\\newcommand{\\hl}{\\textbf{Important}}\n", "This is \\hl text\n")
    out = convert(src)
    assert content_lines(out) == ["This is **Important** text"]


def test_macro_expanding_to_section(convert):
    src = doc("\\def\\intro{\\section{Intro}}\n", "\\intro\nText\n")
    out = convert(src)
    assert content_lines(out) == ["## Intro", "Text"]


def test_no_begin_document_no_macro_extraction(convert):
    src = "\\def\\x{Y}\nUse \\x here\n"
    out = convert(src)
    assert "Use \\x here" in out
    assert "Use Y here" not in out


def test_macro_definition_in_body_not_extracted(convert):
    src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Use \\zz here\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert content_lines(out) == ["Use \\zz here"]


def test_commented_macro_definition_ignored(convert):
    src = doc("% \\def\\x{Y}\n", "Use \\x here\n")
    out = convert(src)
    assert content_lines(out) == ["Use \\x here"]


def test_macro_inside_inline_math(convert):
    src = doc("\\newcommand{\\R}{\\mathbb{R}}\n", "Let $x \\in \\R$ be real\n")
    out = convert(src)
    assert content_lines(out) == ["Let $x \\in \\mathbb{R}$ be real"]


def test_macro_does_not_replace_mathbb_prefix_after_expansion(convert):
    # '\Re' shares a prefix with \R and must not be touched.
    src = doc("\\def\\R{REAL}\n", "\\Re and \\R\n")
    out = convert(src)
    assert content_lines(out) == ["\\Re and REAL"]


def test_cyclic_macro_two_nodes_errors(tmp_path):
    proc, out = run_error(tmp_path, doc("\\def\\a{\\b}\n\\def\\b{\\a}\n", "\\a\n"))
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: cyclic macro definition"]


def test_cyclic_macro_self_reference_errors(tmp_path):
    proc, out = run_error(
        tmp_path, doc("\\newcommand{\\loop}{x\\loop}\n", "Go \\loop\n")
    )
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: cyclic macro definition"]


def test_cyclic_macro_three_nodes_mixed_forms_errors(tmp_path):
    pre = "\\def\\a{\\b}\n\\newcommand{\\b}{\\c}\n\\def\\c{\\a}\n"
    proc, out = run_error(tmp_path, doc(pre, "Start \\a end\n"))
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: cyclic macro definition"]


# ---------- includegraphics ----------

def test_includegraphics_simple(convert):
    out = convert("\\includegraphics{figs/plot.png}\n")
    assert content_lines(out) == ["![image](figs/plot.png)"]


def test_includegraphics_with_options(convert):
    out = convert("\\includegraphics[width=0.5\\textwidth]{img/a.pdf}\n")
    assert content_lines(out) == ["![image](img/a.pdf)"]


def test_includegraphics_inline_in_text(convert):
    out = convert("See \\includegraphics[scale=2]{x.jpg} here\n")
    assert content_lines(out) == ["See ![image](x.jpg) here"]


def test_includegraphics_in_body(convert):
    out = convert(doc("", "Figure:\n\\includegraphics{pic.png}\n"))
    assert content_lines(out) == ["Figure:", "![image](pic.png)"]


def test_includegraphics_via_macro(convert):
    out = convert(doc("\\newcommand{\\logo}{\\includegraphics{logo.png}}\n", "\\logo\n"))
    assert content_lines(out) == ["![image](logo.png)"]


def test_includegraphics_missing_path_errors(tmp_path):
    proc, out = run_error(tmp_path, "Text \\includegraphics here\n")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed includegraphics command"]


def test_includegraphics_unclosed_brace_errors(tmp_path):
    proc, out = run_error(tmp_path, "\\includegraphics{pic.png\n")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed includegraphics command"]


def test_includegraphics_options_without_path_errors(tmp_path):
    proc, out = run_error(tmp_path, "\\includegraphics[width=3cm]\n")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed includegraphics command"]


# ---------- environment unwrapping ----------

def test_multicols_unwrapped(convert):
    src = "\\begin{multicols}{2}\nLeft text\nRight text\n\\end{multicols}\n"
    out = convert(src)
    assert content_lines(out) == ["Left text", "Right text"]
    assert "multicols" not in out


def test_minipage_unwrapped(convert):
    src = "\\begin{minipage}{0.45\\textwidth}\nInside page\n\\end{minipage}\n"
    out = convert(src)
    assert content_lines(out) == ["Inside page"]
    assert "minipage" not in out


def test_nested_minipages_in_multicols(convert):
    src = doc(
        "",
        "\\begin{multicols}{3}\n"
        "\\begin{minipage}{3cm}\nA \\textbf{bold}\n\\end{minipage}\n"
        "\\begin{minipage}{3cm}\nB\n\\end{minipage}\n"
        "\\end{multicols}\n",
    )
    out = convert(src)
    assert content_lines(out) == ["A **bold**", "B"]


def test_parbox_unwrapped(convert):
    out = convert("Before \\parbox{5cm}{boxed content} after\n")
    assert content_lines(out) == ["Before boxed content after"]


def test_parbox_content_converted(convert):
    out = convert("\\parbox{0.3\\textwidth}{\\emph{note}}\n")
    assert content_lines(out) == ["_note_"]


def test_parbox_missing_content_errors(tmp_path):
    proc, out = run_error(tmp_path, "\\parbox{5cm} text\n")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed parbox command"]


def test_parbox_no_arguments_errors(tmp_path):
    proc, out = run_error(tmp_path, "Here \\parbox and more\n")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed parbox command"]


def test_parbox_unclosed_content_errors(tmp_path):
    proc, out = run_error(tmp_path, "\\parbox{5cm}{unclosed\n")
    assert proc.returncode == 1
    assert proc.stderr.splitlines() == ["Error: malformed parbox command"]


# ---------- \np ----------

def test_np_in_plain_text(convert):
    out = convert("The value is \\np{12345} units\n")
    assert content_lines(out) == ["The value is 12345 units"]


def test_np_in_inline_math(convert):
    out = convert("We have $x = \\np{3.14159}$ approx\n")
    assert content_lines(out) == ["We have $x = 3.14159$ approx"]


def test_np_multiple(convert):
    out = convert(doc("", "\\np{1000} and \\np{2000}\n"))
    assert content_lines(out) == ["1000 and 2000"]


def test_np_via_macro(convert):
    out = convert(doc("\\def\\big{\\np{1000000}}\n", "Count: \\big\n"))
    assert content_lines(out) == ["Count: 1000000"]
