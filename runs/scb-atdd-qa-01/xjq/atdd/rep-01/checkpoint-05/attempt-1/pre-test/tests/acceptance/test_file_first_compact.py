"""Acceptance tests for INFILE input, --first and --compact."""
import json
import xml.etree.ElementTree as ET

import pytest

CATALOG = """<?xml version="1.0"?>
<catalog>
  <book id="b1" lang="en">
    <title>The Great Gatsby</title>
    <author>F. Scott Fitzgerald</author>
  </book>
  <book id="b2" lang="fr">
    <title>Les Misérables</title>
    <author>Victor Hugo</author>
  </book>
  <book id="b3" lang="de">
    <title>Faust</title>
    <author>Goethe</author>
  </book>
</catalog>
"""

FLAT = (
    '<catalog><book id="b1"><title>Gatsby</title><author>Fitz</author></book>'
    '<book id="b2"><title>Miserables</title><author>Hugo</author></book>'
    "</catalog>"
)

OTHER = "<other><book id='stdin'><title>From stdin</title></book></other>"


def lines(out):
    return [l for l in out.splitlines() if l.strip()]


def write(tmp_path, name, content):
    p = tmp_path / name
    if isinstance(content, str):
        p.write_bytes(content.encode("utf-8"))
    else:
        p.write_bytes(content)
    return str(p)


# ---------- INFILE ----------

def test_infile_xml(run, tmp_path):
    f = write(tmp_path, "cat.xml", CATALOG)
    p = run(["//title/text()", f])
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["The Great Gatsby", "Les Misérables", "Faust"]


def test_infile_takes_precedence_over_stdin(run, tmp_path):
    f = write(tmp_path, "cat.xml", CATALOG)
    p = run(["//book/@id", f], OTHER)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["b1", "b2", "b3"]


def test_stdin_still_used_without_infile(run):
    p = run(["//book/@id"], OTHER)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["stdin"]


def test_extra_positional_args_ignored(run, tmp_path):
    f = write(tmp_path, "cat.xml", CATALOG)
    p = run(["//book/@lang", f, "extra1", "extra2"], OTHER)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["en", "fr", "de"]


def test_infile_with_utf8_bom_xml(run, tmp_path):
    f = write(tmp_path, "bom.xml", b"\xef\xbb\xbf" + FLAT.encode("utf-8"))
    p = run(["//author/text()", f])
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["Fitz", "Hugo"]


