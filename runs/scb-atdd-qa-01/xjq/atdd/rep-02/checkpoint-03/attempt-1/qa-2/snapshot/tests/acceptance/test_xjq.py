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


def test_text_results_one_per_line():
    r = run(["//author/text()"], DOC)
    assert r.returncode == 0
    assert r.stdout.strip().split("\n") == ["Alice", "Bob"]
    assert r.stderr == ""


def test_text_whitespace_stripped_and_collapsed():
    r = run(["//title/text()"], DOC)
    assert r.returncode == 0
    assert r.stdout.strip().split("\n") == ["The First Book", "Second Book"]


def test_attribute_results():
    r = run(["//book/@id"], DOC)
    assert r.returncode == 0
    assert r.stdout.strip().split("\n") == ["b1", "b2"]


def test_attribute_with_predicate():
    r = run(["//book[@lang='fr']/title/text()"], DOC)
    assert r.returncode == 0
    assert r.stdout.strip() == "Second Book"


def test_attribute_value_whitespace_collapsed():
    r = run(["//x/@v"], '<r><x v="  a   b  "/></r>')
    assert r.returncode == 0
    assert r.stdout.strip() == "a b"


def test_xml_node_result_serialized():
    r = run(["//book[@id='b2']"], DOC)
    assert r.returncode == 0
    out = r.stdout.strip()
    el = ET.fromstring(out)
    assert el.tag == "book"
    assert el.get("id") == "b2"
    assert el.find("title").text == "Second Book"
    assert el.find("author").text == "Bob"


def test_xml_node_result_is_pretty_printed():
    r = run(["/a"], "<a><b><c>x</c></b></a>")
    assert r.returncode == 0
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert len(lines) > 1
    # nested children are indented
    assert any(l.startswith((" ", "\t")) and "<c>x</c>" in l for l in lines)
    el = ET.fromstring(r.stdout.strip())
    assert el.tag == "a"
    assert el.find("b/c").text == "x"


def test_multiple_xml_nodes_only_first_output():
    r = run(["//book"], DOC)
    assert r.returncode == 0
    out = r.stdout.strip()
    el = ET.fromstring(out)
    assert el.get("id") == "b1"
    assert "b2" not in out
    assert "Bob" not in out
    assert out.count("<book") == 1


def test_no_match_outputs_nothing():
    r = run(["//nothing"], DOC)
    assert r.returncode == 0
    assert r.stdout == ""
    assert r.stderr == ""


def test_no_match_text_outputs_nothing():
    r = run(["//nothing/text()"], DOC)
    assert r.returncode == 0
    assert r.stdout == ""
    assert r.stderr == ""


def test_case_sensitive_element_matching():
    doc = "<Root><Item>x</Item></Root>"
    r = run(["//item/text()"], doc)
    assert r.returncode == 0
    assert r.stdout == ""
    r = run(["//Item/text()"], doc)
    assert r.returncode == 0
    assert r.stdout.strip() == "x"


def test_infile_argument_accepted_but_stdin_used(tmp_path):
    other = tmp_path / "other.xml"
    other.write_text("<a><b>from-file</b></a>")
    r = run(["//b/text()", str(other)], "<a><b>from-stdin</b></a>")
    assert r.returncode == 0
    assert r.stdout.strip() == "from-stdin"


def test_infile_argument_nonexistent_ignored():
    r = run(["//b/text()", "does-not-exist.xml"], "<a><b>hi</b></a>")
    assert r.returncode == 0
    assert r.stdout.strip() == "hi"


@pytest.mark.parametrize("query", ["//[", "///", "//a[", "!!bad"])
def test_invalid_xpath(query):
    r = run([query], DOC)
    assert r.returncode == 1
    assert "xpath" in r.stderr.lower()
    assert r.stdout == ""


def test_empty_input_error():
    r = run(["//a"], "")
    assert r.returncode == 1
    err = r.stderr.lower()
    assert "xml" in err or "parse" in err
    assert r.stdout == ""


def test_malformed_xml_error():
    r = run(["//a"], "<a><b></a>")
    assert r.returncode == 1
    err = r.stderr.lower()
    assert "xml" in err or "parse" in err
    assert r.stdout == ""
