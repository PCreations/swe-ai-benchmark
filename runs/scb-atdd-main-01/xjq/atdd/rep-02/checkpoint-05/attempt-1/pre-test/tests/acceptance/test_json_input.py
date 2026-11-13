import json
import xml.etree.ElementTree as ET

import pytest


def out(proc):
    return proc.stdout.decode("utf-8")


def err(proc):
    return proc.stderr.decode("utf-8")


def lines(proc):
    return out(proc).rstrip("\n").split("\n")


def root_of(run, data):
    """Return the converted document as an ElementTree element via `/root`."""
    p = run(["/root"], data)
    assert p.returncode == 0, err(p)
    return ET.fromstring(out(p).strip())


# ---------- auto-detection ----------

def test_json_object_detected(run):
    p = run(["/root/name/text()"], '{"name": "Alice"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "Alice"


def test_json_array_detected(run):
    p = run(["/root/item/text()"], '["a", "b", "c"]')
    assert p.returncode == 0, err(p)
    assert lines(p) == ["a", "b", "c"]


def test_json_with_surrounding_whitespace(run):
    p = run(["/root/k/text()"], '\n   {"k": "v"}  \n')
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "v"


def test_xml_input_still_works(run):
    p = run(["/a/b/text()"], "<a><b>x</b></a>")
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "x"


@pytest.mark.parametrize("prim", ["42", "true", '"hello"', "null", "3.5"])
def test_top_level_primitive_falls_back_to_xml(run, prim):
    # Not valid XML either, so it must fail as an XML parse error.
    p = run(["/root"], prim)
    assert p.returncode == 1
    assert err(p).strip() != ""
    assert out(p) == ""


def test_invalid_json_falls_back_to_xml_error(run):
    p = run(["/root"], '{"a": ')
    assert p.returncode == 1
    assert err(p).strip() != ""


# ---------- root element ----------

def test_root_element_has_no_type(run):
    r = root_of(run, '{"a": 1}')
    assert r.tag == "root"
    assert "type" not in r.attrib


def test_root_element_of_array_has_no_type(run):
    r = root_of(run, "[1, 2]")
    assert r.tag == "root"
    assert "type" not in r.attrib
    assert [c.tag for c in r] == ["item", "item"]


def test_count_root_type_attributes(run):
    p = run(["count(/root/@type)"], '{"a": 1}')
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "0"


# ---------- object structure / key order ----------

def test_object_keys_become_children_in_order(run):
    r = root_of(run, '{"zeta": 1, "alpha": 2, "Mid": 3, "beta": 4}')
    assert [c.tag for c in r] == ["zeta", "alpha", "Mid", "beta"]


def test_key_case_preserved(run):
    p = run(["/root/CamelCase/text()"], '{"CamelCase": "x"}')
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "x"
    p = run(["count(/root/camelcase)"], '{"CamelCase": "x"}')
    assert out(p).strip() == "0"


def test_positional_xpath_follows_key_order(run):
    data = '{"b": "first", "a": "second", "c": "third"}'
    p = run(["name(/root/*[2])"], data)
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "a"
    p = run(["/root/*[3]/text()"], data)
    assert out(p).strip("\n") == "third"


def test_nested_objects(run):
    data = json.dumps({"user": {"profile": {"city": "Paris"}}})
    p = run(["/root/user/profile/city/text()"], data)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "Paris"


def test_array_value_inside_object(run):
    data = json.dumps({"tags": ["x", "y"]})
    r = root_of(run, data)
    tags = r.find("tags")
    assert tags.get("type") == "list"
    assert [c.tag for c in tags] == ["item", "item"]
    assert [c.text for c in tags] == ["x", "y"]
    assert all(c.get("type") == "str" for c in tags)


def test_array_of_objects(run):
    data = json.dumps([{"n": "a"}, {"n": "b"}])
    p = run(["/root/item/n/text()"], data)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["a", "b"]
    p = run(["/root/item[2]/n/text()"], data)
    assert out(p).strip("\n") == "b"


def test_top_level_array_items_typed(run):
    r = root_of(run, '[1, "s", true, null, {"k": 1}, [2]]')
    types = [c.get("type") for c in r]
    assert types == ["int", "str", "bool", "null", "dict", "list"]


# ---------- types ----------

def test_type_attributes(run):
    data = (
        '{"s": "txt", "i": 7, "f": 2.5, "b": false, "o": {"x": 1},'
        ' "l": [1], "n": null}'
    )
    r = root_of(run, data)
    got = {c.tag: c.get("type") for c in r}
    assert got == {
        "s": "str", "i": "int", "f": "float", "b": "bool",
        "o": "dict", "l": "list", "n": "null",
    }


def test_every_non_root_element_has_type(run):
    data = json.dumps({"a": {"b": [{"c": None}, [True, 1.5]], "d": ""}})
    r = root_of(run, data)
    for el in r.iter():
        if el is r:
            continue
        assert el.get("type") in {"str", "int", "float", "bool", "dict", "list", "null"}, el.tag


def test_xpath_filter_by_type(run):
    data = '{"a": 1, "b": "two", "c": 3}'
    p = run(["/root/*[@type='int']/text()"], data)
    assert p.returncode == 0, err(p)
    assert lines(p) == ["1", "3"]


def test_type_attribute_query(run):
    p = run(["/root/flag/@type"], '{"flag": true}')
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "bool"


# ---------- primitive values ----------

def test_booleans_text(run):
    r = root_of(run, '{"t": true, "f": false}')
    assert r.find("t").text == "true"
    assert r.find("f").text == "false"


def test_null_is_empty(run):
    r = root_of(run, '{"n": null}')
    n = r.find("n")
    assert n.get("type") == "null"
    assert (n.text or "") == ""
    assert len(n) == 0


def test_empty_string(run):
    r = root_of(run, '{"s": ""}')
    s = r.find("s")
    assert s.get("type") == "str"
    assert (s.text or "") == ""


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
    ],
)
def test_number_minimal_form(run, raw, expected):
    p = run(["/root/v/text()"], '{"v": %s}' % raw)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == expected


