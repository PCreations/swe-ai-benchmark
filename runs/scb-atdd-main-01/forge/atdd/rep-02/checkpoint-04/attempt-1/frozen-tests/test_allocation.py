import re

import pytest

from conftest import assert_error, simple_bp

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ALLOC_KEYS = {
    "uuid",
    "blueprint_name",
    "requirement_set_index",
    "binding_status",
    "assignment_id",
    "created_at",
}
MISSING_UUID = "00000000-0000-4000-8000-000000000000"


def alloc(forge, *args, stdin=""):
    return forge.run("allocation", *args, stdin=stdin)


def alloc_create_ok(forge, name):
    r = alloc(forge, "create", stdin={"blueprint_name": name})
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    return r.json


def alloc_list_ok(forge, *args):
    r = alloc(forge, "list", *args)
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    return r.json


def mixed_bp(name):
    return {
        "name": name,
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 4, "capabilities": ["a100"]},
            {"resource_type": "cpu", "resource_count": 2, "capabilities": ["x", "category=TYPE_A"]},
            {"resource_type": "mem", "resource_count": 1},
        ],
    }


# ---------------------------------------------------------------- create

def test_create_single_set_produces_one_unbound_allocation(forge):
    forge.create_ok(simple_bp("one", resource_count=5))
    out = alloc_create_ok(forge, "one")
    assert len(out) == 1
    a = out[0]
    assert set(a.keys()) == ALLOC_KEYS, a
    assert UUID_RE.match(a["uuid"]), a
    assert TS_RE.match(a["created_at"]), a
    assert a["blueprint_name"] == "one"
    assert a["requirement_set_index"] == 0
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_create_expands_sets_in_order_with_type_a_doubling(forge):
    forge.create_ok(mixed_bp("mixed"))
    out = alloc_create_ok(forge, "mixed")
    assert [a["requirement_set_index"] for a in out] == [0, 1, 1, 2]
    assert all(a["blueprint_name"] == "mixed" for a in out)
    assert all(a["binding_status"] == "unbound" for a in out)
    assert all(a["assignment_id"] is None for a in out)
    assert len({a["uuid"] for a in out}) == 4
    assert len({a["created_at"] for a in out}) == 1
    # doubled allocations identical except uuid
    x, y = dict(out[1]), dict(out[2])
    x.pop("uuid"), y.pop("uuid")
    assert x == y


def test_type_a_marker_must_match_exactly(forge):
    forge.create_ok({
        "name": "near",
        "requirement_sets": [
            {"resource_type": "a", "resource_count": 1, "capabilities": ["category=type_a"]},
            {"resource_type": "b", "resource_count": 1, "capabilities": ["category=TYPE_A "]},
            {"resource_type": "c", "resource_count": 1, "capabilities": ["category=TYPE_AB"]},
            {"resource_type": "category=TYPE_A", "resource_count": 1},
            {"resource_type": "e", "resource_count": 1, "capabilities": []},
            {"resource_type": "f", "resource_count": 1, "capabilities": ["category=TYPE_A"]},
        ],
    })
    out = alloc_create_ok(forge, "near")
    assert [a["requirement_set_index"] for a in out] == [0, 1, 2, 3, 4, 5, 5]


def test_type_a_marker_duplicated_still_produces_two(forge):
    forge.create_ok(simple_bp("dup", capabilities=["category=TYPE_A", "category=TYPE_A"]))
    out = alloc_create_ok(forge, "dup")
    assert [a["requirement_set_index"] for a in out] == [0, 0]


def test_create_allocations_are_persisted_and_gettable(forge):
    forge.create_ok(mixed_bp("p"))
    out = alloc_create_ok(forge, "p")
    for a in out:
        r = alloc(forge, "get", a["uuid"])
        assert r.returncode == 0, r
        assert r.json == a


def test_repeated_create_appends_new_allocations(forge):
    forge.create_ok(simple_bp("rep"))
    first = alloc_create_ok(forge, "rep")
    second = alloc_create_ok(forge, "rep")
    assert first[0]["uuid"] != second[0]["uuid"]
    listed = alloc_list_ok(forge)
    assert {a["uuid"] for a in listed} == {first[0]["uuid"], second[0]["uuid"]}


def test_create_ignores_extra_payload_keys(forge):
    forge.create_ok(simple_bp("extra"))
    r = alloc(forge, "create", stdin={"blueprint_name": "extra", "color": "blue"})
    assert r.returncode == 0, r
    assert len(r.json) == 1
    assert set(r.json[0].keys()) == ALLOC_KEYS


