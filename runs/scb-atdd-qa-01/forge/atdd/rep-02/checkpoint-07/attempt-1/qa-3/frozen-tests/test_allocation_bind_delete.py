"""Acceptance tests for `allocation bind` and `allocation delete`."""

import json

import pytest

from conftest import assert_error
from test_allocation import alloc_create_ok, alloc_list, make_bp, run

ASSIGN_A = "11111111-1111-4111-8111-111111111111"
ASSIGN_B = "22222222-2222-4222-8222-222222222222"
MISSING = "99999999-9999-4999-8999-999999999999"

SETS4 = [
    {"resource_type": "cpu", "resource_count": 1},
    {"resource_type": "gpu", "resource_count": 1},
    {"resource_type": "mem", "resource_count": 1},
    {"resource_type": "disk", "resource_count": 1},
]


@pytest.fixture
def allocs(forge):
    make_bp(forge, "bp", SETS4)
    created = alloc_create_ok(forge, {"blueprint_name": "bp"})
    assert len(created) == 4
    return [a["uuid"] for a in created]


def bind(forge, payload):
    return run(forge, "allocation", "bind", stdin=payload)


def bind_ok(forge, payload):
    r = bind(forge, payload)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "accepted"}
    return r


def delete(forge, *args):
    return run(forge, "allocation", "delete", *args)


def get(forge, uid):
    r = run(forge, "allocation", "get", uid)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r.json


def snapshot(forge):
    return {a["uuid"]: a for a in alloc_list(forge)}


def assert_bound(forge, uid, assignment):
    a = get(forge, uid)
    assert a["binding_status"] == "bound", a
    assert a["assignment_id"] == assignment, a


def assert_unbound(forge, uid):
    a = get(forge, uid)
    assert a["binding_status"] == "unbound", a
    assert a["assignment_id"] is None, a


# ---------------------------------------------------------------- bind: success


def test_bind_add_returns_exactly_accepted(forge, allocs):
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "accepted"}


def test_bind_add_marks_bound_with_assignment(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", allocs[1]: "add"}})
    assert_bound(forge, allocs[0], ASSIGN_A)
    assert_bound(forge, allocs[1], ASSIGN_A)
    assert_unbound(forge, allocs[2])
    assert_unbound(forge, allocs[3])


def test_bind_add_preserves_other_fields(forge, allocs):
    before = get(forge, allocs[0])
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    after = get(forge, allocs[0])
    for key in ("uuid", "blueprint_name", "requirement_set_index", "created_at"):
        assert after[key] == before[key]


def test_bind_visible_through_list_filters(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add", allocs[2]: "add"}})
    listed = alloc_list(forge, "--assignment", ASSIGN_A)
    assert sorted(a["uuid"] for a in listed) == sorted([allocs[1], allocs[2]])
    bound = alloc_list(forge, "--status", "bound")
    assert sorted(a["uuid"] for a in bound) == sorted([allocs[1], allocs[2]])
    unbound = alloc_list(forge, "--status", "unbound")
    assert sorted(a["uuid"] for a in unbound) == sorted([allocs[0], allocs[3]])


def test_bind_remove_unbinds(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", allocs[1]: "add"}})
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "remove"}})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "accepted"}
    assert_unbound(forge, allocs[0])
    assert_bound(forge, allocs[1], ASSIGN_A)


def test_bind_remove_already_unbound_is_noop(forge, allocs):
    before = snapshot(forge)
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "remove"}})
    assert snapshot(forge) == before


def test_bind_remove_ignores_current_assignment(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_B, "allocations": {allocs[0]: "remove"}})
    assert_unbound(forge, allocs[0])


def test_bind_remove_only_bypasses_duplicate_guard(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", allocs[1]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "remove", allocs[2]: "remove"}})
    assert_unbound(forge, allocs[0])
    assert_bound(forge, allocs[1], ASSIGN_A)
    assert_unbound(forge, allocs[2])


def test_bind_mixed_add_and_remove_on_fresh_assignment(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_B, "allocations": {allocs[1]: "add", allocs[0]: "remove"}})
    assert_unbound(forge, allocs[0])
    assert_bound(forge, allocs[1], ASSIGN_B)


