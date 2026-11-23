import xml.etree.ElementTree as ET

LIB = """<?xml version="1.0"?>
<library>
  <shelf name="s1">
    <book id="b1" lang="en" class="classic novel">
      <title>  The   Great
          Gatsby  </title>
      <author>F. Scott Fitzgerald</author>
    </book>
    <book id="b2" lang="fr">
      <title>Les Misérables</title>
      <author>Victor Hugo</author>
    </book>
  </shelf>
  <note>Intro <b>bold   part</b> tail text</note>
</library>
"""


def lines(out):
    return [l for l in out.splitlines() if l.strip()]


# ---------- CSS element output ----------

def test_css_single_element_serialized_pretty(run):
    p = run(["--css", "book[id='b2']"], LIB)
    assert p.returncode == 0, p.stderr
    ls = lines(p.stdout)
    assert ls[0].strip().startswith("<book")
    assert ls[-1].strip() == "</book>"
    assert len(ls) == 4, p.stdout
    indent = lambda s: len(s) - len(s.lstrip())
    assert indent(ls[1]) > indent(ls[0])
    assert ls[1].strip() == "<title>Les Misérables</title>"
    assert ls[2].strip() == "<author>Victor Hugo</author>"
    el = ET.fromstring(p.stdout.strip())
    assert el.tag == "book"
    assert el.get("id") == "b2"
    assert el.get("lang") == "fr"