def test_int_type_for_integer(run):
    p = run(["/root/v/@type"], '{"v": 42}')
    assert out(p).strip("\n") == "int"


def test_float_type_for_fraction(run):
    p = run(["/root/v/@type"], '{"v": 1.5}')
    assert out(p).strip("\n") == "float"


def test_numeric_xpath_on_json(run):
    p = run(["sum(/root/item)"], "[1, 2, 3.5]")
    assert p.returncode == 0, err(p)
    assert out(p).strip() == "6.5"


def test_unicode_string_value(run):
    data = json.dumps({"greet": "héllo wörld ✓"}, ensure_ascii=True)
    p = run(["/root/greet/text()"], data)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "héllo wörld ✓"


def test_special_chars_in_string(run):
    data = json.dumps({"x": "a < b & c > d"})
    p = run(["/root/x/text()"], data)
    assert p.returncode == 0, err(p)
    assert out(p).strip("\n") == "a < b & c > d"


def test_element_output_of_json_is_xml(run):
    p = run(["/root/o"], '{"o": {"k": "v", "n": 2}}')
    assert p.returncode == 0, err(p)
    el = ET.fromstring(out(p).strip())
    assert el.tag == "o"
    assert el.get("type") == "dict"
    assert [c.tag for c in el] == ["k", "n"]
    assert el.find("k").get("type") == "str"
    assert el.find("n").text == "2"


def test_css_on_json_input(run):
    p = run(["--css", "name::text"], '[{"name": "a"}, {"name": "b"}]')
    assert p.returncode == 0, err(p)
    assert lines(p) == ["a", "b"]


def test_text_flag_on_json(run):
    p = run(["--text", "/root/*"], '{"a": "x", "b": "y"}')
    assert p.returncode == 0, err(p)
    assert lines(p) == ["x", "y"]


# ---------- invalid keys ----------

@pytest.mark.parametrize(
    "key",
    ["1abc", "has space", "", "a<b", "-dash", "x/y"],
)
def test_invalid_key_is_error(run, key):
    data = json.dumps({key: 1})
    p = run(["/root"], data)
    assert p.returncode == 1
    msg = err(p).lower()
    assert msg.strip() != ""
    assert "json" in msg or "key" in msg or "invalid" in msg
    assert out(p) == ""


def test_invalid_nested_key_is_error(run):
    data = json.dumps({"ok": {"bad key": 1}})
    p = run(["/root"], data)
    assert p.returncode == 1
    msg = err(p).lower()
    assert "json" in msg or "key" in msg or "invalid" in msg


def test_invalid_key_in_array_object_is_error(run):
    data = json.dumps([{"9": 1}])
    p = run(["/root"], data)
    assert p.returncode == 1
    msg = err(p).lower()
    assert "json" in msg or "key" in msg or "invalid" in msg
    assert out(p) == ""


def test_valid_unusual_keys(run):
    data = json.dumps({"_under": 1, "with-dash": 2, "dot.ted": 3, "a1": 4})
    r = root_of(run, data)
    assert [c.tag for c in r] == ["_under", "with-dash", "dot.ted", "a1"]