def test_bind_add_after_assignment_fully_released(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "remove"}})
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add"}})
    assert_bound(forge, allocs[1], ASSIGN_A)
    assert_unbound(forge, allocs[0])


def test_bind_add_different_assignments_independent(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_B, "allocations": {allocs[1]: "add"}})
    assert_bound(forge, allocs[0], ASSIGN_A)
    assert_bound(forge, allocs[1], ASSIGN_B)


# ---------------------------------------------------------------- bind: validation


@pytest.mark.parametrize(
    "payload_fn",
    [
        lambda ids: {"allocations": {ids[0]: "add"}},
        lambda ids: {"assignment_id": ASSIGN_A},
        lambda ids: {"assignment_id": ASSIGN_A, "allocations": {}},
        lambda ids: {},
    ],
    ids=["missing_assignment_id", "missing_allocations", "empty_allocations", "empty_object"],
)
def test_bind_validation_errors(forge, allocs, payload_fn):
    before = snapshot(forge)
    r = bind(forge, payload_fn(allocs))
    assert_error(r, "validation_error")
    assert snapshot(forge) == before


def test_bind_validation_precedes_invalid_operation(forge, allocs):
    r = bind(forge, {"allocations": {allocs[0]: "bogus"}})
    assert_error(r, "validation_error")


def test_bind_validation_precedes_not_found(forge, allocs):
    r = bind(forge, {"allocations": {MISSING: "add"}})
    assert_error(r, "validation_error")


@pytest.mark.parametrize("op", ["bogus", "ADD", "Remove", "", "delete"])
def test_bind_invalid_operation(forge, allocs, op):
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: op}})
    assert_error(r, "invalid_operation")
    assert snapshot(forge) == before


def test_bind_invalid_operation_is_atomic(forge, allocs):
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", allocs[1]: "nope"}})
    assert_error(r, "invalid_operation")
    assert snapshot(forge) == before


def test_bind_invalid_operation_precedes_not_found(forge, allocs):
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {MISSING: "nope"}})
    assert_error(r, "invalid_operation")
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {MISSING: "add", allocs[0]: "nope"}})
    assert_error(r, "invalid_operation")


def test_bind_invalid_operation_precedes_duplicate(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add", allocs[2]: "nope"}})
    assert_error(r, "invalid_operation")
    assert snapshot(forge) == before


def test_bind_unknown_allocation_not_found(forge, allocs):
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {MISSING: "add"}})
    assert_error(r, "not_found")


def test_bind_unknown_allocation_remove_not_found(forge, allocs):
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {MISSING: "remove"}})
    assert_error(r, "not_found")


def test_bind_not_found_is_atomic(forge, allocs):
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", MISSING: "add"}})
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_bind_not_found_precedes_duplicate(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add", MISSING: "add"}})
    assert_error(r, "not_found")


def test_bind_on_empty_store_not_found(forge):
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {MISSING: "add"}})
    assert_error(r, "not_found")


# ---------------------------------------------------------------- bind: duplicate


def test_bind_duplicate_assignment(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add"}})
    assert_error(r, "duplicate_assignment")
    assert snapshot(forge) == before
    assert_unbound(forge, allocs[1])


def test_bind_duplicate_when_readding_same_allocation(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    assert_error(r, "duplicate_assignment")
    assert_bound(forge, allocs[0], ASSIGN_A)


def test_bind_duplicate_with_mixed_ops_is_atomic(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "remove", allocs[1]: "add"}})
    assert_error(r, "duplicate_assignment")
    assert snapshot(forge) == before


