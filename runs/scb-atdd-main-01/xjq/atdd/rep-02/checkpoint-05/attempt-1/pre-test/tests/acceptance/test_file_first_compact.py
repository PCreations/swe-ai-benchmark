"""Acceptance tests: INFILE input, --first / -f, --compact / -c."""
import xml.etree.ElementTree as ET

import pytest

LIBRARY = (
    "<library>"
    '<book id="b1" lang="en"><title>The Hobbit</title><year>1937</year></book>'
    '<book id="b2" lang="fr"><title>Le Petit Prince</title><year>1943</year></book>'
    "</library>"
)

OTHER = "<library><book id='s1'><title>From Stdin</title><year>2000</year></book></library>"


def out(proc):
    return proc.stdout.decode("utf-8")


def err(proc):
    return proc.stderr.decode("utf-8")


def lines(proc):
    return out(proc).rstrip("\n").split("\n")


def write(tmp_path, name, content):
    path = tmp_path / name
    if isinstance(content, str):
        content = content.encode("utf-8")
    path.write_bytes(content)
    return str(path)


# ---------- INFILE ----------

def test_infile_read_with_empty_stdin(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["//year/text()", f], "")
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1937", "1943"]


def test_infile_takes_precedence_over_stdin(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["//title/text()", f], OTHER)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]
    assert "From Stdin" not in out(p)


def test_infile_with_options_before(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["--css", "book > title", f], OTHER)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "title" and root.text == "The Hobbit"


def test_extra_positional_args_ignored(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["//book/@id", f, "extra1", "extra2"], OTHER)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


def test_extra_positional_arg_naming_missing_file_ignored(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["//book/@id", f, str(tmp_path / "nope-missing.xml")], "")
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


def test_infile_utf8_non_ascii(run, tmp_path):
    f = write(tmp_path, "u.xml", "<r><n>café 日本</n></r>")
    p = run(["//n/text()", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "café 日本"


def test_infile_utf8_bom_xml(run, tmp_path):
    f = write(tmp_path, "bom.xml", b"\xef\xbb\xbf" + "<r><n>oké</n></r>".encode("utf-8"))
    p = run(["//n/text()", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "oké"


def test_infile_with_xml_declaration(run, tmp_path):
    f = write(tmp_path, "decl.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<r><n>v</n></r>')
    p = run(["//n/text()", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "v"


def test_infile_json_object_autodetected(run, tmp_path):
    f = write(tmp_path, "d.json", '{"name": "alice", "age": 30}')
    p = run(["/root/name/text()", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "alice"


def test_infile_json_array_autodetected(run, tmp_path):
    f = write(tmp_path, "d.json", '[1, 2, 3]')
    p = run(["/root/item/text()", f], OTHER)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "2", "3"]


def test_infile_json_with_bom(run, tmp_path):
    f = write(tmp_path, "bom.json", b"\xef\xbb\xbf" + b'{"k": "v"}')
    p = run(["/root/k/text()", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "v"


def test_infile_json_type_attribute(run, tmp_path):
    f = write(tmp_path, "d.json", '{"n": 1.5}')
    p = run(["/root/n/@type", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "float"


def test_infile_missing_file_error(run, tmp_path):
    p = run(["//a", str(tmp_path / "missing.xml")], "")
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_infile_missing_file_error_even_with_valid_stdin(run, tmp_path):
    p = run(["//year/text()", str(tmp_path / "missing.xml")], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_infile_directory_is_unreadable(run, tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    p = run(["//a", str(d)], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_infile_invalid_xml_is_error(run, tmp_path):
    f = write(tmp_path, "bad.xml", "<r><unclosed></r>")
    p = run(["//r", f], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


# ---------- --first ----------

@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_text_results(run, flag):
    p = run([flag, "//title/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == "The Hobbit\n"


@pytest.mark.parametrize("flag", ["-f", "--first"])
def test_first_attribute_results(run, flag):
    p = run([flag, "//book/@id"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == "b1\n"


def test_first_flag_after_query(run):
    p = run(["//book/@lang", "--first"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == "en\n"


def test_first_element_results(run):
    p = run(["--first", "//book"], LIBRARY)
    assert p.returncode == 0, err(p)
    text = out(p)
    assert "b2" not in text and "Petit Prince" not in text
    root = ET.fromstring(text.strip())
    assert root.tag == "book" and root.get("id") == "b1"


def test_first_single_result_unchanged(run):
    p = run(["-f", "//book[@id='b2']/year/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == "1943\n"


@pytest.mark.parametrize("query", ["//missing", "//book/@nope", "//nothing/text()"])
def test_first_no_match_silent(run, query):
    p = run(["--first", query], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_first_with_infile(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["-f", "//year/text()", f], OTHER)
    assert p.returncode == 0, err(p)
    assert out(p) == "1937\n"


def test_first_with_json_input(run):
    p = run(["-f", "/root/item/text()"], '["x", "y", "z"]')
    assert p.returncode == 0, err(p)
    assert out(p) == "x\n"


def test_first_with_css_descendant_text(run):
    p = run(["--css", "-f", "title::text"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == "The Hobbit\n"


# ---------- --compact ----------

@pytest.mark.parametrize("flag", ["-c", "--compact"])
def test_compact_element_output(run, flag):
    xml = "<root><outer><inner>v</inner><other a=\"1\"/></outer></root>"
    p = run([flag, "//outer"], xml)
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == '<outer><inner>v</inner><other a="1"/></outer>'
    assert out(p).rstrip("\n").count("\n") == 0


def test_compact_root_element(run):
    p = run(["-c", "/library"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == LIBRARY


def test_compact_multiple_matches_first_only(run):
    p = run(["--compact", "//book"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == (
        '<book id="b1" lang="en"><title>The Hobbit</title><year>1937</year></book>'
    )


def test_compact_does_not_affect_text_results(run):
    p = run(["-c", "//title/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_compact_does_not_affect_attribute_results(run):
    p = run(["-c", "//book/@id"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


def test_compact_no_match_silent(run):
    p = run(["-c", "//missing"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_compact_json_input(run):
    p = run(["-c", "/root/a"], '{"a": {"b": 1, "c": "x"}}')
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == (
        '<a type="dict"><b type="int">1</b><c type="str">x</c></a>'
    )


def test_compact_json_infile(run, tmp_path):
    f = write(tmp_path, "d.json", '{"a": [true, null]}')
    p = run(["--compact", "/root/a", f], "")
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == (
        '<a type="list"><item type="bool">true</item><item type="null"/></a>'
    )


def test_compact_with_css(run):
    p = run(["--css", "-c", "book"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == (
        '<book id="b1" lang="en"><title>The Hobbit</title><year>1937</year></book>'
    )


def test_without_compact_still_pretty(run):
    p = run(["//book"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n").count("\n") >= 2


def test_compact_and_first_combined(run, tmp_path):
    f = write(tmp_path, "lib.xml", LIBRARY)
    p = run(["-c", "-f", "//book", f], OTHER)
    assert p.returncode == 0, err(p)
    assert out(p).rstrip("\n") == (
        '<book id="b1" lang="en"><title>The Hobbit</title><year>1937</year></book>'
    )
