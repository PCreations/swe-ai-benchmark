import xml.etree.ElementTree as ET

CATALOG = """<?xml version="1.0"?>
<catalog>
  <book id="b1" lang="en">
    <title>  The   Great
        Gatsby  </title>
    <author>F. Scott Fitzgerald</author>
  </book>
  <book id="b2" lang="fr">
    <title>Les Misérables</title>
    <author>Victor Hugo</author>
  </book>
  <Book id="b3">
    <title>Upper</title>
  </Book>
</catalog>
"""


def lines(out):
    return [l for l in out.splitlines() if l.strip()]


# ---------- text / attribute results ----------

def test_text_results_joined_by_newline_and_whitespace_collapsed(run):
    p = run(["//book/title/text()"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["The Great Gatsby", "Les Misérables"]
    assert p.stdout.strip() == "The Great Gatsby\nLes Misérables"


def test_attribute_results(run):
    p = run(["//book/@id"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "b1\nb2"


def test_single_attribute_with_predicate(run):
    p = run(["//book[@lang='fr']/author/text()"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "Victor Hugo"


def test_text_results_internal_whitespace_tabs_newlines(run):
    xml = "<r><a>\t foo\t\tbar \n baz \n</a></r>"
    p = run(["/r/a/text()"], xml)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "foo bar baz"


def test_attribute_value_whitespace_collapsed(run):
    xml = '<r><a k="  x    y  "/></r>'
    p = run(["//a/@k"], xml)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "x y"


# ---------- case sensitivity ----------

def test_case_sensitive_element_matching_lowercase(run):
    p = run(["//book/@id"], CATALOG)
    assert p.returncode == 0
    assert "b3" not in p.stdout


def test_case_sensitive_element_matching_uppercase(run):
    p = run(["//Book/@id"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "b3"


def test_case_sensitive_no_match_for_wrong_case(run):
    p = run(["//CATALOG"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == ""
    assert p.stderr == ""


# ---------- XML node results ----------

def test_element_result_is_serialized_xml(run):
    xml = "<root><a><b>x</b><c>y</c></a></root>"
    p = run(["//a"], xml)
    assert p.returncode == 0, p.stderr
    out = p.stdout.strip()
    assert out.startswith("<a>")
    assert out.endswith("</a>")
    el = ET.fromstring(out)
    assert el.tag == "a"
    assert [c.tag for c in el] == ["b", "c"]
    assert el.find("b").text == "x"
    assert el.find("c").text == "y"


def test_element_result_is_pretty_printed(run):
    xml = "<root><a><b>x</b><c>y</c></a></root>"
    p = run(["//a"], xml)
    assert p.returncode == 0, p.stderr
    ls = lines(p.stdout)
    assert len(ls) == 4, p.stdout
    assert ls[0].strip() == "<a>"
    assert ls[1].strip() == "<b>x</b>"
    assert ls[2].strip() == "<c>y</c>"
    assert ls[3].strip() == "</a>"
    indent = lambda s: len(s) - len(s.lstrip())
    assert indent(ls[1]) > indent(ls[0])
    assert indent(ls[2]) == indent(ls[1])
    assert indent(ls[3]) == indent(ls[0])


def test_multiple_element_matches_output_only_first(run):
    p = run(["//book"], CATALOG)
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert 'id="b1"' in out
    assert "Fitzgerald" in out
    assert "b2" not in out
    assert "Hugo" not in out
    el = ET.fromstring(out.strip())
    assert el.tag == "book"
    assert el.get("id") == "b1"


def test_multiple_leaf_element_matches_output_only_first(run):
    xml = "<r><i>one</i><i>two</i><i>three</i></r>"
    p = run(["//i"], xml)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "<i>one</i>"


def test_element_with_attributes_preserved(run):
    xml = '<r><item k="v" n="1">t</item></r>'
    p = run(["/r/item"], xml)
    assert p.returncode == 0, p.stderr
    el = ET.fromstring(p.stdout.strip())
    assert el.tag == "item"
    assert el.attrib == {"k": "v", "n": "1"}
    assert el.text == "t"


# ---------- no match ----------

def test_no_match_element_outputs_nothing_exit_zero(run):
    p = run(["//nonexistent"], CATALOG)
    assert p.returncode == 0
    assert p.stdout == ""
    assert p.stderr == ""


def test_no_match_text_outputs_nothing_exit_zero(run):
    p = run(["//nonexistent/text()"], CATALOG)
    assert p.returncode == 0
    assert p.stdout == ""
    assert p.stderr == ""


def test_no_match_attribute_outputs_nothing_exit_zero(run):
    p = run(["//book/@missing"], CATALOG)
    assert p.returncode == 0
    assert p.stdout == ""
    assert p.stderr == ""


# ---------- INFILE positional ----------

def test_infile_argument_missing_file_is_error(run):
    # Checkpoint 4 changed INFILE from "ignored" to "read, takes precedence
    # over stdin"; a missing file is now an error (exit 1).
    p = run(["//book/@id", "does-not-exist-file.xml"], CATALOG)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


# ---------- errors ----------

def test_invalid_xpath_error(run):
    p = run(["//book[@id="], CATALOG)
    assert p.returncode == 1
    assert p.stdout == ""
    assert "xpath" in p.stderr.lower()


def test_invalid_xpath_error_unbalanced(run):
    p = run(["///"], CATALOG)
    assert p.returncode == 1
    assert "xpath" in p.stderr.lower()


def test_malformed_xml_error(run):
    p = run(["//a"], "<root><a>unclosed</root>")
    assert p.returncode == 1
    assert p.stdout == ""
    err = p.stderr.lower()
    assert "xml" in err or "parse" in err


def test_empty_xml_error(run):
    p = run(["//a"], "")
    assert p.returncode == 1
    assert p.stdout == ""
    err = p.stderr.lower()
    assert "xml" in err or "parse" in err


def test_whitespace_only_xml_error(run):
    p = run(["//a"], "   \n  \n")
    assert p.returncode == 1
    err = p.stderr.lower()
    assert "xml" in err or "parse" in err
