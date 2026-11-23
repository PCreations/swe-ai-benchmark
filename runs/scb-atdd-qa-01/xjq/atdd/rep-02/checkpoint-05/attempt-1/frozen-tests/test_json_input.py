import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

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


def out_lines(r):
    return [l for l in r.stdout.splitlines() if l.strip()]


OBJ = '{"name": "Alice", "age": 30, "score": 1.50, "active": true, "nick": null, "tags": ["a", "b"], "addr": {"city": "Paris"}}'


# ---------------- auto-detection ----------------

def test_json_object_wrapped_in_root():
    r = run(["name(/*)"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "root"


def test_json_object_keys_direct_children():
    r = run(["//root/name/text()"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Alice"


def test_json_key_order_preserved():
    r2 = run(["name(/root/*[1])"], '{"zeta": 1, "alpha": 2, "mid": 3}')
    r3 = run(["name(/root/*[2])"], '{"zeta": 1, "alpha": 2, "mid": 3}')
    r4 = run(["name(/root/*[3])"], '{"zeta": 1, "alpha": 2, "mid": 3}')
    assert [r2.stdout.strip(), r3.stdout.strip(), r4.stdout.strip()] == ["zeta", "alpha", "mid"]


def test_json_root_serialization():
    r = run(["/root"], '{"a": "x", "b": 2}')
    assert r.returncode == 0, r.stderr
    el = ET.fromstring(r.stdout)
    assert el.tag == "root"
    assert "type" not in el.attrib
    assert [c.tag for c in el] == ["a", "b"]
    assert el[0].text == "x" and el[0].get("type") == "str"
    assert el[1].text == "2" and el[1].get("type") == "int"


def test_root_has_no_type_attribute():
    r = run(["count(/root/@type)"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0"


def test_json_array_top_level_items():
    r = run(["/root/item/text()"], '["x", "y", "z"]')
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["x", "y", "z"]


def test_json_array_item_count_and_types():
    r = run(["/root/item/@type"], '[1, "s", true, null, 2.5, [], {}]')
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["int", "str", "bool", "null", "float", "list", "dict"]


def test_json_array_of_objects():
    r = run(["/root/item/id/text()"], '[{"id": 1}, {"id": 2}]')
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["1", "2"]


def test_json_with_leading_whitespace_detected():
    r = run(["/root/a/text()"], '\n   {"a": "b"}  \n')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "b"


def test_xml_input_still_works():
    r = run(["//a/text()"], "<doc><a>hi</a></doc>")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "hi"
    r = run(["count(/root)"], "<doc><a>hi</a></doc>")
    assert r.stdout.strip() == "0"


@pytest.mark.parametrize("prim", ['"hello"', "42", "true", "null"])
def test_json_primitive_falls_back_to_xml(prim):
    r = run(["/root"], prim)
    # parsed as XML -> fails to parse
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert r.stdout == ""


def test_invalid_json_falls_back_to_xml_error():
    r = run(["/root"], '{"a": ')
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert r.stdout == ""


# ---------------- type attributes ----------------

@pytest.mark.parametrize(
    "key,expected",
    [
        ("name", "str"),
        ("age", "int"),
        ("score", "float"),
        ("active", "bool"),
        ("nick", "null"),
        ("tags", "list"),
        ("addr", "dict"),
    ],
)
def test_type_attributes(key, expected):
    r = run([f"/root/{key}/@type"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == expected


def test_nested_list_items_have_types():
    r = run(["/root/tags/item/@type"], OBJ)
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["str", "str"]
    r = run(["/root/tags/item/text()"], OBJ)
    assert out_lines(r) == ["a", "b"]


def test_nested_dict_child():
    r = run(["/root/addr/city/text()"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Paris"
    r = run(["/root/addr/city/@type"], OBJ)
    assert r.stdout.strip() == "str"


def test_every_non_root_element_has_type():
    r = run(["count(//*[not(@type)])"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1"


# ---------------- primitive text mapping ----------------

def test_bool_text():
    r = run(["/root/*/text()"], '{"t": true, "f": false}')
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["true", "false"]


def test_null_is_empty():
    r = run(["string-length(/root/n)"], '{"n": null}')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0"
    r = run(["count(/root/n/node())"], '{"n": null}')
    assert r.stdout.strip() == "0"


@pytest.mark.parametrize(
    "literal,expected",
    [
        ("1", "1"),
        ("1.0", "1"),
        ("1.50", "1.5"),
        ("0.00012", "0.00012"),
        ("-3", "-3"),
        ("2.25", "2.25"),
    ],
)
def test_number_minimal_form(literal, expected):
    r = run(["string(/root/v)"], '{"v": ' + literal + "}")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == expected


def test_int_and_float_types():
    r = run(["/root/*/@type"], '{"a": 1, "b": 1.5, "c": 0.00012}')
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["int", "float", "float"]


def test_case_preserved_keys():
    r = run(["/root/FooBar/text()"], '{"FooBar": "x"}')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "x"
    r = run(["count(/root/foobar)"], '{"FooBar": "x"}')
    assert r.stdout.strip() == "0"


def test_string_text_preserved():
    r = run(["string(/root/s)"], '{"s": "a < b & c"}')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "a < b & c"


def test_unicode_string():
    r = run(["/root/s/text()"], '{"s": "caf\\u00e9"}')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "café"


# ---------------- invalid keys ----------------

@pytest.mark.parametrize(
    "doc",
    [
        '{"1abc": 1}',
        '{"has space": 1}',
        '{"": 1}',
        '{"ok": {"bad key": 2}}',
        '[{"a<b": 1}]',
    ],
)
def test_invalid_key_errors(doc):
    r = run(["/root"], doc)
    assert r.returncode == 1
    assert r.stdout == ""
    err = r.stderr.lower()
    assert err.strip() != ""
    assert any(w in err for w in ("json", "key", "invalid"))


# ---------------- CSS mode on JSON ----------------

def test_css_on_json():
    r = run(["--css", "addr > city::text"], OBJ)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "Paris"


def test_css_attribute_type_on_json():
    r = run(["--css", "[type=int]::text"], '{"a": 5, "b": "x", "c": 7}')
    assert r.returncode == 0, r.stderr
    assert out_lines(r) == ["5", "7"]


# ---------------- QA round 1: empty string ----------------

def test_json_empty_string_preserves_element_with_empty_text():
    doc = '{"s": "", "n": 1}'
    r = run(["count(/root/s)"], doc)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1"
    r = run(["/root/s/@type"], doc)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "str"
    # An empty JSON string has empty text: no text node, so nothing is printed,
    # exactly as for the equivalent XML input <s></s>.
    r = run(["/root/s/text()"], doc)
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_json_empty_string_text_matches_xml_equivalent():
    rj = run(["/root/s/text()"], '{"s": ""}')
    rx = run(["/root/s/text()"], '<root><s type="str"></s></root>')
    assert rj.returncode == 0 and rx.returncode == 0
    assert rj.stdout == rx.stdout == ""


def test_json_empty_string_in_array_item_has_no_text_node():
    r = run(["count(/root/item/text())"], '["", "x"]')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1"


# ---------------- QA round 2: empty string element serialization ----------------

def test_json_empty_string_element_serialized_with_explicit_end_tag():
    # QA: an empty JSON string must keep an (empty) text, so the element is
    # serialized as <key type="str"></key>, not as a self-closing tag.
    r = run(["/root/key"], '{"key": ""}')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '<key type="str"></key>'


def test_json_empty_string_element_serialized_with_end_tag_via_css():
    r = run(["--css", "key"], '{"key": ""}')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '<key type="str"></key>'


def test_json_empty_string_nested_element_serialized_with_end_tag():
    r = run(["/root"], '{"a": {"key": ""}}')
    assert r.returncode == 0, r.stderr
    assert '<key type="str"></key>' in r.stdout
    assert '<key type="str"/>' not in r.stdout


def test_json_empty_string_array_item_serialized_with_end_tag():
    r = run(["/root/item[1]"], '["", "x"]')
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '<item type="str"></item>'
