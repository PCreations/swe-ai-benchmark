"""Acceptance tests: --json / -j export, output precedence, XPath union."""
import json
import xml.etree.ElementTree as ET

import pytest

LIBRARY = (
    "<library>"
    '<book id="b1" lang="en"><title>The Hobbit</title><year>1937</year></book>'
    '<book id="b2" lang="fr"><title>Le Petit Prince</title><year>1943</year></book>'
    "</library>"
)

MIXED = "<r><p>Hello<b>bold</b></p><q>Plain</q></r>"
NESTED = "<r><p>Intro</p><div>Hello <b>big</b> world</div></r>"
# Every text node ends with whitespace so concatenation and space-joining agree.
SPACED = (
    "<shelf>"
    "<book><title>The Hobbit </title><year>1937 </year></book>"
    "<book><title>Le Petit Prince </title><year>1943 </year></book>"
    "</shelf>"
)


def out(proc):
    return proc.stdout.decode("utf-8")


def err(proc):
    return proc.stderr.decode("utf-8")


def lines(proc):
    return out(proc).rstrip("\n").split("\n")


# ---------- --json basic export ----------

@pytest.mark.parametrize("flag", ["-j", "--json"])
def test_json_export_all_matches(run, flag):
    p = run([flag, "//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"title": "The Hobbit"}, {"title": "Le Petit Prince"}]


def test_json_flag_after_query(run):
    p = run(["//year", "--json"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"year": "1937"}, {"year": "1943"}]


def test_json_uses_immediate_text_only(run):
    p = run(["--json", "//p"], MIXED)
    assert p.returncode == 0, err(p)
    data = json.loads(out(p))
    assert data == [{"p": "Hello"}]
    assert "bold" not in out(p)


def test_json_parent_element_excludes_child_text(run):
    p = run(["--json", "//book[1]"], LIBRARY)
    assert p.returncode == 0, err(p)
    data = json.loads(out(p))
    assert isinstance(data, list) and len(data) == 1
    assert list(data[0].keys()) == ["book"]
    assert "Hobbit" not in data[0]["book"]
    assert "1937" not in data[0]["book"]


def test_json_mixed_tags_in_document_order(run):
    p = run(["--json", "//title | //year"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [
        {"title": "The Hobbit"},
        {"year": "1937"},
        {"title": "Le Petit Prince"},
        {"year": "1943"},
    ]


def test_json_default_two_space_indent(run):
    p = run(["--json", "//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    ls = lines(p)
    assert ls[0] == "["
    assert ls[1] == "  {"
    assert ls[2].startswith('    "title"'), out(p)
    assert ls[-1] == "]"


def test_json_compact_has_no_leading_whitespace(run):
    p = run(["--json", "--compact", "//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"title": "The Hobbit"}, {"title": "Le Petit Prince"}]
    for line in out(p).split("\n"):
        assert line == line.lstrip(), repr(out(p))


def test_json_first_returns_single_element_array(run):
    p = run(["--json", "--first", "//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"title": "The Hobbit"}]


def test_json_first_compact_combined(run):
    p = run(["-j", "-f", "-c", "//year"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"year": "1937"}]
    for line in out(p).split("\n"):
        assert line == line.lstrip(), repr(out(p))


def test_json_with_json_input(run):
    p = run(["--json", "/root/a"], '{"a": "x", "b": 2}')
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"a": "x"}]


def test_json_with_infile(run, tmp_path):
    f = tmp_path / "lib.xml"
    f.write_text(LIBRARY, encoding="utf-8")
    p = run(["--json", "//year", str(f)], "")
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"year": "1937"}, {"year": "1943"}]


# ---------- --json no-op on text results ----------

def test_json_noop_on_text_query(run):
    p = run(["--json", "//title/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_json_noop_on_attribute_query(run):
    p = run(["--json", "//book/@id"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


# ---------- precedence ----------

def test_text_wins_over_json(run):
    p = run(["--json", "--text", "//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_text_all_wins_over_json(run):
    p = run(["--json", "--text-all", "//b/.."], MIXED)
    assert p.returncode == 0, err(p)
    assert "bold" in out(p)
    assert out(p).lstrip()[:1] not in ("[", "{")


def test_text_all_wins_over_text_and_json(run):
    p = run(["-j", "-t", "--text-all", "//book[1]"], SPACED)
    assert p.returncode == 0, err(p)
    assert out(p) == "The Hobbit 1937\n"


def test_default_without_json_still_xml(run):
    p = run(["//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "title" and root.text == "The Hobbit"


# ---------- --json in CSS mode ----------

def test_css_json_no_effect_element(run):
    p = run(["--css", "--json", "book[lang=fr]"], LIBRARY)
    assert p.returncode == 0, err(p)
    base = run(["--css", "book[lang=fr]"], LIBRARY)
    assert out(p) == out(base)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "book" and root.get("id") == "b2"


def test_css_json_no_effect_text(run):
    p = run(["--css", "-j", "title::text"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


# ---------- XPath union ----------

def test_union_default_output_first_element_xml(run):
    p = run(["//year | //title"], LIBRARY)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "title" and root.text == "The Hobbit"


def test_union_text_queries(run):
    p = run(["//title/text() | //year/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "1937", "Le Petit Prince", "1943"]


def test_union_with_text_flag(run):
    p = run(["--text", "//year | //title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "1937", "Le Petit Prince", "1943"]


def test_union_with_text_flag_direct_only(run):
    p = run(["--text", "//q | //p"], MIXED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "Plain"]


def test_union_text_all_concatenated_single_line(run):
    p = run(["--text-all", "//book[2] | //book[1]"], SPACED)
    assert p.returncode == 0, err(p)
    assert out(p) == "The Hobbit 1937 Le Petit Prince 1943\n"


def test_union_text_all_normalizes_whitespace(run):
    xml = "<r><a>  one\n  two </a><b><c> three </c>  four </b></r>"
    p = run(["--text-all", "//a | //b"], xml)
    assert p.returncode == 0, err(p)
    assert out(p) == "one two three four\n"


def test_union_text_all_with_first(run):
    p = run(["--text-all", "--first", "//book[2] | //book[1]"], SPACED)
    assert p.returncode == 0, err(p)
    assert out(p) == "The Hobbit 1937\n"


def test_union_text_flag_noop_with_text_subpath(run):
    query = "//p/text() | //div"
    p = run(["--text", query], NESTED)
    base = run([query], NESTED)
    assert p.returncode == 0, err(p)
    assert base.returncode == 0, err(base)
    assert out(p) == out(base)
    assert lines(p)[0] == "Intro"


def test_union_text_all_noop_with_attribute_subpath(run):
    query = "//book/@id | //title"
    p = run(["--text-all", query], LIBRARY)
    base = run([query], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == out(base)
    assert lines(p)[0] == "b1"


def test_union_no_match(run):
    p = run(["--text", "//missing | //absent"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""


# ---------- '|' in CSS mode ----------

@pytest.mark.parametrize("query", ["title | year", "title|year"])
def test_css_pipe_is_css_selector_error(run, query):
    p = run(["--css", query], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""