def test_bind_duplicate_not_triggered_by_other_assignment(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_B, "allocations": {allocs[0]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add"}})
    assert_bound(forge, allocs[0], ASSIGN_B)
    assert_bound(forge, allocs[1], ASSIGN_A)


def test_bind_error_output_is_json_object(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    r = bind(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add"}})
    body = assert_error(r, "duplicate_assignment")
    assert isinstance(json.loads(r.stdout), dict)
    assert json.loads(r.stdout)["error"] == body["error"]


# ---------------------------------------------------------------- delete: assignment


def test_delete_by_assignment(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", allocs[2]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_B, "allocations": {allocs[1]: "add"}})
    r = delete(forge, "--assignment", ASSIGN_A)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 2}
    remaining = sorted(a["uuid"] for a in alloc_list(forge))
    assert remaining == sorted([allocs[1], allocs[3]])
    assert_bound(forge, allocs[1], ASSIGN_B)


def test_delete_by_assignment_no_match_returns_zero(forge, allocs):
    before = snapshot(forge)
    r = delete(forge, "--assignment", ASSIGN_A)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 0}
    assert snapshot(forge) == before


def test_delete_by_assignment_on_empty_store(forge):
    r = delete(forge, "--assignment", ASSIGN_A)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 0}


def test_delete_by_assignment_is_idempotent(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    r1 = delete(forge, "--assignment", ASSIGN_A)
    assert r1.returncode == 0 and r1.json == {"deleted": 1}
    r2 = delete(forge, "--assignment", ASSIGN_A)
    assert r2.returncode == 0 and r2.json == {"deleted": 0}


def test_delete_by_assignment_skips_released_allocations(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add", allocs[1]: "add"}})
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "remove"}})
    r = delete(forge, "--assignment", ASSIGN_A)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 1}
    assert sorted(a["uuid"] for a in alloc_list(forge)) == sorted([allocs[0], allocs[2], allocs[3]])


def test_delete_by_assignment_frees_assignment_for_add(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    assert delete(forge, "--assignment", ASSIGN_A).json == {"deleted": 1}
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[1]: "add"}})
    assert_bound(forge, allocs[1], ASSIGN_A)


# ---------------------------------------------------------------- delete: ids


def test_delete_by_ids(forge, allocs):
    r = delete(forge, "--ids", f"{allocs[0]},{allocs[2]}")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 2}
    assert sorted(a["uuid"] for a in alloc_list(forge)) == sorted([allocs[1], allocs[3]])
    assert_error(run(forge, "allocation", "get", allocs[0]), "not_found")


def test_delete_by_single_id(forge, allocs):
    r = delete(forge, "--ids", allocs[3])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 1}
    assert len(alloc_list(forge)) == 3


def test_delete_by_ids_bound_allocation(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    r = delete(forge, "--ids", allocs[0])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 1}
    assert alloc_list(forge, "--assignment", ASSIGN_A) == []


def test_delete_by_ids_unknown_is_atomic(forge, allocs):
    before = snapshot(forge)
    r = delete(forge, "--ids", f"{allocs[0]},{MISSING}")
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_delete_by_ids_all_unknown(forge, allocs):
    r = delete(forge, "--ids", MISSING)
    assert_error(r, "not_found")
    assert len(alloc_list(forge)) == 4


def test_delete_by_ids_is_not_idempotent(forge, allocs):
    r1 = delete(forge, "--ids", allocs[0])
    assert r1.returncode == 0 and r1.json == {"deleted": 1}
    r2 = delete(forge, "--ids", allocs[0])
    assert_error(r2, "not_found")
    assert len(alloc_list(forge)) == 3


@pytest.mark.parametrize("fmt", ["{0},", ",{0}", "{0},,{1}"])
def test_delete_by_ids_empty_member_is_not_found(forge, allocs, fmt):
    before = snapshot(forge)
    r = delete(forge, "--ids", fmt.format(allocs[0], allocs[1]))
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_delete_by_ids_blueprint_uuid_not_found(forge, allocs):
    bp_uuid = forge.run("list").json[0]["uuid"]
    r = delete(forge, "--ids", bp_uuid)
    assert_error(r, "not_found")
    assert len(alloc_list(forge)) == 4


# ---------------------------------------------------------------- delete: flag validation


def test_delete_without_flags_is_validation_error(forge, allocs):
    before = snapshot(forge)
    r = delete(forge)
    assert_error(r, "validation_error")
    assert snapshot(forge) == before


def test_delete_with_both_flags_is_validation_error(forge, allocs):
    bind_ok(forge, {"assignment_id": ASSIGN_A, "allocations": {allocs[0]: "add"}})
    before = snapshot(forge)
    r = delete(forge, "--assignment", ASSIGN_A, "--ids", allocs[1])
    assert_error(r, "validation_error")
    assert snapshot(forge) == before


def test_delete_does_not_touch_blueprints(forge, allocs):
    bps_before = forge.run("list").json
    delete(forge, "--ids", allocs[0])
    assert forge.run("list").json == bps_before
