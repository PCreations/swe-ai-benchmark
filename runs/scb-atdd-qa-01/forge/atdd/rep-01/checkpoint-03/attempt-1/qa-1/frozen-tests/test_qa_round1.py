"""QA round 1: validation detail must use the specification's constraint wording.

The spec states the validated constraints as e.g. "`name` must be present and a
non-empty string" and "`requirement_sets` must be present and a non-empty array".
QA expects the detail to contain the messages
'name must be a non-empty string' and 'requirement_sets must be a non-empty array'.
"""
import json

import pytest


def detail_messages(res):
    d = res.json["detail"]
    if isinstance(d, str):
        return [d]
    if isinstance(d, list):
        return [m if isinstance(m, str) else json.dumps(m) for m in d]
    return [json.dumps(d)]


def assert_validation_detail_contains(res, expected):
    assert res.code == 1, res
    assert isinstance(res.json, dict), res
    assert res.json.get("error") == "validation_error", res
    msgs = detail_messages(res)
    assert any(expected in m for m in msgs), (expected, res.json["detail"])


GOOD_SETS = [{"resource_type": "gpu", "resource_count": 1}]


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "requirement_sets": GOOD_SETS},
    ],
)
def test_create_rejects_bad_name_with_spec_message(forge, payload):
    res = forge("create", stdin=payload)
    assert_validation_detail_contains(res, "name must be a non-empty string")


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "x", "requirement_sets": []},
    ],
)
def test_create_rejects_bad_requirement_sets_with_spec_message(forge, payload):
    res = forge("create", stdin=payload)
    assert_validation_detail_contains(res, "requirement_sets must be a non-empty array")


def test_create_collects_both_spec_messages(forge):
    res = forge("create", stdin={"name": "", "requirement_sets": []})
    assert_validation_detail_contains(res, "name must be a non-empty string")
    assert_validation_detail_contains(res, "requirement_sets must be a non-empty array")
