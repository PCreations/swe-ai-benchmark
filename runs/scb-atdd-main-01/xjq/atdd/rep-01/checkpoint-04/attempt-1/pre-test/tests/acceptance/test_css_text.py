import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
XJQ = os.path.join(ROOT, "xjq.py")


def run(args, stdin):
    return subprocess.run(
        [sys.executable, XJQ, *args],
        input=stdin.encode("utf-8"),
        capture_output=True,
        timeout=30,
        cwd=ROOT,
    )


def out(p):
    return p.stdout.decode("utf-8")


def err(p):
    return p.stderr.decode("utf-8")


def lines(p):
    return out(p).rstrip("\n").split("\n")


DOC = (
    "<html><body>"
    "<h1 class=\"title\">  Main   Title </h1>"
    "<div id=\"content\"><p class=\"intro\">Hello <b>bold</b></p>"
    "<p>Second\n   para</p></div>"
    "<ul><li> one  item </li><li>two</li></ul>"
    "</body></html>"
)


# ---------- CSS element output ----------

def test_css_element_output_single_match():
    p = run(["--css", "b"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<b>bold</b>"


def test_css_id_and_class_selectors():
    p = run(["--css", "#content > p.intro b"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<b>bold</b>"


def test_css_element_pretty_printed():
    p = run(["--css", "a"], "<r><a><b>x</b><c>y</c></a></r>")
    assert p.returncode == 0, err(p)
    raw = lines(p)
    assert [l.strip() for l in raw] == ["<a>", "<b>x</b>", "<c>y</c>", "</a>"]
    assert raw[1].startswith((" ", "\t"))
    assert not raw[0].startswith((" ", "\t"))


def test_css_no_match_outputs_nothing():
    p = run(["--css", "table"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == ""
    assert err(p) == ""


@pytest.mark.parametrize("sel", ["p[", "p::", "!!!", "div >"])
def test_invalid_css_selector(sel):
    p = run(["--css", sel], DOC)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


# ---------- ::text pseudo-element ----------

def test_css_direct_text_pseudo():
    p = run(["--css", "p.intro::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello"]


def test_css_direct_text_normalized():
    p = run(["--css", "h1::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Main Title"]


def test_css_descendant_text_pseudo_one_node_per_line():
    p = run(["--css", "p.intro ::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "bold"]


def test_css_descendant_text_list():
    p = run(["--css", "ul ::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["one item", "two"]


def test_css_direct_text_multi_match_joined_by_newline():
    p = run(["--css", "li::text"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "one item\ntwo\n" or out(p) == "one item\ntwo"


def test_css_comma_direct_text():
    p = run(["--css", "h1::text, li::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Main Title", "one item", "two"]


def test_css_comma_descendant_text():
    p = run(["--css", "h1 ::text, ul ::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Main Title", "one item", "two"]


@pytest.mark.parametrize("sel", ["h1::text, ul ::text", "ul ::text, h1::text"])
def test_css_mixed_text_modes_invalid(sel):
    p = run(["--css", sel], DOC)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_css_text_no_match_outputs_nothing():
    p = run(["--css", "table::text"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == ""


# ---------- --text / --text-all flags ----------

@pytest.mark.parametrize("flag", ["-t", "--text"])
def test_text_flag_css_direct_text(flag):
    p = run(["--css", flag, "p.intro"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello"]


def test_text_flag_css_multi_match():
    p = run(["--css", "--text", "li"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["one item", "two"]


def test_text_flag_collapses_whitespace():
    p = run(["--css", "--text", "#content > p:not(.intro)"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Second para"]


def test_text_all_flag_css_includes_descendants():
    p = run(["--css", "--text-all", "p.intro"], DOC)
    assert p.returncode == 0, err(p)
    o = out(p)
    assert "Hello" in o and "bold" in o
    assert "<" not in o


def test_text_all_single_nested_node():
    p = run(["--css", "--text-all", "a"], "<r><a><b>  deep   text </b></a></r>")
    assert p.returncode == 0, err(p)
    assert lines(p) == ["deep text"]


def test_text_flag_excludes_descendant_text():
    p = run(["--css", "--text", "a"], "<r><a>top<b>deep</b></a></r>")
    assert p.returncode == 0, err(p)
    assert "deep" not in out(p)
    assert lines(p) == ["top"]


def test_text_flag_xpath_mode():
    p = run(["--text", "//li"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["one item", "two"]


def test_text_flag_xpath_direct_only():
    p = run(["--text", "//p[@class='intro']"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello"]


def test_text_all_flag_xpath_mode():
    p = run(["--text-all", "//a"], "<r><a><b>  deep   text </b></a></r>")
    assert p.returncode == 0, err(p)
    assert lines(p) == ["deep text"]


@pytest.mark.parametrize("order", [["--text", "--text-all"], ["--text-all", "-t"]])
def test_text_all_wins_over_text(order):
    p = run(["--css", *order, "a"], "<r><a><b>deep</b></a></r>")
    assert p.returncode == 0, err(p)
    assert lines(p) == ["deep"]


@pytest.mark.parametrize("flag", ["--text", "--text-all"])
def test_flags_noop_with_xpath_text(flag):
    doc = "<r><a>x  y<b>z</b></a><a>w</a></r>"
    base = run(["//a/text()"], doc)
    p = run([flag, "//a/text()"], doc)
    assert p.returncode == 0, err(p)
    assert out(p) == out(base)
    assert lines(p) == ["x y", "w"]


@pytest.mark.parametrize("flag", ["--text", "--text-all", "-t"])
def test_flags_noop_with_css_direct_text(flag):
    p = run(["--css", flag, "p.intro::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello"]


@pytest.mark.parametrize("flag", ["--text", "--text-all"])
def test_flags_noop_with_css_descendant_text(flag):
    p = run(["--css", flag, "p.intro ::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "bold"]


def test_xpath_mode_unchanged_without_css_flag():
    p = run(["//b"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<b>bold</b>"
