import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import migrate  # noqa: E402


def test_resolve_concrete_reports_indices():
    data = {"s": [{"p": 1}, {"q": 2}, {"p": 3}]}
    assert migrate.resolve_concrete(data, "s[*].p") == [(1, "s[0].p"), (3, "s[2].p")]
    assert migrate.resolve_concrete(data, "s[-1].p") == [(3, "s[2].p")]
    assert migrate.resolve_concrete(data, "missing.key") == []


def test_constraint_messages():
    c = migrate._check_constraint
    assert c(5, "t", {"min": 10}) == ["value 5 at key 't' is less than min: 10"]
    assert c("abcd", "n", {"length_max": 3}) == [
        "value at key 'n' length 4 exceeds max length: 3"]
    assert c(True, "b", {"min": 0}) == []  # booleans are not numbers
    assert c(1, "x", {"enum": [1.0]}) == []


def test_unique_distinguishes_types():
    rule = {"array_path": "a", "field": "id"}
    assert migrate._check_unique_array_values(
        {"a": [{"id": 1}, {"id": "1"}, {"id": True}]}, rule) == []
    assert migrate._check_unique_array_values(
        {"a": [{"id": "x"}, {"id": "y"}, {"id": "x"}, {"id": "y"}]}, rule) == [
        "duplicate values for field 'id' in array at 'a': x, y"]
