import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
XJQ = os.path.join(ROOT, "xjq.py")


def run(args, stdin):
    return subprocess.run(
        [sys.executable, XJQ, *args],
        input=stdin.encode("utf-8") if isinstance(stdin, str) else stdin,
        capture_output=True,
        timeout=30,
        cwd=ROOT,
    )


def out(proc):
    return proc.stdout.decode("utf-8")


def err(proc):
    return proc.stderr.decode("utf-8")


def lines(proc):
    return out(proc).rstrip("\n").split("\n")


DOC = """<?xml version="1.0"?>
<library>
  <book id="b1" lang="en">
    <title>  The   Great
      Gatsby  </title>
    <author>Fitzgerald</author>
  </book>
  <book id="b2" lang="fr">
    <title>Les Miserables</title>
    <author>Hugo</author>
  </book>
</library>
"""


def test_single_text_result():
    p = run(["//book[@id='b2']/title/text()"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "Les Miserables"


def test_text_results_stripped_collapsed_and_joined_by_newline():
    p = run(["//title/text()"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Great Gatsby", "Les Miserables"]


def test_attribute_results():
    p = run(["//book/@id"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


def test_attribute_whitespace_collapsed():
    p = run(["//a/@v"], '<r><a v="  x   y  "/></r>')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "x y"


def test_multiple_text_results_order_preserved():
    p = run(["//author/text()"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Fitzgerald", "Hugo"]


def test_element_result_serialized_xml():
    p = run(["//book[@id='b2']/author"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<author>Hugo</author>"


def test_element_result_pretty_printed():
    p = run(["/r/a"], "<r><a><b>x</b><c>y</c></a></r>")
    assert p.returncode == 0, err(p)
    got = [l.strip() for l in lines(p)]
    assert got == ["<a>", "<b>x</b>", "<c>y</c>", "</a>"]
    # nested children must be indented relative to parent
    raw = lines(p)
    assert raw[1].startswith((" ", "\t"))
    assert not raw[0].startswith((" ", "\t"))


def test_multiple_element_matches_outputs_only_first():
    p = run(["//author"], DOC)
    assert p.returncode == 0, err(p)
    o = out(p)
    assert "Fitzgerald" in o
    assert "Hugo" not in o
    assert o.strip() == "<author>Fitzgerald</author>"


def test_multiple_element_matches_first_with_children():
    p = run(["//book"], DOC)
    assert p.returncode == 0, err(p)
    o = out(p)
    assert 'id="b1"' in o
    assert "Gatsby" in o
    assert "Fitzgerald" in o
    assert "b2" not in o
    assert "Hugo" not in o
    assert o.strip().startswith("<book")
    assert o.strip().endswith("</book>")


def test_case_sensitive_element_matching():
    doc = "<Root><Item>upper</Item><item>lower</item></Root>"
    p = run(["//Item/text()"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "upper"
    p = run(["//item/text()"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "lower"


def test_case_sensitive_no_match():
    p = run(["//ROOT"], "<Root><Item>a</Item></Root>")
    assert p.returncode == 0, err(p)
    assert out(p) == ""
    assert err(p) == ""


def test_no_match_outputs_nothing_exit_zero():
    p = run(["//nonexistent"], DOC)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_no_match_text_outputs_nothing():
    p = run(["//book[@id='zzz']/title/text()"], DOC)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_infile_argument_missing_file_is_error():
    # Changed in checkpoint 4: INFILE is now read (takes precedence over
    # stdin); a missing file is an error.
    p = run(["//author/text()", "does-not-exist-file.xml"], DOC)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_xpath_predicate_and_functions():
    p = run(["//book[author='Hugo']/@lang"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "fr"


def test_xpath_position_predicate():
    p = run(["(//title)[2]/text()"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "Les Miserables"


def test_unicode_text():
    p = run(["//t/text()"], "<r><t>café 日本</t></r>")
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "café 日本"


@pytest.mark.parametrize("query", ["//book[", "///", "//@@id", "count(("])
def test_invalid_xpath(query):
    p = run([query], DOC)
    assert p.returncode == 1
    assert "xpath" in err(p).lower()
    assert out(p) == ""


@pytest.mark.parametrize(
    "doc", ["<a><b></a>", "<root>", "<a></b>"]
)
def test_malformed_xml(doc):
    p = run(["//a"], doc)
    assert p.returncode == 1
    e = err(p).lower()
    assert e.strip() != ""
    assert "xml" in e or "parse" in e
    assert out(p) == ""


@pytest.mark.parametrize("doc", ["", "   \n  "])
def test_empty_xml_input(doc):
    p = run(["//a"], doc)
    assert p.returncode == 1
    e = err(p).lower()
    assert "xml" in e or "parse" in e
    assert out(p) == ""