def test_css_child_combinator_leaf(run):
    p = run(["--css", "book[lang='fr'] > author"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "<author>Victor Hugo</author>"


def test_css_class_selector(run):
    p = run(["--css", ".novel > author"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "<author>F. Scott Fitzgerald</author>"


def test_css_no_match_outputs_nothing(run):
    p = run(["--css", "magazine"], LIB)
    assert p.returncode == 0
    assert p.stdout == ""
    assert p.stderr == ""


def test_css_first_match_is_output_first(run):
    p = run(["--css", "author"], LIB)
    assert p.returncode == 0, p.stderr
    ls = lines(p.stdout)
    assert ls[0].strip() == "<author>F. Scott Fitzgerald</author>"


# ---------- CSS ::text ----------

def test_css_direct_text_pseudo_element(run):
    p = run(["--css", "title::text"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "The Great Gatsby\nLes Misérables"


def test_css_direct_text_excludes_descendants(run):
    p = run(["--css", "note::text"], LIB)
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert "Intro" in out
    assert "tail text" in out
    assert "bold" not in out


def test_css_descendant_text_one_node_per_line(run):
    p = run(["--css", "note ::text"], LIB)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["Intro", "bold part", "tail text"]


def test_css_descendant_text_of_book(run):
    p = run(["--css", "book[id='b2'] ::text"], LIB)
    assert p.returncode == 0, p.stderr
    assert lines(p.stdout) == ["Les Misérables", "Victor Hugo"]


def test_css_comma_separated_direct_text(run):
    p = run(["--css", "title::text, author::text"], LIB)
    assert p.returncode == 0, p.stderr
    ls = lines(p.stdout)
    assert sorted(ls) == sorted(
        ["The Great Gatsby", "F. Scott Fitzgerald", "Les Misérables", "Victor Hugo"]
    )


def test_css_comma_separated_descendant_text(run):
    p = run(["--css", "book[id='b1'] ::text, note ::text"], LIB)
    assert p.returncode == 0, p.stderr
    ls = lines(p.stdout)
    assert sorted(ls) == sorted(
        ["The Great Gatsby", "F. Scott Fitzgerald", "Intro", "bold part", "tail text"]
    )


def test_css_mixed_text_modes_is_error(run):
    p = run(["--css", "title::text, note ::text"], LIB)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


def test_css_text_no_match_outputs_nothing(run):
    p = run(["--css", "magazine::text"], LIB)
    assert p.returncode == 0
    assert p.stdout == ""


def test_css_text_whitespace_collapsed_and_newline_joined(run):
    xml = "<r><a>\t x \n\n  y\t</a><a> z </a></r>"
    p = run(["--css", "a::text"], xml)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "x y\nz"


# ---------- invalid CSS ----------

def test_invalid_css_selector_error(run):
    p = run(["--css", "book[lang="], LIB)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


def test_invalid_css_selector_error_bad_token(run):
    p = run(["--css", "book >> > !!"], LIB)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


# ---------- --text / --text-all with XPath ----------

def test_xpath_text_flag_direct_text(run):
    p = run(["--text", "//title"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "The Great Gatsby\nLes Misérables"


def test_xpath_short_t_flag(run):
    p = run(["-t", "//author"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "F. Scott Fitzgerald\nVictor Hugo"


def test_xpath_text_flag_excludes_descendant_text(run):
    p = run(["--text", "//note"], LIB)
    assert p.returncode == 0, p.stderr
    assert "Intro" in p.stdout
    assert "bold" not in p.stdout
    assert "<" not in p.stdout


def test_xpath_text_flag_element_without_direct_text(run):
    p = run(["--text", "//book[@id='b2']"], LIB)
    assert p.returncode == 0, p.stderr
    assert "Hugo" not in p.stdout
    assert "Misérables" not in p.stdout
    assert "<" not in p.stdout


def test_xpath_text_all_flag_includes_descendants(run):
    p = run(["--text-all", "//note"], LIB)
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert "<" not in out
    assert "Intro" in out
    assert "bold part" in out
    assert "tail text" in out
    assert out.index("Intro") < out.index("bold part") < out.index("tail text")


def test_xpath_text_all_multiple_leaf_matches(run):
    p = run(["--text-all", "//title"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "The Great Gatsby\nLes Misérables"


def test_text_all_wins_over_text(run):
    p = run(["--text", "--text-all", "//note"], LIB)
    assert p.returncode == 0, p.stderr
    assert "bold part" in p.stdout
    assert "Intro" in p.stdout


def test_text_all_wins_over_text_reverse_order(run):
    p = run(["--text-all", "-t", "//note"], LIB)
    assert p.returncode == 0, p.stderr
    assert "bold part" in p.stdout


def test_text_flag_noop_with_xpath_text_query(run):
    base = run(["//title/text()"], LIB)
    for flag in ("--text", "-t", "--text-all"):
        p = run([flag, "//title/text()"], LIB)
        assert p.returncode == 0, p.stderr
        assert p.stdout == base.stdout
    assert base.stdout.strip() == "The Great Gatsby\nLes Misérables"


def test_text_flag_after_query(run):
    p = run(["//author", "--text"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "F. Scott Fitzgerald\nVictor Hugo"


# ---------- --text / --text-all with CSS ----------

def test_css_with_text_flag(run):
    p = run(["--css", "--text", "author"], LIB)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "F. Scott Fitzgerald\nVictor Hugo"


def test_css_with_text_flag_direct_only(run):
    p = run(["--css", "-t", "note"], LIB)
    assert p.returncode == 0, p.stderr
    assert "Intro" in p.stdout
    assert "bold" not in p.stdout


def test_css_with_text_all_flag(run):
    p = run(["--css", "--text-all", "note"], LIB)
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert "<" not in out
    assert out.index("Intro") < out.index("bold part") < out.index("tail text")


def test_text_flag_noop_with_css_direct_text_query(run):
    base = run(["--css", "note::text"], LIB)
    assert base.returncode == 0, base.stderr
    for flag in ("--text", "--text-all"):
        p = run(["--css", flag, "note::text"], LIB)
        assert p.returncode == 0, p.stderr
        assert p.stdout == base.stdout
    assert "bold" not in base.stdout


def test_text_flag_noop_with_css_descendant_text_query(run):
    base = run(["--css", "note ::text"], LIB)
    assert base.returncode == 0, base.stderr
    for flag in ("--text", "--text-all"):
        p = run(["--css", flag, "note ::text"], LIB)
        assert p.returncode == 0, p.stderr
        assert p.stdout == base.stdout
    assert lines(base.stdout) == ["Intro", "bold part", "tail text"]
