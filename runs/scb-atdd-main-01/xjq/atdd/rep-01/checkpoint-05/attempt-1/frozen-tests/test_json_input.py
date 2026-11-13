import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
XJQ = os.path.join(ROOT, "xjq.py")


def run(args, stdin):
    return subprocess.run(
        [sys.executable, XJQ, *args],
        input=stdin.encode("utf-8"),
        capture_output=True,
        timeout=30,
        cwd=ROOT,
    )


def out(p):
    return p.stdout.decode("utf-8")


def err(p):
    return p.stderr.decode("utf-8")


def lines(p):
    return out(p).rstrip("\n").split("\n")


# ---------- detection & root wrapping ----------

def test_json_object_detected_and_wrapped_in_root():
    p = run(["name(/*)"], '{"a": "x"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "root"


def test_json_object_keys_are_direct_children_of_root():
    p = run(["/root/a/text()"], '{"a": "hello"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "hello"


def test_json_with_surrounding_whitespace_detected():
    p = run(["/root/a/text()"], '  \n {"a": "hi"}  \n')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "hi"


def test_root_has_no_type_attribute():
    p = run(["count(/root/@type)"], '{"a": 1}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "0"


def test_root_has_no_type_attribute_for_array():
    p = run(["count(/root/@type)"], '[1, 2]')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "0"


def test_top_level_array_entries_become_items():
    p = run(["/root/item/text()"], '["x", "y", "z"]')
    assert p.returncode == 0, err(p)
    assert lines(p) == ["x", "y", "z"]


def test_top_level_array_only_item_children():
    p = run(["count(/root/*)"], '[1, "a", true, null]')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "4"
    p = run(["count(/root/item)"], '[1, "a", true, null]')
    assert out(p).strip() == "4"


def test_empty_object_gives_empty_root():
    p = run(["count(/root/*)"], '{}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "0"


def test_empty_array_gives_empty_root():
    p = run(["count(/root/*)"], '[]')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "0"


def test_root_element_serialization():
    p = run(["/root"], '{"a": 1, "b": "x"}')
    assert p.returncode == 0, err(p)
    raw = lines(p)
    assert [l.strip() for l in raw] == [
        "<root>", '<a type="int">1</a>', '<b type="str">x</b>', "</root>"
    ]
    assert raw[1].startswith((" ", "\t"))


def test_xml_input_still_works():
    p = run(["//b/text()"], "<a><b>xml</b></a>")
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "xml"


# ---------- primitives fall back to XML ----------

@pytest.mark.parametrize("doc", ["42", '"text"', "true", "null", "1.5"])
def test_top_level_primitive_falls_back_to_xml_and_fails(doc):
    p = run(["//a"], doc)
    assert p.returncode == 1
    e = err(p).lower()
    assert "xml" in e or "parse" in e
    assert out(p) == ""


@pytest.mark.parametrize("doc", ['{"a": ', '[1, 2', "{bad json}"])
def test_invalid_json_falls_back_to_xml_and_fails(doc):
    p = run(["//a"], doc)
    assert p.returncode == 1
    e = err(p).lower()
    assert "xml" in e or "parse" in e
    assert out(p) == ""


# ---------- primitive values ----------

def test_string_value_and_type():
    p = run(["/root/s/text()"], '{"s": "abc def"}')
    assert out(p).strip() == "abc def"
    p = run(["/root/s/@type"], '{"s": "abc def"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "str"


def test_string_with_special_characters():
    p = run(["/root/s/text()"], '{"s": "a < b & c > d"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "a < b & c > d"


def test_unicode_string():
    p = run(["/root/s/text()"], '{"s": "caf\\u00e9 日本"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "café 日本"


@pytest.mark.parametrize("val,text", [("true", "true"), ("false", "false")])
def test_boolean_values(val, text):
    doc = '{"b": %s}' % val
    p = run(["/root/b/text()"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == text
    p = run(["/root/b/@type"], doc)
    assert out(p).strip() == "bool"


def test_null_value_empty_with_null_type():
    doc = '{"n": null}'
    p = run(["count(/root/n)"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "1"
    p = run(["/root/n/@type"], doc)
    assert out(p).strip() == "null"
    p = run(["string-length(string(/root/n))"], doc)
    assert out(p).strip() == "0"
    p = run(["count(/root/n/node())"], doc)
    assert out(p).strip() == "0"


def test_int_value_and_type():
    doc = '{"i": 1, "neg": -42, "zero": 0}'
    p = run(["/root/*/text()"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "-42", "0"]
    p = run(["/root/*/@type"], doc)
    assert lines(p) == ["int", "int", "int"]


@pytest.mark.parametrize("num,text", [
    ("1.0", "1"),
    ("1.50", "1.5"),
    ("0.00012", "0.00012"),
    ("3.25", "3.25"),
    ("-2.5", "-2.5"),
])
def test_float_minimal_string_form(num, text):
    doc = '{"f": %s}' % num
    p = run(["/root/f/text()"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == text
    p = run(["/root/f/@type"], doc)
    assert out(p).strip() == "float"


# ---------- containers ----------

def test_nested_object_type_dict():
    doc = '{"a": {"b": "x", "c": 2}}'
    p = run(["/root/a/@type"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "dict"
    p = run(["/root/a/b/text()"], doc)
    assert out(p).strip() == "x"
    p = run(["/root/a/c/@type"], doc)
    assert out(p).strip() == "int"


def test_nested_array_type_list_with_items():
    doc = '{"l": [1, "two", 3.5]}'
    p = run(["/root/l/@type"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "list"
    p = run(["/root/l/item/text()"], doc)
    assert lines(p) == ["1", "two", "3.5"]
    p = run(["/root/l/item/@type"], doc)
    assert lines(p) == ["int", "str", "float"]


def test_array_items_carry_types():
    doc = '[{"a": 1}, [2], "s", null, false]'
    p = run(["/root/item/@type"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["dict", "list", "str", "null", "bool"]


def test_objects_inside_top_level_array():
    doc = '[{"name": "A"}, {"name": "B"}]'
    p = run(["/root/item/name/text()"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["A", "B"]


def test_empty_containers_types():
    doc = '{"d": {}, "l": []}'
    p = run(["/root/*/@type"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["dict", "list"]
    p = run(["count(/root/d/*) + count(/root/l/*)"], doc)
    assert out(p).strip() == "0"


def test_every_non_root_element_has_valid_type():
    doc = ('{"a": {"b": [1, {"c": null}, [true]], "d": "x"}, '
           '"e": 1.5, "f": false}')
    p = run(["count(/root//*)"], doc)
    assert p.returncode == 0, err(p)
    total = out(p).strip()
    p = run(["count(/root//*[@type='str' or @type='int' or @type='float' "
             "or @type='bool' or @type='dict' or @type='list' "
             "or @type='null'])"], doc)
    assert out(p).strip() == total
    assert int(total) == 10


# ---------- names & order ----------

def test_key_case_preserved():
    doc = '{"MyKey": "v", "mykey": "w"}'
    p = run(["/root/MyKey/text()"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "v"
    p = run(["/root/mykey/text()"], doc)
    assert out(p).strip() == "w"


def test_key_order_preserved():
    doc = '{"zeta": 1, "alpha": 2, "mid": 3}'
    p = run(["/root/*/text()"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "2", "3"]
    p = run(["name(/root/*[1])"], doc)
    assert out(p).strip() == "zeta"
    p = run(["name(/root/*[3])"], doc)
    assert out(p).strip() == "mid"


def test_nested_key_order_preserved():
    doc = '{"o": {"c": "1", "a": "2", "b": "3"}}'
    p = run(["/root/o/*/text()"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "2", "3"]


def test_valid_unusual_key_names():
    doc = '{"a-b": "1", "_x": "2", "a.b": "3", "k9": "4"}'
    p = run(["/root/*/text()"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "2", "3", "4"]


# ---------- invalid keys ----------

@pytest.mark.parametrize("doc", [
    '{"1abc": 1}',
    '{"a b": 1}',
    '{"": 1}',
    '{"a<b": 1}',
    '{"ok": {"bad key": 1}}',
    '[{"9": true}]',
])
def test_invalid_json_key_errors(doc):
    p = run(["//*"], doc)
    assert p.returncode == 1
    e = err(p).lower()
    assert e.strip() != ""
    assert "json" in e or "key" in e or "invalid" in e
    assert out(p) == ""


# ---------- integration with CSS / text flags ----------

def test_css_on_json_input():
    doc = '{"user": {"name": "Ann", "tags": ["x", "y"]}}'
    p = run(["--css", "tags > item::text"], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["x", "y"]


def test_css_attribute_selector_on_type():
    doc = '{"a": 1, "b": "s", "c": 2}'
    p = run(["--css", '[type="int"]::text'], doc)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "2"]


def test_css_element_output_json():
    p = run(["--css", "b"], '{"a": {"b": true}}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == '<b type="bool">true</b>'


def test_text_all_on_json():
    doc = '{"p": {"x": "hello", "y": "world"}}'
    p = run(["--text-all", "/root/p"], doc)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "helloworld"
