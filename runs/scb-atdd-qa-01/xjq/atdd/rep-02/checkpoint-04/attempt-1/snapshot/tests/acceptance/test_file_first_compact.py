"""Checkpoint 4: INFILE input, --first, --compact."""
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
XJQ = ROOT / "xjq.py"
DATA = Path(__file__).resolve().parent / "data_cp4"


def run(args, stdin=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    kwargs = {}
    if stdin is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = stdin
    return subprocess.run(
        [sys.executable, str(XJQ), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        cwd=str(ROOT),
        env=env,
        **kwargs,
    )


def lines(r):
    return [l for l in r.stdout.splitlines() if l.strip()]


DOC = (
    "<library>"
    '<book id="b1"><title>First</title><author>Alice</author></book>'
    '<book id="b2"><title>Second</title><author>Bob</author></book>'
    '<book id="b3"><title>Third</title><author>Carol</author></book>'
    "</library>"
)


# ---------------- INFILE ----------------

def test_infile_read_without_stdin():
    r = run(["//author/text()", str(DATA / "library.xml")])
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice", "Bob"]


def test_infile_takes_precedence_over_stdin():
    r = run(["//author/text()", str(DATA / "library.xml")], "<a><author>stdin</author></a>")
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice", "Bob"]
    assert "stdin" not in r.stdout


def test_infile_used_even_when_stdin_empty():
    r = run(["//title/text()", str(DATA / "library.xml")], "")
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["The First Book", "Second Book"]


def test_infile_relative_path(tmp_path):
    (tmp_path / "rel.xml").write_text("<a><b>rel</b></a>", encoding="utf-8")
    r = subprocess.run(
        [sys.executable, str(XJQ), "//b/text()", "rel.xml"],
        capture_output=True, text=True, timeout=30, cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "rel"


def test_extra_positional_args_ignored():
    r = run(["//author/text()", str(DATA / "library.xml"), "extra1", "does-not-exist.xml"])
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice", "Bob"]


def test_infile_with_utf8_bom(tmp_path):
    f = tmp_path / "bom.xml"
    f.write_bytes(b"\xef\xbb\xbf<a><b>bom-ok</b></a>")
    r = run(["//b/text()", str(f)])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "bom-ok"


def test_infile_with_encoding_declaration(tmp_path):
    f = tmp_path / "decl.xml"
    f.write_bytes('<?xml version="1.0" encoding="UTF-8"?>\n<a><b>café</b></a>\n'.encode("utf-8"))
    r = run(["//b/text()", str(f)])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "café"


def test_infile_utf8_non_ascii(tmp_path):
    f = tmp_path / "u.xml"
    f.write_bytes("<a><b>日本語 ünïcödé</b></a>".encode("utf-8"))
    r = run(["//b/text()", str(f)])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "日本語 ünïcödé"


def test_infile_json_object_detected():
    r = run(["//name/text()", str(DATA / "data.json")])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Alice"


def test_infile_json_types():
    r = run(["//tags/item/@type", str(DATA / "data.json")])
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["str", "str"]
    r = run(["name(/*)", str(DATA / "data.json")])
    assert r.stdout.strip() == "root"


def test_infile_json_array_detected(tmp_path):
    f = tmp_path / "arr.json"
    f.write_text('  [1, "two", {"k": true}]\n', encoding="utf-8")
    r = run(["count(/root/item)", str(f)])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "3"


def test_infile_json_with_bom(tmp_path):
    f = tmp_path / "bom.json"
    f.write_bytes(b'\xef\xbb\xbf{"x": "bomjson"}')
    r = run(["//x/text()", str(f)])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "bomjson"


def test_infile_json_takes_precedence_over_xml_stdin():
    r = run(["name(/*)", str(DATA / "data.json")], "<other/>")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "root"


def test_infile_missing_file_errors():
    r = run(["//b", str(DATA / "no-such-file.xml")], "<a><b>hi</b></a>")
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert r.stdout == ""


def test_infile_directory_is_unreadable(tmp_path):
    r = run(["//b", str(tmp_path)])
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert r.stdout == ""


def test_infile_malformed_xml_errors(tmp_path):
    f = tmp_path / "bad.xml"
    f.write_text("<a><b></a>", encoding="utf-8")
    r = run(["//b", str(f)])
    assert r.returncode == 1
    assert r.stderr.strip() != ""


def test_infile_with_css():
    r = run(["--css", "book[lang=fr] > author::text", str(DATA / "library.xml")])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Bob"


# ---------------- --first ----------------

@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_text_results(flag):
    r = run([flag, "//author/text()"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice"]


def test_without_first_all_text_results():
    r = run(["//author/text()"], DOC)
    assert lines(r) == ["Alice", "Bob", "Carol"]


@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_attribute_results(flag):
    r = run([flag, "//book/@id"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["b1"]


def test_first_xml_node_result():
    r = run(["--first", "//book"], DOC)
    assert r.returncode == 0, r.stderr
    el = ET.fromstring(r.stdout.strip())
    assert el.get("id") == "b1"
    assert "b2" not in r.stdout and "b3" not in r.stdout


def test_first_text_flag():
    r = run(["--first", "--text", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice"]


def test_first_css_text():
    r = run(["--first", "--css", "title::text"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["First"]


def test_first_respects_document_order_with_predicate():
    r = run(["-f", "//book[@id!='b1']/title/text()"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Second"]


@pytest.mark.parametrize("query", ["//nothing", "//nothing/text()", "//book/@missing"])
def test_first_no_match_silent(query):
    r = run(["--first", query], DOC)
    assert r.returncode == 0
    assert r.stdout == ""
    assert r.stderr == ""


def test_first_scalar_result_unchanged():
    r = run(["--first", "count(//book)"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "3"


def test_first_flag_after_query_and_infile():
    r = run(["//author/text()", str(DATA / "library.xml"), "--first"])
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice"]


def test_first_on_json_input():
    r = run(["-f", "//item/text()"], '{"tags": ["x", "y", "z"]}')
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["x"]


# ---------------- --compact ----------------

@pytest.mark.parametrize("flag", ["-c", "--compact"])
def test_compact_xml_node(flag):
    r = run([flag, "/a"], "<a><b><c>x</c></b><d/></a>")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "<a><b><c>x</c></b><d/></a>"
    assert len(lines(r)) == 1


def test_compact_nested_element():
    r = run(["--compact", "//book[@id='b2']"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '<book id="b2"><title>Second</title><author>Bob</author></book>'


def test_non_compact_still_pretty():
    r = run(["/a"], "<a><b><c>x</c></b></a>")
    assert len(lines(r)) > 1


def test_compact_does_not_affect_text_results():
    r = run(["-c", "//author/text()"], DOC)
    assert r.returncode == 0, r.stderr
    assert lines(r) == ["Alice", "Bob", "Carol"]


def test_compact_json_input():
    r = run(["--compact", "/root"], '{"a": "x", "b": 2, "c": [true]}')
    assert r.returncode == 0, r.stderr
    out = r.stdout.strip()
    assert len(lines(r)) == 1
    assert out.startswith("<root>") and out.endswith("</root>")
    el = ET.fromstring(out)
    assert [c.tag for c in el] == ["a", "b", "c"]
    assert el[0].get("type") == "str" and el[0].text == "x"
    assert el[1].get("type") == "int" and el[1].text == "2"
    assert el[2].get("type") == "list"
    assert el[2][0].tag == "item" and el[2][0].text == "true"
    assert el[2][0].get("type") == "bool"
    assert "\n" not in out and "  <" not in out


def test_compact_json_infile():
    r = run(["-c", "//addr", str(DATA / "data.json")])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '<addr type="dict"><city type="str">Paris</city></addr>'


def test_compact_and_first_combined():
    r = run(["-c", "-f", "//book"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '<book id="b1"><title>First</title><author>Alice</author></book>'


def test_compact_first_with_css_and_infile(tmp_path):
    f = tmp_path / "x.xml"
    f.write_text("<r><p><i>1</i></p><p><i>2</i></p></r>", encoding="utf-8")
    r = run(["--css", "p", str(f), "--compact", "--first"])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "<p><i>1</i></p>"
