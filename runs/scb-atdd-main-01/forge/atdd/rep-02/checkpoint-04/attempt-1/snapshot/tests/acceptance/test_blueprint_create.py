import re

import pytest

from conftest import assert_error, detail_text, simple_bp

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def test_create_returns_persisted_blueprint(forge):
    payload = {
        "name": "train-large",
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 4, "capabilities": ["a100", "nvlink"]},
            {"resource_type": "cpu", "resource_count": 32},
        ],
    }
    bp = forge.create_ok(payload)
    assert set(bp.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert UUID_RE.match(bp["uuid"]), bp
    assert TS_RE.match(bp["created_at"]), bp
    assert bp["name"] == "train-large"
    assert bp["requirement_sets"] == payload["requirement_sets"]


def test_create_preserves_requirement_set_order_and_omits_absent_optional(forge):
    sets = [
        {"resource_type": "z", "resource_count": 1},
        {"resource_type": "a", "resource_count": 2, "capabilities": []},
        {"resource_type": "m", "resource_count": 3, "capabilities": ["x"]},
    ]
    bp = forge.create_ok({"name": "ordered", "requirement_sets": sets})
    assert bp["requirement_sets"] == sets
    assert "capabilities" not in bp["requirement_sets"][0]
    # also after reload
    got = forge.blueprint("get", bp["uuid"])
    assert got.returncode == 0, got
    assert got.json["requirement_sets"] == sets
    assert "capabilities" not in got.json["requirement_sets"][0]


def test_create_assigns_distinct_uuids(forge):
    a = forge.create_ok(simple_bp("a"))
    b = forge.create_ok(simple_bp("b"))
    assert a["uuid"] != b["uuid"]


def test_create_ignores_extra_top_level_keys_including_uuid_and_created_at(forge):
    fixed_uuid = "00000000-0000-4000-8000-000000000000"
    payload = simple_bp("extras")
    payload.update({"uuid": fixed_uuid, "created_at": "1999-01-01T00:00:00Z", "color": "blue"})
    bp = forge.create_ok(payload)
    assert set(bp.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert bp["uuid"] != fixed_uuid
    assert bp["created_at"] != "1999-01-01T00:00:00Z"
    assert UUID_RE.match(bp["uuid"])


def test_create_duplicate_name_conflict(forge):
    forge.create_ok(simple_bp("dup-name"))
    r = forge.create(simple_bp("dup-name"))
    assert_error(r, "conflict")
    assert "dup-name" in detail_text(r)
    lst = forge.blueprint("list")
    assert lst.returncode == 0, lst
    assert len(lst.json) == 1


def test_create_invalid_json(forge):
    r = forge.create("{not json")
    assert_error(r, "validation_error")


def test_create_empty_stdin(forge):
    r = forge.create("")
    assert_error(r, "validation_error")


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "a string",
        42,
        None,
    ],
    ids=["array", "string", "number", "null"],
)
def test_create_non_object_input(forge, payload):
    r = forge.create(payload)
    assert_error(r, "validation_error")


@pytest.mark.parametrize(
    "payload,field",
    [
        ({"requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}, "name"),
        ({"name": "", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}, "name"),
        ({"name": 5, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}, "name"),
        ({"name": None, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}, "name"),
        ({"name": "x"}, "requirement_sets"),
        ({"name": "x", "requirement_sets": []}, "requirement_sets"),
        ({"name": "x", "requirement_sets": {"resource_type": "gpu", "resource_count": 1}}, "requirement_sets"),
        ({"name": "x", "requirement_sets": "gpu"}, "requirement_sets"),
        ({"name": "x", "requirement_sets": None}, "requirement_sets"),
        ({"name": "x", "requirement_sets": [{"resource_count": 1}]}, "resource_type"),
        ({"name": "x", "requirement_sets": [{"resource_type": 7, "resource_count": 1}]}, "resource_type"),
        ({"name": "x", "requirement_sets": [{"resource_type": None, "resource_count": 1}]}, "resource_type"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu"}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 0}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": -3}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1.5}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": "2"}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": True}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": None}]}, "resource_count"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": "a100"}]}, "capabilities"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": ["a", 1]}]}, "capabilities"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": None}]}, "capabilities"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": {"a": 1}}]}, "capabilities"),
        ({"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "vendor": "nv"}]}, "vendor"),
    ],
)
def test_create_validation_errors(forge, payload, field):
    r = forge.create(payload)
    assert_error(r, "validation_error")
    assert field in detail_text(r), r
    lst = forge.blueprint("list")
    assert lst.returncode == 0, lst
    assert lst.json == []


@pytest.mark.parametrize("item", ["gpu", 3, None, ["gpu", 1]], ids=["str", "int", "null", "list"])
def test_create_requirement_set_not_object(forge, item):
    r = forge.create({"name": "x", "requirement_sets": [item]})
    assert_error(r, "validation_error")
    assert forge.blueprint("list").json == []


def test_create_large_resource_count_ok(forge):
    bp = forge.create_ok(simple_bp("big", resource_count=10**6))
    assert bp["requirement_sets"][0]["resource_count"] == 10**6


def test_validation_collects_all_errors(forge):
    payload = {
        "name": "",
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 1},
            {"resource_type": "gpu", "resource_count": 0},
            {"resource_type": 9, "resource_count": 1, "capabilities": "x", "bogus_key": 1},
        ],
    }
    r = forge.create(payload)
    assert_error(r, "validation_error")
    text = detail_text(r)
    for field in ("name", "resource_count", "resource_type", "capabilities", "bogus_key"):
        assert field in text, (field, r)


def test_failed_validation_does_not_persist(forge):
    forge.create_ok(simple_bp("taken"))
    r = forge.create({"name": "fresh", "requirement_sets": []})
    assert_error(r, "validation_error")
    lst = forge.blueprint("list").json
    assert [b["name"] for b in lst] == ["taken"]


def test_errors_written_to_stdout_as_json(forge):
    r = forge.create({"name": "x", "requirement_sets": []})
    assert r.returncode == 1
    assert set(r.json.keys()) >= {"error", "detail"}
