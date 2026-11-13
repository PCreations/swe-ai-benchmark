import string

from conftest import run_l2m


def lines(text):
    return text.strip("\n").split("\n")


def nonblank(text):
    return [l for l in lines(text) if l.strip()]


def run_error(tmp_path, source):
    src = tmp_path / "in.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    return run_l2m([src, "-o", out], cwd=tmp_path)


# ---- enumerate ----

def test_enumerate_basic(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\item Second\n"
        "\\item Third\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip() == "**1.** First\n\n**2.** Second\n\n**3.** Third"
    assert "\\item" not in out and "enumerate" not in out


def test_enumerate_indented_items(convert):
    src = (
        "  \\begin{enumerate}\n"
        "    \\item Alpha\n"
        "    \\item Beta\n"
        "  \\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip() == "**1.** Alpha\n\n**2.** Beta"


def test_enumerate_start_option(convert):
    src = (
        "\\begin{enumerate}[start=5]\n"
        "\\item Five\n"
        "\\item Six\n"
        "\\item Seven\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip() == "**5.** Five\n\n**6.** Six\n\n**7.** Seven"


def test_enumerate_start_multi_digit(convert):
    src = (
        "\\begin{enumerate}[start=10]\n"
        "\\item Ten\n"
        "\\item Eleven\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip() == "**10.** Ten\n\n**11.** Eleven"


def test_separate_enumerate_blocks_independent_numbering(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item A\n"
        "\\item B\n"
        "\\end{enumerate}\n"
        "\n"
        "Middle text\n"
        "\n"
        "\\begin{enumerate}\n"
        "\\item C\n"
        "\\item D\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["**1.** A", "**2.** B", "Middle text", "**1.** C", "**2.** D"]
    raw = lines(out)
    i = raw.index("**1.** C")
    assert raw[i + 1] == "" and raw[i + 2] == "**2.** D"


def test_start_option_does_not_leak_to_next_block(convert):
    src = (
        "\\begin{enumerate}[start=3]\n"
        "\\item X\n"
        "\\end{enumerate}\n"
        "\n"
        "\\begin{enumerate}\n"
        "\\item Y\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["**3.** X", "**1.** Y"]


def test_enumerate_item_inline_formatting(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item This is \\textbf{bold} and \\emph{it}\n"
        "\\item Math $x^2$ here\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert out.strip() == "**1.** This is **bold** and _it_\n\n**2.** Math $x^2$ here"


def test_enumerate_within_surrounding_text(convert):
    src = (
        "\\begin{document}\n"
        "\\section{List}\n"
        "Intro\n"
        "\\begin{enumerate}\n"
        "\\item One % a comment\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "Outro\n"
        "\\end{document}\n"
    )
    out = convert(src)
    assert "comment" not in out
    assert "\n\n\n" not in out
    assert nonblank(out) == ["## List", "Intro", "**1.** One", "**2.** Two", "Outro"]
    raw = lines(out)
    i = raw.index("**1.** One")
    assert raw[i + 1] == "" and raw[i + 2] == "**2.** Two"


# ---- nested enumerate ----

def test_nested_enumerate(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item Parent one\n"
        "\\item Parent two\n"
        "\\begin{enumerate}\n"
        "\\item Child a\n"
        "\\item Child b\n"
        "\\item Child c\n"
        "\\end{enumerate}\n"
        "\\item Parent three\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == [
        "**1.** Parent one",
        "**2.** Parent two",
        "**2.a)** Child a",
        "**2.b)** Child b",
        "**2.c)** Child c",
        "**3.** Parent three",
    ]
    raw = lines(out)
    i = raw.index("**2.a)** Child a")
    assert raw[i + 1] == "" and raw[i + 2] == "**2.b)** Child b"
    assert raw[i + 3] == "" and raw[i + 4] == "**2.c)** Child c"
    assert raw[raw.index("**1.** Parent one") + 1] == ""
    assert "\n\n\n" not in out


def test_nested_enumerate_letters_restart_per_block(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item P1\n"
        "\\begin{enumerate}\n"
        "\\item x\n"
        "\\item y\n"
        "\\end{enumerate}\n"
        "\\item P2\n"
        "\\begin{enumerate}\n"
        "\\item z\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == [
        "**1.** P1",
        "**1.a)** x",
        "**1.b)** y",
        "**2.** P2",
        "**2.a)** z",
    ]


def test_nested_enumerate_uses_parent_start_number(convert):
    src = (
        "\\begin{enumerate}[start=7]\n"
        "\\item Seven\n"
        "\\begin{enumerate}\n"
        "\\item sub\n"
        "\\end{enumerate}\n"
        "\\item Eight\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["**7.** Seven", "**7.a)** sub", "**8.** Eight"]


def test_nested_enumerate_letters_wrap_after_z(convert):
    items = "".join("\\item c%d\n" % i for i in range(28))
    src = (
        "\\begin{enumerate}\n"
        "\\item Top\n"
        "\\begin{enumerate}\n" + items + "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    letters = list(string.ascii_lowercase) + ["a", "b"]
    expected = ["**1.** Top"] + ["**1.%s)** c%d" % (letters[i], i) for i in range(28)]
    assert nonblank(out) == expected


def test_enumerate_nesting_too_deep_error(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item a\n"
        "\\begin{enumerate}\n"
        "\\item b\n"
        "\\begin{enumerate}\n"
        "\\item c\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    res = run_error(tmp_path, src)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: enumerate nesting deeper than one level"]


# ---- itemize ----

def test_itemize_basic(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item Apple\n"
        "\\item Banana\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["-   Apple", "-   Banana"]
    assert "\\item" not in out and "itemize" not in out


def test_itemize_inline_formatting(convert):
    src = (
        "\\begin{itemize}\n"
        "  \\item \\textbf{Key}: value\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert out.strip() == "-   **Key**: value"


# ---- interactions ----

def test_enumerate_inside_itemize_is_standalone(convert):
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
    out = convert(src)
    assert nonblank(out) == [
        "-   Bullet one",
        "**1.** Num one",
        "**2.** Num two",
        "-   Bullet two",
    ]
    raw = lines(out)
    i = raw.index("**1.** Num one")
    assert raw[i + 1] == "" and raw[i + 2] == "**2.** Num two"


def test_enumerate_inside_itemize_with_start(convert):
    src = (
        "\\begin{itemize}\n"
        "\\item B\n"
        "\\begin{enumerate}[start=4]\n"
        "\\item four\n"
        "\\item five\n"
        "\\end{enumerate}\n"
        "\\end{itemize}\n"
    )
    out = convert(src)
    assert nonblank(out) == ["-   B", "**4.** four", "**5.** five"]


def test_itemize_inside_enumerate_continues_numbering(convert):
    src = (
        "\\begin{enumerate}\n"
        "\\item First\n"
        "\\begin{itemize}\n"
        "\\item bullet x\n"
        "\\item bullet y\n"
        "\\end{itemize}\n"
        "\\item Second\n"
        "\\end{enumerate}\n"
    )
    out = convert(src)
    assert nonblank(out) == [
        "**1.** First",
        "-   bullet x",
        "-   bullet y",
        "**2.** Second",
    ]
    raw = lines(out)
    i = raw.index("-   bullet y")
    assert raw[i + 1] == "**2.** Second"


# ---- option errors ----

def _bad_option(tmp_path, opening):
    src = opening + "\n\\item a\n\\end{enumerate}\n"
    res = run_error(tmp_path, src)
    assert res.returncode == 1, (opening, res.stdout, res.stderr)
    assert res.stderr.splitlines() == ["Error: unsupported enumerate options"]


def test_unsupported_option_label(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[label=(\\alph*)]")


def test_unsupported_option_non_digit_start(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[start=x]")


def test_unsupported_option_empty_start(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[start=]")


def test_unsupported_option_negative_start(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[start=-1]")


def test_unsupported_option_extra_keys(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[start=2,label=a]")


def test_unsupported_option_spaces(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[start = 2]")


def test_unsupported_option_non_ascii_digits(tmp_path):
    _bad_option(tmp_path, "\\begin{enumerate}[start=\u0663]")


def test_unsupported_option_nested_enumerate(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item a\n"
        "\\begin{enumerate}[label=i]\n"
        "\\item b\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
    )
    res = run_error(tmp_path, src)
    assert res.returncode == 1
    assert res.stderr.splitlines() == ["Error: unsupported enumerate options"]
