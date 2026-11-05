import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("migrate", Path(__file__).resolve().parents[2] / "migrate.py")
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)


def test_pattern_matches_capture_and_depth():
    data = {"s": {"a": {"h": 1}, "b": {"x": {"h": 2}}}}
    matches = migrate.find_pattern_matches(data, "s.$n.h")
    assert [(k, c) for _, k, c in matches] == [("h", {"n": "a"})]


def test_pattern_array_indices():
    data = {"l": [{"h": 1}, {"h": 2}]}
    assert migrate.pattern_replace(data, "l.$i.h", "v${i}", lambda v: v)
    assert data == {"l": [{"h": "v0"}, {"h": "v1"}]}


def test_substitute_unknown_placeholder_kept():
    assert migrate.substitute("${a}-${b}", {"a": 1}) == "1-${b}"


def test_condition_bool_not_equal_int():
    assert not migrate._condition_holds(True, {"current_value_equals": 1})


def test_validate_rule_ok_and_errors():
    assert migrate.validate_rule("r", {"type": "pattern_replace", "key_pattern": "a"}) is None
    assert "r" in migrate.validate_rule("r", {"type": "conditional_replace", "condition": {"x": 1}})
