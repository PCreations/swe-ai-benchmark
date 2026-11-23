import re

import pytest

from conftest import assert_error, detail_text

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def valid_payload(name="bp-1"):
    return {
        "name": name,
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 2, "capabilities": ["cuda", "fp16"]},
            {"resource_type": "cpu", "resource_count": 8},
        ],
    }


def test_create_returns_persisted_blueprint(forge):
    r = forge.create(valid_payload())
    assert r.returncode == 0, (r.stdout, r.stderr)
    bp = r.json
    assert set(bp.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert bp["name"] == "bp-1"
    assert UUID_RE.match(bp["uuid"]), bp["uuid"]
    assert TS_RE.match(bp["created_at"]), bp["created_at"]
    assert bp["requirement_sets"] == valid_payload()["requirement_sets"]


def test_create_preserves_requirement_set_order_and_omits_absent_optional(forge):
    sets = [
        {"resource_type": "z", "resource_count": 1},
        {"resource_type": "a", "resource_count": 3, "capabilities": []},
        {"resource_type": "m", "resource_count": 2, "capabilities": ["x"]},
    ]
    bp = forge.create_ok({"name": "ordered", "requirement_sets": sets})
    assert bp["requirement_sets"] == sets
    assert "capabilities" not in bp["requirement_sets"][0]
    assert bp["requirement_sets"][1]["capabilities"] == []


def test_create_ignores_extra_top_level_keys_and_caller_uuid_timestamp(forge):
    payload = valid_payload("extra")
    payload["uuid"] = "00000000-0000-4000-8000-000000000000"
    payload["created_at"] = "2000-01-01T00:00:00Z"
    payload["whatever"] = {"a": 1}
    bp = forge.create_ok(payload)
    assert set(bp.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert bp["uuid"] != "00000000-0000-4000-8000-000000000000"
    assert UUID_RE.match(bp["uuid"])
    assert bp["created_at"] != "2000-01-01T00:00:00Z"
    assert TS_RE.match(bp["created_at"])


def test_create_assigns_distinct_uuids(forge):
    a = forge.create_ok(valid_payload("a"))
    b = forge.create_ok(valid_payload("b"))
    assert a["uuid"] != b["uuid"]


def test_create_persists_across_invocations(forge):
    bp = forge.create_ok(valid_payload("persist"))
    r = forge.run("get", bp["uuid"])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == bp


def test_create_duplicate_name_conflict(forge):
    forge.create_ok(valid_payload("dup"))
    r = forge.create(valid_payload("dup"))
    body = assert_error(r, "conflict")
    assert "dup" in detail_text(body)
    lst = forge.run("list").json
    assert len(lst) == 1


def test_create_invalid_json(forge):
    r = forge.create("{not json")
    assert_error(r, "validation_error")
    assert forge.run("list").json == []


def test_create_empty_stdin(forge):
    r = forge.create("")
    assert_error(r, "validation_error")


@pytest.mark.parametrize("payload", [[], "str", 42, None])
def test_create_non_object_json(forge, payload):
    import json as _json

    r = forge.create(_json.dumps(payload))
    assert_error(r, "validation_error")


@pytest.mark.parametrize(
    "payload",
    [
        {"requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": "", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": 5, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": None, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": "x"},
        {"name": "x", "requirement_sets": []},
        {"name": "x", "requirement_sets": {"resource_type": "gpu", "resource_count": 1}},
        {"name": "x", "requirement_sets": None},
        {"name": "x", "requirement_sets": ["notanobject"]},
        {"name": "x", "requirement_sets": [{"resource_count": 1}]},
        {"name": "x", "requirement_sets": [{"resource_type": 7, "resource_count": 1}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu"}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 0}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": -3}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1.5}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": "2"}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": True}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": None}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": "cuda"}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": [1]}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": None}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "vendor": "acme"}]},
    ],
    ids=[
        "missing-name", "empty-name", "int-name", "null-name",
        "missing-sets", "empty-sets", "object-sets", "null-sets", "non-object-set",
        "missing-type", "int-type", "missing-count", "zero-count", "negative-count",
        "float-count", "string-count", "bool-count", "null-count",
        "string-capabilities", "int-capability", "null-capabilities", "unsupported-key",
    ],
)
def test_create_validation_errors(forge, payload):
    r = forge.create(payload)
    assert_error(r, "validation_error")
    assert forge.run("list").json == []


def test_create_bool_false_count_rejected(forge):
    r = forge.create({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": False}]})
    assert_error(r, "validation_error")


def test_validation_reports_all_violations_together(forge):
    r = forge.create({"name": "", "requirement_sets": []})
    body = assert_error(r, "validation_error")
    text = detail_text(body)
    assert "name" in text
    assert "requirement_sets" in text


def test_validation_reports_all_requirement_set_violations(forge):
    r = forge.create(
        {
            "name": "x",
            "requirement_sets": [
                {"resource_count": 0, "capabilities": "nope", "bogus_key": 1},
                {"resource_type": "cpu", "resource_count": 1},
            ],
        }
    )
    body = assert_error(r, "validation_error")
    text = detail_text(body)
    for field in ("resource_type", "resource_count", "capabilities", "bogus_key"):
        assert field in text, (field, text)


def test_validation_error_takes_precedence_over_conflict_is_not_persisted(forge):
    forge.create_ok(valid_payload("dup"))
    r = forge.create({"name": "dup", "requirement_sets": []})
    assert r.returncode == 1
    assert r.json["error"] in ("validation_error", "conflict")
    assert len(forge.run("list").json) == 1