def test_infile_utf8_non_ascii(run, tmp_path):
    f = write(tmp_path, "u.xml", "<r><n>Ünïcødé — 日本</n></r>")
    p = run(["/r/n/text()", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "Ünïcødé — 日本"


def test_infile_json_object(run, tmp_path):
    f = write(tmp_path, "d.json", json.dumps({"name": "Alice", "tags": ["x", "y"]}))
    p = run(["/root/tags/item/text()", f])
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["x", "y"]


def test_infile_json_array(run, tmp_path):
    f = write(tmp_path, "d.json", json.dumps([1, 2, 3]))
    p = run(["count(/root/item)", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "3"


def test_infile_json_with_bom(run, tmp_path):
    f = write(tmp_path, "bom.json", b"\xef\xbb\xbf" + b'{"a": {"b": "deep"}}')
    p = run(["/root/a/b/text()", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "deep"


def test_infile_json_with_leading_whitespace(run, tmp_path):
    f = write(tmp_path, "ws.json", '\n  \t{"k": "v"}\n')
    p = run(["/root/k/text()", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "v"


def test_infile_with_css(run, tmp_path):
    f = write(tmp_path, "cat.xml", CATALOG)
    p = run(["--css", "book[lang='de'] > author::text", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "Goethe"


def test_missing_infile_errors(run, tmp_path):
    missing = str(tmp_path / "does-not-exist.xml")
    p = run(["//book", missing], CATALOG)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


def test_unreadable_infile_directory_errors(run, tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    p = run(["//book", str(d)], CATALOG)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


def test_infile_invalid_xml_errors(run, tmp_path):
    f = write(tmp_path, "bad.xml", "<a><b></a>")
    p = run(["//b", f])
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


# ---------- --first ----------

@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_text_results(run, flag):
    p = run([flag, "//title/text()"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "The Great Gatsby\n"


def test_first_attribute_results(run):
    p = run(["--first", "//book/@id"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "b1\n"


def test_first_flag_after_query(run):
    p = run(["//book/@lang", "-f"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "en\n"


def test_first_node_results(run):
    p = run(["-f", "//book"], CATALOG)
    assert p.returncode == 0, p.stderr
    el = ET.fromstring(p.stdout.strip())
    assert el.tag == "book"
    assert el.get("id") == "b1"
    assert "Hugo" not in p.stdout
    assert "Goethe" not in p.stdout


def test_first_with_predicate_order(run):
    p = run(["-f", "//book[@lang != 'en']/title/text()"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "Les Misérables\n"


def test_first_with_text_flag(run):
    p = run(["-f", "-t", "//author"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "F. Scott Fitzgerald\n"


def test_first_with_text_all_flag(run):
    p = run(["--first", "--text-all", "//book"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["The Great Gatsby F. Scott Fitzgerald"]


def test_first_with_css_text(run):
    p = run(["--css", "-f", "author::text"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "F. Scott Fitzgerald\n"


def test_first_no_match_silent(run):
    p = run(["-f", "//magazine/@id"], CATALOG)
    assert p.returncode == 0
    assert p.stdout == ""
    assert p.stderr == ""


def test_first_no_match_node_silent(run):
    p = run(["--first", "//magazine"], CATALOG)
    assert p.returncode == 0
    assert p.stdout == ""
    assert p.stderr == ""


def test_first_scalar_result_unchanged(run):
    p = run(["-f", "count(//book)"], CATALOG)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "3"


def test_first_with_infile(run, tmp_path):
    f = write(tmp_path, "cat.xml", CATALOG)
    p = run(["-f", "//author/text()", f], OTHER)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "F. Scott Fitzgerald\n"


def test_first_with_json_input(run):
    doc = json.dumps({"tags": ["a", "b", "c"]})
    p = run(["-f", "/root/tags/item/text()"], doc)
    assert p.returncode == 0, p.stderr
    assert p.stdout == "a\n"


# ---------- --compact ----------

@pytest.mark.parametrize("flag", ["-c", "--compact"])
def test_compact_node_output(run, flag):
    p = run([flag, "//book[@id='b2']"], FLAT)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == (
        '<book id="b2"><title>Miserables</title><author>Hugo</author></book>'
    )


def test_compact_output_single_line(run):
    p = run(["-c", "/catalog"], FLAT)
    assert p.returncode == 0, p.stderr
    assert len(lines(p.stdout)) == 1
    assert p.stdout.strip() == FLAT


def test_default_output_is_pretty_printed(run):
    p = run(["//book[@id='b2']"], FLAT)
    assert p.returncode == 0, p.stderr
    assert len(lines(p.stdout)) == 4


def test_compact_does_not_affect_text_results(run):
    p = run(["-c", "//title/text()"], FLAT)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["Gatsby", "Miserables"]


def test_compact_does_not_affect_attribute_results(run):
    p = run(["--compact", "//book/@id"], FLAT)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["b1", "b2"]


def test_compact_leaf_element(run):
    p = run(["-c", "//book[@id='b1']/author"], FLAT)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "<author>Fitz</author>"


def test_compact_json_input(run):
    doc = json.dumps({"a": {"b": 1, "c": "x"}})
    p = run(["-c", "/root/a"], doc)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == (
        '<a type="dict"><b type="int">1</b><c type="str">x</c></a>'
    )


def test_compact_json_infile(run, tmp_path):
    f = write(tmp_path, "d.json", json.dumps({"l": [True, None]}))
    p = run(["--compact", "/root/l", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == (
        '<l type="list"><item type="bool">true</item><item type="null"/></l>'
    )


def test_compact_and_first_combined(run):
    p = run(["-c", "-f", "//book"], FLAT)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == (
        '<book id="b1"><title>Gatsby</title><author>Fitz</author></book>'
    )


def test_combined_short_flags_fc(run, tmp_path):
    f = write(tmp_path, "flat.xml", FLAT)
    p = run(["-fc", "//book", f])
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == (
        '<book id="b1"><title>Gatsby</title><author>Fitz</author></book>'
    )


def test_compact_with_css(run):
    p = run(["--css", "-c", "book#b2"], FLAT)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == (
        '<book id="b2"><title>Miserables</title><author>Hugo</author></book>'
    )