def test_blueprints_unaffected_by_allocations(forge):
    bp = forge.create_ok(simple_bp("keep"))
    alloc_create_ok(forge, "keep")
    r = forge.blueprint("list")
    assert r.returncode == 0, r
    assert r.json == [bp]


# ---------------------------------------------------------------- create errors

@pytest.mark.parametrize(
    "payload",
    [
        [],
        ["x"],
        "x",
        42,
        None,
        {},
        {"name": "x"},
        {"blueprint_name": 5},
        {"blueprint_name": None},
        {"blueprint_name": ["x"]},
        {"blueprint_name": True},
        {"blueprint_name": ""},
    ],
)
def test_create_invalid_payload_validation_error(forge, payload):
    forge.create_ok(simple_bp("x"))
    r = alloc(forge, "create", stdin=payload)
    assert_error(r, "validation_error")
    assert alloc_list_ok(forge) == []


def test_create_invalid_json_validation_error(forge):
    r = alloc(forge, "create", stdin="{not json")
    assert_error(r, "validation_error")


def test_create_unknown_blueprint_not_found(forge):
    forge.create_ok(simple_bp("exists"))
    r = alloc(forge, "create", stdin={"blueprint_name": "missing"})
    assert_error(r, "not_found")
    assert alloc_list_ok(forge) == []


def test_create_unknown_blueprint_not_found_empty_store(forge):
    r = alloc(forge, "create", stdin={"blueprint_name": "missing"})
    assert_error(r, "not_found")


# ---------------------------------------------------------------- get

def test_get_unknown_not_found(forge):
    r = alloc(forge, "get", MISSING_UUID)
    assert_error(r, "not_found")


def test_get_unknown_not_found_with_existing(forge):
    forge.create_ok(simple_bp("g"))
    alloc_create_ok(forge, "g")
    r = alloc(forge, "get", MISSING_UUID)
    assert_error(r, "not_found")


def test_get_blueprint_uuid_is_not_an_allocation(forge):
    bp = forge.create_ok(simple_bp("g2"))
    alloc_create_ok(forge, "g2")
    r = alloc(forge, "get", bp["uuid"])
    assert_error(r, "not_found")


# ---------------------------------------------------------------- list

def test_list_empty(forge):
    assert alloc_list_ok(forge) == []


def test_list_returns_all_sorted_by_created_at_then_uuid(forge):
    forge.create_ok(mixed_bp("m1"))
    forge.create_ok(simple_bp("m2", capabilities=["category=TYPE_A"]))
    created = alloc_create_ok(forge, "m1") + alloc_create_ok(forge, "m2")
    listed = alloc_list_ok(forge)
    assert len(listed) == 6
    assert sorted(listed, key=lambda a: a["uuid"]) == sorted(created, key=lambda a: a["uuid"])
    assert listed == sorted(listed, key=lambda a: (a["created_at"], a["uuid"]))


def test_list_single_batch_sorted_by_uuid(forge):
    forge.create_ok({
        "name": "batch",
        "requirement_sets": [
            {"resource_type": "t", "resource_count": 1, "capabilities": ["category=TYPE_A"]}
            for _ in range(5)
        ],
    })
    created = alloc_create_ok(forge, "batch")
    assert len(created) == 10
    listed = alloc_list_ok(forge)
    assert [a["uuid"] for a in listed] == sorted(a["uuid"] for a in created)


def test_list_status_filter(forge):
    forge.create_ok(mixed_bp("s"))
    created = alloc_create_ok(forge, "s")
    unbound = alloc_list_ok(forge, "--status", "unbound")
    assert {a["uuid"] for a in unbound} == {a["uuid"] for a in created}
    assert alloc_list_ok(forge, "--status", "bound") == []
    assert alloc_list_ok(forge, "--status", "UNBOUND") == []


def test_list_assignment_filter_no_match(forge):
    forge.create_ok(mixed_bp("asg"))
    alloc_create_ok(forge, "asg")
    assert alloc_list_ok(forge, "--assignment", "assign-1") == []


def test_list_filters_compose(forge):
    forge.create_ok(simple_bp("c"))
    alloc_create_ok(forge, "c")
    assert alloc_list_ok(forge, "--assignment", "a1", "--status", "unbound") == []
    assert alloc_list_ok(forge, "--status", "unbound", "--assignment", "a1") == []
    assert alloc_list_ok(forge, "--status", "bound", "--assignment", "a1") == []


def test_list_filter_on_empty_store(forge):
    assert alloc_list_ok(forge, "--status", "unbound") == []
    assert alloc_list_ok(forge, "--assignment", "x") == []
