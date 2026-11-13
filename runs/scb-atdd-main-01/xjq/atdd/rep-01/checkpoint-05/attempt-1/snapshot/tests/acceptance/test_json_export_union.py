import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
XJQ = os.path.join(ROOT, "xjq.py")


def run(args, stdin=None):
    kwargs = {}
    if stdin is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = stdin.encode("utf-8") if isinstance(stdin, str) else stdin
    return subprocess.run(
        [sys.executable, XJQ, *args],
        capture_output=True,
        timeout=30,
        cwd=ROOT,
        **kwargs,
    )


def out(p):
    return p.stdout.decode("utf-8")


def err(p):
    return p.stderr.decode("utf-8")


def lines(p):
    return out(p).rstrip("\n").split("\n")


DOC = (
    "<library>"
    "<book id=\"b1\"><title>Gatsby</title><author>Fitzgerald</author></book>"
    "<book id=\"b2\"><title>Dune</title><author>Herbert</author></book>"
    "<note>Hello<b>bold</b></note>"
    "</library>"
)

UNION_DOC = "<r><a> one <i>x</i></a><b> two </b><c>three</c></r>"


# ---------- JSON export ----------

def test_json_flag_exports_all_elements_as_array():
    p = run(["--json", "//title"], DOC)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"title": "Gatsby"}, {"title": "Dune"}]


def test_json_short_flag():
    p = run(["-j", "//author"], DOC)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"author": "Fitzgerald"}, {"author": "Herbert"}]


def test_json_default_two_space_indent():
    p = run(["--json", "//title"], DOC)
    assert p.returncode == 0, err(p)
    expected = json.dumps([{"title": "Gatsby"}, {"title": "Dune"}], indent=2)
    assert out(p).rstrip("\n") == expected


def test_json_uses_immediate_text_only():
    p = run(["--json", "//note"], DOC)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"note": "Hello"}]


def test_json_element_with_only_child_text_has_no_descendant_text():
    p = run(["--json", "//book"], DOC)
    assert p.returncode == 0, err(p)
    data = json.loads(out(p))
    assert isinstance(data, list) and len(data) == 2
    for obj in data:
        assert list(obj.keys()) == ["book"]
        assert "Gatsby" not in obj["book"]
        assert "Dune" not in obj["book"]
        assert "Fitzgerald" not in obj["book"]


def test_json_compact_zero_indent():
    p = run(["--json", "--compact", "//title"], DOC)
    assert p.returncode == 0, err(p)
    text = out(p).rstrip("\n")
    assert json.loads(text) == [{"title": "Gatsby"}, {"title": "Dune"}]
    for line in text.split("\n"):
        assert line == line.lstrip(), repr(line)
    assert text == json.dumps([{"title": "Gatsby"}, {"title": "Dune"}], indent=0)


def test_json_first_returns_array_with_one_element():
    p = run(["--json", "--first", "//title"], DOC)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"title": "Gatsby"}]


def test_json_first_compact_combined():
    p = run(["-j", "-f", "-c", "//author"], DOC)
    assert p.returncode == 0, err(p)
    text = out(p).rstrip("\n")
    assert json.loads(text) == [{"author": "Fitzgerald"}]
    for line in text.split("\n"):
        assert line == line.lstrip()


def test_json_with_infile(tmp_path):
    f = tmp_path / "doc.xml"
    f.write_bytes(DOC.encode("utf-8"))
    p = run(["--json", "//title", str(f)])
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"title": "Gatsby"}, {"title": "Dune"}]


def test_json_noop_on_text_nodes():
    p = run(["--json", "//title/text()"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Gatsby", "Dune"]


def test_json_noop_on_attributes():
    p = run(["--json", "//book/@id"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


# ---------- precedence ----------

def test_text_takes_precedence_over_json():
    p = run(["--json", "--text", "//title"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Gatsby", "Dune"]


def test_text_all_takes_precedence_over_json():
    p = run(["--json", "--text-all", "//book"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["GatsbyFitzgerald", "DuneHerbert"]


def test_text_all_takes_precedence_over_text_and_json():
    p = run(["--json", "--text", "--text-all", "//note"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hellobold"]


def test_json_no_effect_in_css_mode():
    base = run(["--css", "title"], DOC)
    p = run(["--css", "--json", "title"], DOC)
    assert p.returncode == 0, err(p)
    assert base.returncode == 0
    assert out(p) == out(base)
    assert out(p).strip() == "<title>Gatsby</title>"


def test_json_no_effect_in_css_text_mode():
    p = run(["--css", "--json", "title::text"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Gatsby", "Dune"]


# ---------- XPath union ----------

def test_xpath_union_default_output_first_element():
    p = run(["//title | //author"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<title>Gatsby</title>"


def test_xpath_union_text_nodes():
    p = run(["//b/text() | //c/text()"], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["two", "three"]


def test_xpath_union_with_text():
    p = run(["--text", "//b | //c"], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["two", "three"]


def test_xpath_union_text_all_concatenates_into_one_line():
    p = run(["--text-all", "//a | //b"], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "one x two\n"


def test_xpath_union_text_all_with_first_uses_first_node():
    p = run(["--text-all", "--first", "//a | //b"], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "one x\n"


def test_xpath_union_text_all_overrides_json():
    p = run(["--json", "--text-all", "//a | //b"], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "one x two\n"


def test_xpath_union_json_exports_all_matches():
    p = run(["--json", "//b | //c"], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [{"b": "two"}, {"c": "three"}]


def test_xpath_union_json_document_order():
    p = run(["--json", "//author | //title"], DOC)
    assert p.returncode == 0, err(p)
    assert json.loads(out(p)) == [
        {"title": "Gatsby"}, {"author": "Fitzgerald"},
        {"title": "Dune"}, {"author": "Herbert"},
    ]


@pytest.mark.parametrize("flag", ["--text", "--text-all"])
def test_xpath_union_with_text_subpath_flags_noop(flag):
    q = "//b/text() | //c/text()"
    base = run([q], UNION_DOC)
    p = run([flag, q], UNION_DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == out(base)
    assert lines(p) == ["two", "three"]


# ---------- CSS mode '|' ----------

@pytest.mark.parametrize("sel", ["a | b", "a||b"])
def test_css_pipe_rejected_reports_css_error(sel):
    p = run(["--css", sel], UNION_DOC)
    assert p.returncode == 1
    assert out(p) == ""
    assert "css" in err(p).lower()
