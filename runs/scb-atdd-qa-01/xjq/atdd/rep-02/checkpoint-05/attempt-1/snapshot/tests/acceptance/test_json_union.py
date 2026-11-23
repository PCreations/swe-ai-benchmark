import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
XJQ = ROOT / "xjq.py"


def run(args, stdin):
    return subprocess.run(
        [sys.executable, str(XJQ), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )


DOC = """<?xml version="1.0"?>
<library>
  <book id="b1" lang="en">
    <title>  The   First
       Book  </title>
    <author>Alice</author>
  </book>
  <book id="b2" lang="fr">
    <title>Second Book</title>
    <author>Bob</author>
  </book>
</library>
"""

NESTED = "<root><p>hello<b>inner</b></p><p>bye<i>deep</i></p></root>"

# Leading/trailing whitespace makes the concatenation separator irrelevant
# once normalized.
SPACED = "<r><a> one <x> two </x> </a><b> three </b><c> four </c></r>"


# ---------------- JSON export ----------------

def test_json_short_flag_exports_all_elements():
    r = run(["-j", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"author": "Alice"}, {"author": "Bob"}]


def test_json_long_flag_exports_all_elements():
    r = run(["--json", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"author": "Alice"}, {"author": "Bob"}]


def test_json_uses_immediate_text_only():
    r = run(["--json", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"p": "hello"}, {"p": "bye"}]


def test_json_mixed_tags_keep_own_tag_names():
    r = run(["--json", "//author | //p"], "<r><p>x</p><author>y</author></r>")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"p": "x"}, {"author": "y"}]


def test_json_default_two_space_indent():
    r = run(["--json", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    out_lines = r.stdout.rstrip("\n").split("\n")
    assert out_lines[0] == "["
    assert out_lines[-1] == "]"
    assert '    "author": "Alice"' in out_lines
    assert '    "author": "Bob"' in out_lines
    assert any(l.startswith("  {") for l in out_lines)


def test_json_compact_has_no_indentation():
    r = run(["--json", "--compact", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"author": "Alice"}, {"author": "Bob"}]
    for line in r.stdout.splitlines():
        assert line == line.lstrip(), repr(line)


def test_json_first_returns_single_item_array():
    r = run(["--json", "--first", "//author"], DOC)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"author": "Alice"}]


def test_json_from_file_argument(tmp_path):
    f = tmp_path / "in.xml"
    f.write_text(DOC, encoding="utf-8")
    r = run(["-j", "//author", str(f)], "")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"author": "Alice"}, {"author": "Bob"}]


# ---------------- precedence ----------------

def test_text_overrides_json():
    r = run(["--json", "--text", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["hello", "bye"]


def test_text_all_overrides_json():
    r = run(["-j", "--text-all", "//p"], NESTED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["helloinner", "byedeep"]


def test_json_no_effect_on_text_node_results():
    r = run(["--json", "//author/text()"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["Alice", "Bob"]


def test_json_no_effect_on_attribute_results():
    r = run(["--json", "//book/@id"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["b1", "b2"]


def test_json_no_effect_in_css_mode_elements():
    plain = run(["--css", "author"], DOC)
    r = run(["--css", "--json", "author"], DOC)
    assert r.returncode == 0, r.stderr
    assert plain.returncode == 0
    assert r.stdout == plain.stdout
    assert r.stdout.strip() == "<author>Alice</author>"


def test_json_no_effect_in_css_text_mode():
    r = run(["--css", "-j", "author::text"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["Alice", "Bob"]


# ---------------- XPath union ----------------

def test_union_text_applies_across_paths():
    r = run(["--text", "//author | //b"], "<r><author>A</author><b>B<i>x</i></b></r>")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["A", "B"]


def test_union_text_all_concatenates_into_single_line():
    r = run(["--text-all", "//a | //b"], SPACED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["one two three"]


def test_union_text_all_document_order():
    r = run(["--text-all", "//c | //a"], SPACED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["one two four"]


def test_union_text_all_with_first_uses_first_node_only():
    r = run(["--text-all", "--first", "//a | //b | //c"], SPACED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["one two"]


def test_union_text_all_overrides_json():
    r = run(["--text-all", "--json", "//a | //b"], SPACED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["one two three"]


def test_union_with_text_subpath_text_flag_is_noop():
    q = "//title/text() | //author"
    plain = run([q], DOC)
    r = run(["--text-all", q], DOC)
    assert plain.returncode == 0 and r.returncode == 0, r.stderr
    assert r.stdout == plain.stdout


def test_union_with_text_subpath_text_flag_is_noop_direct():
    q = "//author/text() | //title"
    plain = run([q], DOC)
    r = run(["--text", q], DOC)
    assert plain.returncode == 0 and r.returncode == 0, r.stderr
    assert r.stdout == plain.stdout


def test_union_of_text_paths_with_text_all():
    r = run(["--text-all", "//author/text() | //book/@id"], DOC)
    plain = run(["//author/text() | //book/@id"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout == plain.stdout


def test_union_elements_default_output_still_works():
    r = run(["//author | //nothing"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "<author>Alice</author>"


# ---------------- CSS mode pipe ----------------

def test_css_pipe_rejected_selector_is_css_error():
    r = run(["--css", "author | title"], DOC)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "css" in r.stderr.lower()


def test_css_pipe_passed_through_as_css_namespace_syntax():
    r = run(["--css", "*|author"], DOC)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "<author>Alice</author>"


def test_css_pipe_unknown_namespace_is_css_error():
    r = run(["--css", "author|title"], DOC)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "css" in r.stderr.lower()
