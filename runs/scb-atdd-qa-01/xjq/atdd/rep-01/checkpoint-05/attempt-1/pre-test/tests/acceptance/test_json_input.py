"""Acceptance tests for JSON input auto-detection and JSON-to-XML conversion."""
import json
import xml.etree.ElementTree as ET

import pytest

DOC = json.dumps(
    {
        "name": "Alice",
        "age": 30,
        "score": 1.5,
        "active": True,
        "banned": False,
        "nick": None,
        "address": {"city": "Paris", "zip": "75001"},
        "tags": ["a", "b", "c"],
    }
)


def lines(out):
    return [l for l in out.splitlines() if l.strip()]


def ok(p):
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


# ---------- auto-detection / root ----------

def test_json_object_string_value(run):
    assert ok(run(["/root/name/text()"], DOC)) == "Alice"


def test_json_object_nested_value(run):
    assert ok(run(["/root/address/city/text()"], DOC)) == "Paris"


def test_json_with_leading_whitespace(run):
    assert ok(run(["/root/a/text()"], '  \n\t {"a": "x"}\n')) == "x"


def test_json_root_has_no_type_attribute(run):
    assert ok(run(["count(/root/@type)"], DOC)) == "0"


def test_json_root_element_name(run):
    assert ok(run(["name(/*)"], DOC)) == "root"


def test_json_keys_are_direct_children_of_root(run):
    assert ok(run(["count(/root/*)"], DOC)) == "8"


def test_json_top_level_array_items(run):
    doc = json.dumps(["x", "y", "z"])
    p = run(["/root/item/text()"], doc)
    assert lines(ok(p)) == ["x", "y", "z"]


def test_json_top_level_array_items_count_and_type(run):
    doc = json.dumps([1, "two", {"k": "v"}])
    assert ok(run(["count(/root/item)"], doc)) == "3"
    assert lines(ok(run(["/root/item/@type"], doc))) == ["int", "str", "dict"]
    assert ok(run(["/root/item[3]/k/text()"], doc)) == "v"


def test_json_top_level_array_root_has_no_type(run):
    assert ok(run(["count(/root/@type)"], "[1, 2]")) == "0"


def test_json_empty_object(run):
    p = run(["count(/root/*)"], "{}")
    assert ok(p) == "0"
    assert ok(run(["name(/*)"], "{}")) == "root"


def test_json_empty_array(run):
    assert ok(run(["count(/root/*)"], "[]")) == "0"


def test_json_key_case_preserved(run):
    doc = json.dumps({"UserName": "bob", "username": "alice"})
    assert ok(run(["/root/UserName/text()"], doc)) == "bob"
    assert ok(run(["/root/username/text()"], doc)) == "alice"


def test_json_key_order_preserved(run):
    doc = '{"zeta": 1, "alpha": 2, "mid": 3, "beta": 4}'
    p = run(["/root"], doc)
    el = ET.fromstring(ok(p))
    assert el.tag == "root"
    assert [c.tag for c in el] == ["zeta", "alpha", "mid", "beta"]
    assert "type" not in el.attrib


def test_json_key_order_preserved_via_xpath(run):
    doc = '{"c": "3", "a": "1", "b": "2"}'
    assert lines(ok(run(["/root/*/text()"], doc))) == ["3", "1", "2"]


# ---------- types ----------

@pytest.mark.parametrize(
    "key,expected",
    [
        ("name", "str"),
        ("age", "int"),
        ("score", "float"),
        ("active", "bool"),
        ("banned", "bool"),
        ("nick", "null"),
        ("address", "dict"),
        ("tags", "list"),
    ],
)
def test_json_type_attributes(run, key, expected):
    assert ok(run([f"/root/{key}/@type"], DOC)) == expected


def test_json_nested_elements_carry_type(run):
    assert ok(run(["/root/address/zip/@type"], DOC)) == "str"
    assert ok(run(["count(//*[not(@type)])"], DOC)) == "1"


def test_json_nested_list_entries_typed(run):
    doc = json.dumps({"xs": [1, 2.5, "s", True, None, [], {}]})
    assert ok(run(["count(/root/xs/*)"], doc)) == "7"
    assert lines(ok(run(["/root/xs/*/@type"], doc))) == [
        "int", "float", "str", "bool", "null", "list", "dict",
    ]


def test_json_string_that_looks_like_number_is_str(run):
    doc = json.dumps({"zip": "75001"})
    assert ok(run(["/root/zip/@type"], doc)) == "str"
    assert ok(run(["/root/zip/text()"], doc)) == "75001"


# ---------- primitive text ----------

def test_json_bool_text(run):
    assert ok(run(["/root/active/text()"], DOC)) == "true"
    assert ok(run(["/root/banned/text()"], DOC)) == "false"


