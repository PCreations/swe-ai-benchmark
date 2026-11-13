import xml.etree.ElementTree as ET

LIBRARY = (
    "<library>"
    '<book id="b1" lang="en"><title>  The   Hobbit\n  </title><year>1937</year></book>'
    '<book id="b2" lang="fr"><title>Le Petit Prince</title><year>1943</year></book>'
    "</library>"
)


def out(proc):
    return proc.stdout.decode("utf-8")


def err(proc):
    return proc.stderr.decode("utf-8")


def lines(proc):
    return out(proc).rstrip("\n").split("\n")


# ---------- text / attribute results ----------

def test_single_text_result_is_stripped_and_collapsed(run):
    p = run(["//book[@id='b1']/title/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "The Hobbit"


def test_multiple_text_results_joined_by_newline(run):
    p = run(["//title/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_attribute_results(run):
    p = run(["//book/@id"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["b1", "b2"]


def test_single_attribute_result(run):
    p = run(["//book[@id='b2']/@lang"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "fr"


def test_attribute_whitespace_collapsed(run):
    xml = '<r><e note="  a   b \t c  "/></r>'
    p = run(["//e/@note"], xml)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "a b c"


def test_text_with_internal_newlines_collapsed(run):
    xml = "<r><p>\n   line one\n\n   line   two\n</p></r>"
    p = run(["/r/p/text()"], xml)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "line one line two"


def test_positional_predicate(run):
    p = run(["//book[2]/year/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "1943"


def test_no_stderr_on_success(run):
    p = run(["//year/text()"], LIBRARY)
    assert p.returncode == 0
    assert err(p) == ""
    assert lines(p) == ["1937", "1943"]


# ---------- XML node results ----------

def test_element_result_is_serialized_xml(run):
    p = run(["//book[@id='b2']"], LIBRARY)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "book"
    assert root.get("id") == "b2"
    assert root.get("lang") == "fr"
    assert root.find("title").text.strip() == "Le Petit Prince"
    assert root.find("year").text.strip() == "1943"


def test_element_result_is_pretty_printed(run):
    xml = "<root><outer><inner>v</inner></outer></root>"
    p = run(["//outer"], xml)
    assert p.returncode == 0, err(p)
    text = out(p).strip("\n")
    ls = text.split("\n")
    assert len(ls) >= 3, text
    assert ls[0].strip().startswith("<outer")
    assert ls[-1].strip() == "</outer>"
    inner = [l for l in ls if "<inner>" in l]
    assert inner, text
    assert inner[0].startswith((" ", "\t")), text


def test_multiple_element_matches_outputs_only_first(run):
    p = run(["//book"], LIBRARY)
    assert p.returncode == 0, err(p)
    text = out(p)
    assert "b1" in text
    assert "Hobbit" in text
    assert "b2" not in text
    assert "Petit Prince" not in text
    root = ET.fromstring(text.strip())
    assert root.tag == "book" and root.get("id") == "b1"


def test_leaf_element_result(run):
    p = run(["//year"], LIBRARY)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "year"
    assert root.text == "1937"
    assert "1943" not in out(p)


def test_root_element_result(run):
    xml = "<a><b>1</b><c>2</c></a>"
    p = run(["/a"], xml)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "a"
    assert [c.tag for c in root] == ["b", "c"]
    assert root.find("c").text == "2"


# ---------- case sensitivity ----------

CASED = "<Root><Item>upper</Item><item>lower</item></Root>"


def test_case_sensitive_matching_upper(run):
    p = run(["//Item/text()"], CASED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["upper"]


def test_case_sensitive_matching_lower(run):
    p = run(["//item/text()"], CASED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["lower"]


def test_case_sensitive_no_match(run):
    p = run(["//ITEM"], CASED)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


# ---------- no match ----------

def test_no_match_element(run):
    p = run(["//missing"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_no_match_attribute(run):
    p = run(["//book/@nope"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


def test_no_match_text(run):
    p = run(["//book[@id='zzz']/title/text()"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""
    assert err(p) == ""


# ---------- INFILE positional ----------

def test_infile_missing_is_error_even_with_stdin(run):
    # Changed by the file-input checkpoint: INFILE is now read and takes
    # precedence over stdin, so a missing file is an error (exit 1).
    p = run(["//year/text()", "does-not-exist-12345.xml"], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


# ---------- errors ----------

def test_invalid_xpath(run):
    p = run(["//book[@id="], LIBRARY)
    assert p.returncode == 1
    assert "xpath" in err(p).lower()
    assert out(p) == ""


def test_invalid_xpath_empty_step(run):
    p = run(["//["], LIBRARY)
    assert p.returncode == 1
    assert "xpath" in err(p).lower()


def test_malformed_xml(run):
    p = run(["//a"], "<a><b></a>")
    assert p.returncode == 1
    e = err(p).lower()
    assert "xml" in e or "parse" in e
    assert out(p) == ""


def test_empty_input(run):
    p = run(["//a"], "")
    assert p.returncode == 1
    e = err(p).lower()
    assert "xml" in e or "parse" in e
    assert out(p) == ""


def test_whitespace_only_input(run):
    p = run(["//a"], "   \n  ")
    assert p.returncode == 1
    e = err(p).lower()
    assert "xml" in e or "parse" in e
