"""QA round 1 (exercice / simple-enumerate checkpoint) regression tests.

Two problems reported by QA:

1. List separators: when a bullet directly follows a rendered enumerate
   item (enumerate nested inside itemize, then the next bullet; or an
   itemize nested inside enumerate, right after its parent item), the
   enumerate blank-line separator rule still applies, so exactly one blank
   line separates them.  QA's expected output for the render-mode scenario
   shows this literally:  "5.  Step B\n\n-   Tail bullet".  The previously
   specified exception (last bullet of a nested itemize directly followed by
   the next enumerate item: no blank line) is kept.

2. Malformed exercice metadata: a begin line whose bracket metadata is not
   well formed, e.g. `[Ti]tle][3]` or `[Title][3]5]` (stray text/`]` after
   the brackets), must keep the whole environment raw, body included.
"""

import pytest

from conftest import run_l2m


def convert(tmp_path, source, *flags):
    src = tmp_path / "doc.tex"
    src.write_text(source, encoding="utf-8")
    out = tmp_path / "out.md"
    proc = run_l2m([src, "-o", out, *flags], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8")


def region(text, first, last):
    lines = text.split("\n")
    i = lines.index(first)
    j = len(lines) - 1 - lines[::-1].index(last)
    assert i <= j, lines
    return lines[i:j + 1]


ENUM_IN_ITEMIZE_START = (
    "\\begin{itemize}\n"
    "\\item Bullet\n"
    "\\begin{enumerate}[start=4]\n"
    "\\item Step A\n"
    "\\item Step B\n"
    "\\end{enumerate}\n"
    "\\item Tail bullet\n"
    "\\end{itemize}\n"
)


# ---------------------------------------------------------------- lists


def test_enumerate_in_itemize_simple_with_start(tmp_path):
    text = convert(tmp_path, ENUM_IN_ITEMIZE_START, "--simple-enumerate")
    assert text.strip("\n").split("\n") == [
        "-   Bullet",
        "4.  Step A",
        "",
        "5.  Step B",
        "",
        "-   Tail bullet",
    ]


def test_enumerate_in_itemize_start_attr_no_simple(tmp_path):
    text = convert(tmp_path, ENUM_IN_ITEMIZE_START)
    assert text.strip("\n").split("\n") == [
        "-   Bullet",
        "**4.** Step A",
        "",
        "**5.** Step B",
        "",
        "-   Tail bullet",
    ]


def test_enumerate_inside_itemize_standalone_simple(tmp_path):
    src = (
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\item Two\n"
        "\\end{enumerate}\n"
        "\\item Other\n"
        "\\end{itemize}\n"
    )
    text = convert(tmp_path, src, "--simple-enumerate")
    assert region(text, "-   Bullet", "-   Other") == [
        "-   Bullet", "1.  One", "", "2.  Two", "", "-   Other",
    ]


@pytest.mark.parametrize("flags,expected", [
    (("--docusaurus", "--simple-enumerate"),
     ":::info Exercice 1:\n\nIntro\n\n:::\n-   Bullet\n4.  Step A\n\n"
     "5.  Step B\n\n-   Tail bullet\n"),
    (("--mkdocs", "--simple-enumerate"),
     '!!!info "Exercice 1:"\n\n    Intro\n-   Bullet\n4.  Step A\n\n'
     "5.  Step B\n\n-   Tail bullet\n"),
])
def test_enumerate_itemize_render_modes(tmp_path, flags, expected):
    src = "\\begin{exercice}\nIntro\n\\end{exercice}\n" + ENUM_IN_ITEMIZE_START
    text = convert(tmp_path, src, *flags)
    assert text.strip("\n") == expected.strip("\n")


ITEMIZE_IN_ENUM_START = (
    "\\begin{enumerate}[start=3]\n"
    "\\item First\n"
    "\\begin{itemize}\n"
    "\\item a\n"
    "\\item b\n"
    "\\end{itemize}\n"
    "\\item Second\n"
    "\\end{enumerate}\n"
)


def _check_itemize_in_enum(lines, first, second):
    # blank line between the enumerate item and the bullet following it
    i = lines.index(first)
    assert lines[i + 1] == "", lines
    assert lines[i + 2] == "-   a", lines
    # last nested bullet followed directly by next item (prior exception)
    k = lines.index("-   b")
    assert lines[k + 1] == second, lines
    assert [ln for ln in lines if ln.strip()] == [first, "-   a", "-   b", second]


def test_itemize_inside_simple_enumerate_with_start(tmp_path):
    text = convert(tmp_path, ITEMIZE_IN_ENUM_START, "--simple-enumerate")
    _check_itemize_in_enum(text.split("\n"), "3.  First", "4.  Second")


def test_itemize_inside_enumerate_bullets_no_simple(tmp_path):
    text = convert(tmp_path, ITEMIZE_IN_ENUM_START)
    _check_itemize_in_enum(text.split("\n"), "**3.** First", "**4.** Second")


def test_nested_enumerate_simple_then_itemize(tmp_path):
    src = (
        "\\begin{enumerate}\n"
        "\\item P1\n"
        "\\begin{enumerate}\n"
        "\\item x\n"
        "\\item y\n"
        "\\end{enumerate}\n"
        "\\end{enumerate}\n"
        "\\begin{itemize}\n"
        "\\item Bullet\n"
        "\\begin{enumerate}\n"
        "\\item One\n"
        "\\end{enumerate}\n"
        "\\item Tail\n"
        "\\end{itemize}\n"
    )
    text = convert(tmp_path, src, "--simple-enumerate")
    assert region(text, "-   Bullet", "-   Tail") == [
        "-   Bullet", "1.  One", "", "-   Tail",
    ]
    stripped = [ln.strip() for ln in region(text, "1.  P1", "-   Bullet")]
    assert [ln for ln in stripped if ln] == ["1.  P1", "1.  x", "2.  y", "-   Bullet"]


# ---------------------------------------------------------------- malformed


MALFORMED_HEADS = [
    pytest.param("\\begin{exercice}[Ti]tle][3]", id="title"),
    pytest.param("\\begin{exercice}[Title][3]5]", id="bareme"),
]


def _malformed_source(head):
    body = [
        head,
        "Body \\textbf{x} and \\np{12}.",
        "\\includegraphics{fig.png}",
        "\\begin{enumerate}",
        "\\item One",
        "\\end{enumerate}",
        "\\end{exercice}",
    ]
    src = "Before \\textbf{b}.\n" + "\n".join(body) + "\nAfter \\emph{e}.\n"
    return src, body


@pytest.mark.parametrize("head", MALFORMED_HEADS)
@pytest.mark.parametrize("flags", [(), ("--docusaurus",), ("--mkdocs",),
                                   ("--simple-enumerate",)])
def test_malformed_metadata_preserves_raw_environment(tmp_path, head, flags):
    src, body = _malformed_source(head)
    text = convert(tmp_path, src, *flags)
    lines = [ln for ln in text.split("\n") if ln.strip()]
    assert lines == ["Before **b**."] + body + ["After _e_."]
    assert "Exercice 1" not in text


def test_malformed_then_valid_exercice_numbered_one(tmp_path):
    src = (
        "\\begin{exercice}[Ti]tle][3]\nX\n\\end{exercice}\n"
        "\\begin{exercice}[Good]\nY\n\\end{exercice}\n"
    )
    text = convert(tmp_path, src)
    lines = [ln for ln in text.split("\n") if ln.strip()]
    assert lines == [
        "\\begin{exercice}[Ti]tle][3]", "X", "\\end{exercice}",
        "**Exercice 1: Good**", "Y",
    ]
