import xml.etree.ElementTree as ET

LIBRARY = (
    "<library>"
    '<book id="b1" lang="en"><title>  The   Hobbit\n  </title><year>1937</year></book>'
    '<book id="b2" lang="fr"><title>Le Petit Prince</title><year>1943</year></book>'
    "</library>"
)

MIXED = "<r><p>Hello   <b>bold</b></p><p>  Second\n  para <i>it</i></p></r>"
NESTED = "<r><div>Hello <b>big</b> world</div></r>"


def out(proc):
    return proc.stdout.decode("utf-8")


def err(proc):
    return proc.stderr.decode("utf-8")


def lines(proc):
    return out(proc).rstrip("\n").split("\n")


# ---------- CSS mode: element output ----------

def test_css_element_output_is_xml(run):
    p = run(["--css", "book[lang=fr]"], LIBRARY)
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "book"
    assert root.get("id") == "b2"
    assert root.find("title").text.strip() == "Le Petit Prince"


def test_css_element_output_pretty_printed(run):
    xml = "<root><outer><inner>v</inner></outer></root>"
    p = run(["--css", "outer"], xml)
    assert p.returncode == 0, err(p)
    ls = out(p).strip("\n").split("\n")
    assert len(ls) >= 3, out(p)
    assert ls[0].strip().startswith("<outer")
    assert ls[-1].strip() == "</outer>"
    inner = [l for l in ls if "<inner>" in l]
    assert inner and inner[0].startswith((" ", "\t")), out(p)


def test_css_no_match(run):
    p = run(["--css", "missing"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""


def test_css_child_combinator_element(run):
    p = run(["--css", "book > year"], "<r><book><year>2001</year></book><year>9</year></r>")
    assert p.returncode == 0, err(p)
    root = ET.fromstring(out(p).strip())
    assert root.tag == "year" and root.text == "2001"


# ---------- CSS ::text ----------

def test_css_direct_text_multi_match(run):
    p = run(["--css", "title::text"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_css_direct_text_with_id_selector(run):
    p = run(["--css", "#b2 title::text"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert out(p) == "Le Petit Prince\n"


def test_css_direct_text_excludes_child_text(run):
    p = run(["--css", "p::text"], MIXED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "Second para"]
    assert "bold" not in out(p)
    assert "it" not in out(p).split()


def test_css_descendant_text_one_node_per_line(run):
    p = run(["--css", "div ::text"], NESTED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "big", "world"]


def test_css_descendant_text_multiple_elements(run):
    p = run(["--css", "book ::text"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "1937", "Le Petit Prince", "1943"]


def test_css_comma_direct_text(run):
    p = run(["--css", "a::text, b::text"], "<r><a> 1 </a><b>2</b></r>")
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "2"]


def test_css_comma_descendant_text(run):
    xml = "<r><a>x<i>y</i></a><b>z</b></r>"
    p = run(["--css", "a ::text, b ::text"], xml)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["x", "y", "z"]


def test_css_mixed_text_modes_is_error(run):
    p = run(["--css", "title::text, year ::text"], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_css_text_no_match(run):
    p = run(["--css", "missing::text"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""


# ---------- invalid CSS ----------

def test_invalid_css_selector(run):
    p = run(["--css", "book["], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_invalid_css_selector_garbage(run):
    p = run(["--css", "!!!"], LIBRARY)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


# ---------- --text / --text-all with XPath ----------

def test_xpath_text_flag_multi_match(run):
    p = run(["--text", "//title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_xpath_short_t_flag(run):
    p = run(["-t", "//year"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1937", "1943"]


def test_xpath_text_flag_after_query(run):
    p = run(["//year", "--text"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1937", "1943"]


def test_xpath_text_flag_direct_only(run):
    p = run(["--text", "//p[1]"], MIXED)
    assert p.returncode == 0, err(p)
    assert out(p) == "Hello\n"


def test_xpath_text_all_includes_descendants(run):
    p = run(["--text-all", "//p[1]"], MIXED)
    assert p.returncode == 0, err(p)
    assert out(p) in ("Hello bold\n", "Hello\nbold\n")


def test_xpath_text_all_single_nested_node(run):
    xml = "<r><w><x><y>  deep   value </y></x></w></r>"
    p = run(["--text-all", "//w"], xml)
    assert p.returncode == 0, err(p)
    assert out(p) == "deep value\n"


def test_text_all_wins_over_text(run):
    p = run(["--text", "--text-all", "//p[1]"], MIXED)
    assert p.returncode == 0, err(p)
    assert "bold" in out(p)
    assert out(p) in ("Hello bold\n", "Hello\nbold\n")


def test_text_all_wins_over_text_reverse_order(run):
    p = run(["--text-all", "-t", "//p[1]"], MIXED)
    assert p.returncode == 0, err(p)
    assert out(p) in ("Hello bold\n", "Hello\nbold\n")


def test_text_flag_noop_on_xpath_text_query(run):
    p = run(["--text", "//title/text()"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_text_all_flag_noop_on_xpath_text_query(run):
    p = run(["--text-all", "//p/text()"], MIXED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "Second para"]


def test_text_flag_no_match(run):
    p = run(["--text", "//missing"], LIBRARY)
    assert p.returncode == 0
    assert out(p) == ""


# ---------- --text / --text-all with CSS ----------

def test_css_with_text_flag(run):
    p = run(["--css", "--text", "title"], LIBRARY)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["The Hobbit", "Le Petit Prince"]


def test_css_with_text_flag_direct_only(run):
    p = run(["--css", "-t", "div"], NESTED)
    assert p.returncode == 0, err(p)
    assert "big" not in out(p)
    assert out(p) in ("Hello world\n", "Hello\nworld\n")


def test_css_with_text_all_flag(run):
    xml = "<r><w><x><y>  deep   value </y></x></w></r>"
    p = run(["--css", "--text-all", "w"], xml)
    assert p.returncode == 0, err(p)
    assert out(p) == "deep value\n"


def test_css_text_query_ignores_text_all_flag(run):
    p = run(["--css", "--text-all", "p::text"], MIXED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "Second para"]


def test_css_descendant_text_query_ignores_text_flag(run):
    p = run(["--css", "--text", "div ::text"], NESTED)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["Hello", "big", "world"]