def test_json_null_is_empty(run):
    assert ok(run(["string-length(/root/nick)"], DOC)) == "0"
    p = run(["/root/nick/text()"], DOC)
    assert p.returncode == 0, p.stderr
    assert p.stdout == ""


def test_json_null_element_exists(run):
    assert ok(run(["count(/root/nick)"], DOC)) == "1"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1", "1"),
        ("1.0", "1"),
        ("1.50", "1.5"),
        ("0.00012", "0.00012"),
        ("-3", "-3"),
        ("0", "0"),
        ("2.25", "2.25"),
        ("-0.5", "-0.5"),
        ("100.000", "100"),
    ],
)
def test_json_number_minimal_text(run, raw, expected):
    doc = '{"n": ' + raw + "}"
    assert ok(run(["/root/n/text()"], doc)) == expected


def test_json_int_and_float_types(run):
    doc = '{"i": 7, "f": 1.50}'
    assert ok(run(["/root/i/@type"], doc)) == "int"
    assert ok(run(["/root/f/@type"], doc)) == "float"


def test_json_string_with_special_chars(run):
    doc = json.dumps({"s": "a < b & c > d"})
    assert ok(run(["/root/s/text()"], doc)) == "a < b & c > d"


def test_json_unicode_string(run):
    doc = json.dumps({"s": "Les Misérables ✓"}, ensure_ascii=False)
    assert ok(run(["/root/s/text()"], doc)) == "Les Misérables ✓"


def test_json_unicode_escape(run):
    assert ok(run(["/root/s/text()"], '{"s": "caf\\u00e9"}')) == "café"


def test_json_empty_string_value(run):
    doc = json.dumps({"s": ""})
    assert ok(run(["/root/s/@type"], doc)) == "str"
    assert ok(run(["count(/root/s)"], doc)) == "1"


def test_json_xpath_numeric_predicate(run):
    doc = json.dumps([{"n": "a", "v": 5}, {"n": "b", "v": 15}, {"n": "c", "v": 25}])
    assert lines(ok(run(["/root/item[v > 10]/n/text()"], doc))) == ["b", "c"]


def test_json_element_serialization_includes_type(run):
    doc = json.dumps({"address": {"city": "Paris"}})
    el = ET.fromstring(ok(run(["/root/address"], doc)))
    assert el.tag == "address"
    assert el.get("type") == "dict"
    city = el.find("city")
    assert city is not None
    assert city.text == "Paris"
    assert city.get("type") == "str"


# ---------- integration with other flags ----------

def test_json_with_css(run):
    assert ok(run(["--css", "address > city::text"], DOC)) == "Paris"


def test_json_with_text_flag(run):
    assert ok(run(["--text", "/root/name"], DOC)) == "Alice"


def test_json_with_text_all_flag(run):
    doc = json.dumps({"a": {"b": "x", "c": "y"}})
    assert ok(run(["--text-all", "/root/a"], doc)) == "x y"


# ---------- fallbacks / errors ----------

def test_xml_input_still_works(run):
    assert ok(run(["/r/a/text()"], "<r><a>hi</a></r>")) == "hi"


def test_xml_input_not_wrapped_in_root(run):
    assert ok(run(["name(/*)"], "<doc><a>1</a></doc>")) == "doc"


@pytest.mark.parametrize("doc", ["42", '"hello"', "true", "null", "3.14"])
def test_json_top_level_primitive_falls_back_to_xml_error(run, doc):
    p = run(["/root"], doc)
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


def test_invalid_json_falls_back_to_xml_error(run):
    p = run(["/root"], '{"a": 1,')
    assert p.returncode == 1
    assert p.stdout == ""
    assert p.stderr.strip() != ""


@pytest.mark.parametrize("key", ["1abc", "a b", "", "x<y", "-dash"])
def test_json_invalid_key_errors(run, key):
    doc = json.dumps({"ok": 1, "nested": {key: "v"}})
    p = run(["/root"], doc)
    assert p.returncode == 1
    assert p.stdout == ""
    err = p.stderr.lower()
    assert any(t in err for t in ("json", "key", "invalid")), p.stderr


def test_json_invalid_key_top_level(run):
    p = run(["count(/root/*)"], json.dumps({"bad key": 1}))
    assert p.returncode == 1
    assert p.stdout == ""
    err = p.stderr.lower()
    assert any(t in err for t in ("json", "key", "invalid")), p.stderr


def test_json_invalid_key_inside_array(run):
    p = run(["/root"], json.dumps([{"9x": 1}]))
    assert p.returncode == 1
    assert p.stdout == ""
    assert any(t in p.stderr.lower() for t in ("json", "key", "invalid"))


def test_json_valid_unusual_keys(run):
    doc = json.dumps({"_a": "1", "b-c": "2", "d.e": "3", "f1": "4"})
    assert lines(ok(run(["/root/*/text()"], doc))) == ["1", "2", "3", "4"]
