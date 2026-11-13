import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import schema_validator as sv  # noqa: E402


def test_required_and_type():
    schema = {"type": "object", "required": ["a"],
              "properties": {"b": {"type": "integer"}}}
    errs = sv.validate(schema, {"b": "x"})
    assert ("", "'a' is a required property") in errs
    assert ("/b", "'x' is not of type 'integer'") in errs


def test_refs_combinators_and_arrays():
    schema = {"definitions": {"pos": {"type": "integer", "minimum": 1}},
              "type": "object",
              "properties": {"xs": {"type": "array", "items": {"$ref": "#/definitions/pos"}},
                             "k": {"oneOf": [{"type": "string"}, {"type": "null"}]}},
              "additionalProperties": False}
    assert sv.validate(schema, {"xs": [1, 2], "k": None}) == []
    errs = sv.validate(schema, {"xs": [1, 0], "k": 3, "z": 1})
    paths = [p for p, _ in errs]
    assert "/xs/1" in paths and "/k" in paths and "" in paths


def test_bool_is_not_integer():
    assert sv.validate({"type": "integer"}, True) != []
    assert sv.validate({"type": "number"}, 1) == []
