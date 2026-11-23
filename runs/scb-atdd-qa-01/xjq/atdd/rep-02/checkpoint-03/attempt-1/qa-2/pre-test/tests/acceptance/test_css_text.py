import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
XJQ = ROOT / "xjq.py"


def run(args, stdin):
    return subprocess.run(
        [sys.executable, str(XJQ), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )


def lines(out):
    return [l for l in out.splitlines() if l.strip()]


DOC = """<?xml version="1.0"?>
<library>
  <book id="b1" lang="en">
    <title>  The   First
       Book  </title>
    <author>Alice</author>
  </book>
  <book id="b2" lang="fr">
    <title>Second Book</title>
    <author>Bob</author>
  </book>
</library>
"""

NESTED = "<root><p>hello<b>inner</b></p><p>bye<i>deep</i></p></root>"


# ---------------- CSS mode: ::text ----------------

def test_css_direct_text_multi_match():
    r = run(["--css", "author::text"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().split("\n") == ["Alice", "Bob"]
    assert r.stderr == ""


def test_css_direct_text_whitespace_normalized():
    r = run(["--css", "title::text"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().split("\n") == ["The First Book", "Second Book"]


def test_css_direct_text_excludes_child_text():
    r = run(["--css", "p::text"], NESTED)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["hello", "bye"]
    assert "inner" not in r.stdout
    assert "deep" not in r.stdout


def test_css_descendant_text_one_node_per_line():
    r = run(["--css", "p ::text"], NESTED)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["hello", "inner", "bye", "deep"]


def test_css_descendant_text_of_container():
    r = run(["--css", "book[id=b2] ::text"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["Second Book", "Bob"]


def test_css_attribute_selector_and_child_combinator():
    r = run(["--css", "book[lang=fr] > title::text"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Second Book"


def test_css_comma_selectors_direct_text():
    r = run(["--css", "title::text, author::text"], "<r><title>T</title><author>A</author></r>")
    assert r.returncode == 0, r.stderr
    assert sorted(lines(r.stdout)) == ["A", "T"]


def test_css_comma_selectors_descendant_text():
    doc = "<r><x><y>one</y></x><z><w>two</w></z></r>"
    r = run(["--css", "x ::text, z ::text"], doc)
    assert r.returncode == 0, r.stderr
    assert sorted(lines(r.stdout)) == ["one", "two"]


@pytest.mark.parametrize("query", ["p::text, b ::text", "b ::text, p::text"])
def test_css_mixed_text_modes_invalid(query):
    r = run(["--css", query], NESTED)
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert r.stdout == ""


@pytest.mark.parametrize("query", ["book[", "book >", "::::", "book:nosuchpseudo"])
def test_css_invalid_selector(query):
    r = run(["--css", query], DOC)
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert r.stdout == ""


def test_css_no_match_outputs_nothing():
    r = run(["--css", "nothing::text"], DOC)
    assert r.returncode == 0
    assert r.stdout == ""
    assert r.stderr == ""


# ---------------- CSS mode: node output ----------------

def test_css_node_output():
    r = run(["--css", "book[id=b2]"], DOC)
    assert r.returncode == 0, r.stderr
    el = ET.fromstring(r.stdout.strip())
    assert el.tag == "book"
    assert el.get("id") == "b2"
    assert el.find("title").text == "Second Book"
    assert el.find("author").text == "Bob"


def test_css_node_output_pretty_printed():
    r = run(["--css", "a"], "<a><b><c>x</c></b></a>")
    assert r.returncode == 0, r.stderr
    ls = lines(r.stdout)
    assert len(ls) > 1
    assert any(l.startswith((" ", "\t")) and "<c>x</c>" in l for l in ls)
    el = ET.fromstring(r.stdout.strip())
    assert el.tag == "a"
    assert el.find("b/c").text == "x"


def test_css_is_case_sensitive_on_xml():
    r = run(["--css", "Item::text"], "<Root><Item>x</Item></Root>")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "x"


# ---------------- --text / --text-all ----------------

@pytest.mark.parametrize("flag", ["-t", "--text"])
def test_xpath_text_flag_direct_text_all_matches(flag):
    r = run([flag, "//title"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().split("\n") == ["The First Book", "Second Book"]


def test_xpath_text_flag_excludes_child_text():
    r = run(["--text", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["hello", "bye"]
    assert "<" not in r.stdout


def test_xpath_text_all_includes_descendants():
    r = run(["--text-all", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "<" not in out
    assert " ".join(lines(out)).split() == ["hello", "inner", "bye", "deep"] or \
        lines(out) == ["helloinner", "byedeep"]


def test_xpath_text_all_leaf_elements():
    r = run(["--text-all", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().split("\n") == ["Alice", "Bob"]


def test_text_all_wins_over_text():
    r = run(["--text", "--text-all", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert "inner" in r.stdout
    assert "deep" in r.stdout
    assert "<" not in r.stdout


def test_text_all_wins_over_text_reversed_order():
    r = run(["--text-all", "-t", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert "inner" in r.stdout
    assert "deep" in r.stdout


def test_css_with_text_flag():
    r = run(["--css", "--text", "title"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().split("\n") == ["The First Book", "Second Book"]


def test_css_with_text_all_flag():
    r = run(["--css", "--text-all", "p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert "<" not in r.stdout
    for word in ["hello", "inner", "bye", "deep"]:
        assert word in r.stdout


def test_text_flag_whitespace_normalized():
    r = run(["--text", "//x"], "<r><x>  a \n\t  b   </x></r>")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "a b"


# ---------------- no-op modifiers ----------------

@pytest.mark.parametrize("flag", ["--text", "--text-all"])
def test_xpath_text_query_flags_noop(flag):
    r = run([flag, "//p/text()"], NESTED)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["hello", "bye"]


@pytest.mark.parametrize("flag", ["--text", "--text-all"])
def test_css_direct_text_query_flags_noop(flag):
    r = run(["--css", flag, "p::text"], NESTED)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["hello", "bye"]


@pytest.mark.parametrize("flag", ["--text", "--text-all"])
def test_css_descendant_text_query_flags_noop(flag):
    r = run(["--css", flag, "p ::text"], NESTED)
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["hello", "inner", "bye", "deep"]


# ---------------- existing behavior preserved ----------------

def test_xpath_without_flags_still_node_output():
    r = run(["//book[@id='b1']"], DOC)
    assert r.returncode == 0
    el = ET.fromstring(r.stdout.strip())
    assert el.get("id") == "b1"


def test_css_invalid_xml_still_errors():
    r = run(["--css", "a::text"], "<a><b></a>")
    assert r.returncode == 1
    assert r.stdout == ""
