import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import cfg_schema as c  # noqa: E402


def test_yaml_core_schema_scalars():
    assert c.parse_yaml("a: 0x1F\nb: ~\nc: yes\nd: '1'\ne: !!str 5\n") == {
        "a": 31, "b": None, "c": "yes", "d": "1", "e": "5",
    }


@pytest.mark.parametrize("raw,reason", [
    ("a: .inf\n", "non_json_type"),
    ("a: 1\na: 2\n", "duplicate_key"),
    ("---\na: 1\n---\nb: 2\n", "multiple_documents"),
    ("true: 1\n", "non_string_key"),
])
def test_yaml_rejections(raw, reason):
    with pytest.raises(c.FormatError) as ei:
        c.parse_yaml(raw)
    assert ei.value.details["reason"] == reason


def test_unresolvable_local_ref_is_schema_error():
    with pytest.raises(c.SchemaError):
        c.Schema({"$ref": "#/$defs/missing"})


def test_recursive_ref_and_smallest_pointer():
    s = c.Schema({"type": "object", "properties": {"n": {"$ref": "#"}}, "required": ["x"]})
    assert s.first_error({"n": {"n": {}}, "x": 1})["path"] == "/n/n/x"
    assert s.first_error({"x": 1}) is None


def test_integral_float_is_integer():
    assert c.Schema({"type": "integer"}).first_error(2.0) is None
