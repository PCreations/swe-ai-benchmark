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
    "<book id=\"b1\" lang=\"en\"><title>Gatsby</title><author>Fitzgerald</author></book>"
    "<book id=\"b2\" lang=\"fr\"><title>Les Miserables</title><author>Hugo</author></book>"
    "</library>"
)

OTHER = "<library><book id=\"s1\"><author>FromStdin</author></book></library>"


def write(tmp_path, name, content):
    path = tmp_path / name
    if isinstance(content, str):
        path.write_bytes(content.encode("utf-8"))
    else:
        path.write_bytes(content)
    return str(path)


# ---------- INFILE input ----------

def test_infile_read_without_stdin(tmp_path):
    f = write(tmp_path, "doc.xml", DOC)
    p = run(["//author/text()", f])
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Fitzgerald", "Hugo"]


def test_infile_takes_precedence_over_stdin(tmp_path):
    f = write(tmp_path, "doc.xml", DOC)
    p = run(["//author/text()", f], OTHER)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Fitzgerald", "Hugo"]
    assert "FromStdin" not in out(p)


def test_stdin_still_used_without_infile():
    p = run(["//author/text()"], OTHER)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["FromStdin"]


def test_extra_positional_args_ignored(tmp_path):
    f = write(tmp_path, "doc.xml", DOC)
    p = run(["//author/text()", f, "extra1", "does-not-exist.xml"], OTHER)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Fitzgerald", "Hugo"]


def test_infile_relative_path(tmp_path):
    write(tmp_path, "rel.xml", DOC)
    p = subprocess.run(
        [sys.executable, XJQ, "//book/@id", "rel.xml"],
        capture_output=True, timeout=30, cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
    )
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


def test_infile_utf8_text(tmp_path):
    f = write(tmp_path, "u.xml", "<r><t>café 日本</t></r>")
    p = run(["//t/text()", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "café 日本"


def test_infile_with_utf8_bom(tmp_path):
    f = write(tmp_path, "bom.xml", b"\xef\xbb\xbf" + "<r><t>café</t></r>".encode("utf-8"))
    p = run(["//t/text()", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "café"


def test_infile_with_xml_declaration(tmp_path):
    f = write(tmp_path, "decl.xml",
              '<?xml version="1.0" encoding="UTF-8"?>\n<r><t>ok</t></r>\n')
    p = run(["//t/text()", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "ok"


def test_infile_json_object_detected(tmp_path):
    f = write(tmp_path, "d.json", '{"name": "Ann", "age": 30}')
    p = run(["/root/name/text()", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "Ann"
    p = run(["/root/age/@type", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "int"


def test_infile_json_array_detected(tmp_path):
    f = write(tmp_path, "a.json", '[1, "two", true]')
    p = run(["/root/item/text()", f])
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "two", "true"]


def test_infile_json_with_bom(tmp_path):
    f = write(tmp_path, "b.json", b"\xef\xbb\xbf" + '{"k": "v"}'.encode("utf-8"))
    p = run(["/root/k/text()", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "v"


def test_infile_json_precedence_over_xml_stdin(tmp_path):
    f = write(tmp_path, "d.json", '{"author": "JsonAuthor"}')
    p = run(["//author/text()", f], OTHER)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "JsonAuthor"


def test_infile_with_css(tmp_path):
    f = write(tmp_path, "doc.xml", DOC)
    p = run(["--css", "book > title::text", f])
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Gatsby", "Les Miserables"]


def test_missing_infile_error(tmp_path):
    missing = str(tmp_path / "nope.xml")
    p = run(["//a", missing], DOC)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_directory_infile_error(tmp_path):
    p = run(["//a", str(tmp_path)], DOC)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


# ---------- --first ----------

@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_text_results(flag):
    p = run(["//author/text()", flag], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "Fitzgerald\n"


@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_attribute_results(flag):
    p = run([flag, "//book/@id"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "b1\n"


def test_first_element_results():
    p = run(["--first", "//author"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<author>Fitzgerald</author>"


def test_first_with_text_extraction():
    p = run(["--first", "-t", "//title"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "Gatsby\n"


def test_first_with_css_text():
    p = run(["--first", "--css", "author::text"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p) == "Fitzgerald\n"


def test_first_with_css_attribute_free_elements():
    p = run(["-f", "--css", "book"], DOC)
    assert p.returncode == 0, err(p)
    o = out(p)
    assert 'id="b1"' in o
    assert "b2" not in o


def test_first_no_match_silent():
    p = run(["--first", "//nonexistent/text()"], DOC)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_first_no_match_element_silent():
    p = run(["-f", "//nonexistent"], DOC)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_first_with_infile(tmp_path):
    f = write(tmp_path, "doc.xml", DOC)
    p = run(["-f", "//title/text()", f])
    assert p.returncode == 0, err(p)
    assert out(p) == "Gatsby\n"


def test_first_with_json_input():
    p = run(["-f", "/root/item/text()"], "[10, 20, 30]")
    assert p.returncode == 0, err(p)
    assert out(p) == "10\n"


def test_first_scalar_result_unchanged():
    p = run(["-f", "count(//book)"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "2"


# ---------- --compact ----------

@pytest.mark.parametrize("flag", ["-c", "--compact"])
def test_compact_element_output(flag):
    p = run(["/r/a", flag], "<r><a><b>x</b><c>y</c></a></r>")
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<a><b>x</b><c>y</c></a>"


def test_compact_nested_element_single_line():
    p = run(["-c", "//book"], DOC)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == (
        '<book id="b1" lang="en"><title>Gatsby</title>'
        "<author>Fitzgerald</author></book>"
    )


def test_compact_does_not_change_text_output():
    p = run(["-c", "//author/text()"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Fitzgerald", "Hugo"]


def test_compact_does_not_change_attribute_output():
    p = run(["--compact", "//book/@lang"], DOC)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["en", "fr"]


def test_without_compact_still_pretty():
    p = run(["/r/a"], "<r><a><b>x</b><c>y</c></a></r>")
    assert p.returncode == 0, err(p)
    assert len(lines(p)) == 4


def test_compact_json_input():
    p = run(["-c", "/root"], '{"a": "x", "n": [1, 2]}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == (
        '<root><a type="str">x</a><n type="list">'
        '<item type="int">1</item><item type="int">2</item></n></root>'
    )


def test_compact_json_infile(tmp_path):
    f = write(tmp_path, "d.json", '{"p": {"q": true}}')
    p = run(["--compact", "/root/p", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == '<p type="dict"><q type="bool">true</q></p>'


def test_compact_with_css():
    p = run(["-c", "--css", "a"], "<r><a><b>x</b><c>y</c></a></r>")
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "<a><b>x</b><c>y</c></a>"


def test_compact_and_first_combined(tmp_path):
    f = write(tmp_path, "doc.xml", DOC)
    p = run(["-c", "-f", "//book", f])
    assert p.returncode == 0, err(p)
    assert out(p).strip() == (
        '<book id="b1" lang="en"><title>Gatsby</title>'
        "<author>Fitzgerald</author></book>"
    )


def test_compact_no_match_silent():
    p = run(["-c", "//nothing"], DOC)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""
