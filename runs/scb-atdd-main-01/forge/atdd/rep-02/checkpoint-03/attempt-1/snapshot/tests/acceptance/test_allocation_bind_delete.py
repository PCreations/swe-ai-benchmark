import pytest

from conftest import assert_error, simple_bp

MISSING_UUID = "00000000-0000-4000-8000-000000000000"
ASG1 = "11111111-1111-4111-8111-111111111111"
ASG2 = "22222222-2222-4222-8222-222222222222"


def alloc(forge, *args, stdin=""):
    return forge.run("allocation", *args, stdin=stdin)


def make_allocs(forge, name="bp", count=3):
    forge.create_ok({
        "name": name,
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 1} for _ in range(count)
        ],
    })
    r = alloc(forge, "create", stdin={"blueprint_name": name})
    assert r.returncode == 0, r
    assert len(r.json) == count, r
    return [a["uuid"] for a in r.json]


def snapshot(forge):
    r = alloc(forge, "list")
    assert r.returncode == 0, r
    return {a["uuid"]: a for a in r.json}


def get(forge, uuid):
    r = alloc(forge, "get", uuid)
    assert r.returncode == 0, r
    return r.json


def bind(forge, payload):
    return alloc(forge, "bind", stdin=payload)


def bind_ok(forge, assignment_id, ops):
    r = bind(forge, {"assignment_id": assignment_id, "allocations": ops})
    assert r.returncode == 0, r
    assert r.json == {"status": "accepted"}, r
    return r


# ---------------------------------------------------------------- bind success

def test_bind_add_sets_bound_and_assignment(forge):
    ids = make_allocs(forge)
    before = snapshot(forge)
    bind_ok(forge, ASG1, {ids[0]: "add", ids[1]: "add"})
    for u in ids[:2]:
        a = get(forge, u)
        assert a["binding_status"] == "bound"
        assert a["assignment_id"] == ASG1
        # other fields unchanged
        exp = dict(before[u])
        exp["binding_status"] = "bound"
        exp["assignment_id"] = ASG1
        assert a == exp
    assert get(forge, ids[2]) == before[ids[2]]


def test_bind_response_exact(forge):
    ids = make_allocs(forge, count=1)
    r = bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add"}})
    assert r.returncode == 0, r
    assert r.json == {"status": "accepted"}


def test_bind_visible_in_list_filters(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add", ids[2]: "add"})
    r = alloc(forge, "list", "--assignment", ASG1)
    assert r.returncode == 0, r
    assert {a["uuid"] for a in r.json} == {ids[0], ids[2]}
    r = alloc(forge, "list", "--status", "bound")
    assert {a["uuid"] for a in r.json} == {ids[0], ids[2]}
    r = alloc(forge, "list", "--status", "unbound")
    assert {a["uuid"] for a in r.json} == {ids[1]}


def test_bind_remove_unbinds(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add", ids[1]: "add"})
    bind_ok(forge, ASG1, {ids[0]: "remove"})
    a = get(forge, ids[0])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None
    b = get(forge, ids[1])
    assert b["binding_status"] == "bound"
    assert b["assignment_id"] == ASG1


def test_bind_remove_already_unbound_is_noop(forge):
    ids = make_allocs(forge)
    before = snapshot(forge)
    bind_ok(forge, ASG1, {ids[0]: "remove"})
    assert snapshot(forge) == before


def test_bind_remove_ignores_payload_assignment_id(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    bind_ok(forge, ASG2, {ids[0]: "remove"})
    a = get(forge, ids[0])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_bind_remove_only_bypasses_duplicate_check(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add", ids[1]: "add"})
    # ASG1 already has bound allocations; remove-only payload must succeed
    bind_ok(forge, ASG1, {ids[0]: "remove", ids[2]: "remove"})
    assert get(forge, ids[0])["binding_status"] == "unbound"
    assert get(forge, ids[1])["assignment_id"] == ASG1


def test_bind_add_after_all_removed_allowed(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    bind_ok(forge, ASG1, {ids[0]: "remove"})
    bind_ok(forge, ASG1, {ids[1]: "add"})
    assert get(forge, ids[1])["assignment_id"] == ASG1
    assert get(forge, ids[0])["assignment_id"] is None


def test_bind_different_assignments_independent(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    bind_ok(forge, ASG2, {ids[1]: "add"})
    assert get(forge, ids[0])["assignment_id"] == ASG1
    assert get(forge, ids[1])["assignment_id"] == ASG2


def test_bind_mixed_add_and_remove(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG2, {ids[0]: "add"})
    bind_ok(forge, ASG1, {ids[0]: "remove", ids[1]: "add"})
    assert get(forge, ids[0])["binding_status"] == "unbound"
    assert get(forge, ids[0])["assignment_id"] is None
    assert get(forge, ids[1])["binding_status"] == "bound"
    assert get(forge, ids[1])["assignment_id"] == ASG1


# ---------------------------------------------------------------- bind errors

@pytest.mark.parametrize(
    "payload_fn",
    [
        lambda ids: {"allocations": {ids[0]: "add"}},
        lambda ids: {"assignment_id": ASG1},
        lambda ids: {"assignment_id": ASG1, "allocations": {}},
        lambda ids: {},
    ],
    ids=["missing_assignment", "missing_allocations", "empty_allocations", "empty_payload"],
)
def test_bind_validation_error(forge, payload_fn):
    ids = make_allocs(forge)
    before = snapshot(forge)
    r = bind(forge, payload_fn(ids))
    assert_error(r, "validation_error")
    assert snapshot(forge) == before


def test_bind_validation_beats_other_errors(forge):
    make_allocs(forge)
    r = bind(forge, {"allocations": {MISSING_UUID: "bogus"}})
    assert_error(r, "validation_error")


@pytest.mark.parametrize("op", ["bogus", "ADD", "Remove", "", "delete"])
def test_bind_invalid_operation(forge, op):
    ids = make_allocs(forge)
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add", ids[1]: op}})
    assert_error(r, "invalid_operation")
    assert snapshot(forge) == before


def test_bind_invalid_operation_beats_not_found(forge):
    ids = make_allocs(forge)
    r = bind(forge, {"assignment_id": ASG1,
                     "allocations": {MISSING_UUID: "add", ids[0]: "nope"}})
    assert_error(r, "invalid_operation")


def test_bind_invalid_operation_beats_duplicate(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    r = bind(forge, {"assignment_id": ASG1,
                     "allocations": {ids[1]: "add", ids[2]: "zap"}})
    assert_error(r, "invalid_operation")


def test_bind_not_found_atomic(forge):
    ids = make_allocs(forge)
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASG1,
                     "allocations": {ids[0]: "add", MISSING_UUID: "add"}})
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_bind_not_found_on_remove(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASG1,
                     "allocations": {ids[0]: "remove", MISSING_UUID: "remove"}})
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_bind_not_found_empty_store(forge):
    r = bind(forge, {"assignment_id": ASG1, "allocations": {MISSING_UUID: "add"}})
    assert_error(r, "not_found")


def test_bind_not_found_beats_duplicate(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    r = bind(forge, {"assignment_id": ASG1,
                     "allocations": {ids[1]: "add", MISSING_UUID: "add"}})
    assert_error(r, "not_found")


def test_bind_duplicate_assignment(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASG1, "allocations": {ids[1]: "add"}})
    assert_error(r, "duplicate_assignment")
    assert snapshot(forge) == before


def test_bind_duplicate_assignment_readd_same(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    r = bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add"}})
    assert_error(r, "duplicate_assignment")


def test_bind_duplicate_assignment_with_mixed_ops_atomic(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    before = snapshot(forge)
    r = bind(forge, {"assignment_id": ASG1,
                     "allocations": {ids[0]: "remove", ids[1]: "add"}})
    assert_error(r, "duplicate_assignment")
    assert snapshot(forge) == before


# ---------------------------------------------------------------- delete by assignment

def test_delete_by_assignment(forge):
    ids = make_allocs(forge, count=4)
    bind_ok(forge, ASG1, {ids[0]: "add", ids[1]: "add"})
    bind_ok(forge, ASG2, {ids[2]: "add"})
    r = alloc(forge, "delete", "--assignment", ASG1)
    assert r.returncode == 0, r
    assert r.json == {"deleted": 2}
    assert set(snapshot(forge)) == {ids[2], ids[3]}
    assert_error(alloc(forge, "get", ids[0]), "not_found")


def test_delete_by_assignment_no_match(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    before = snapshot(forge)
    r = alloc(forge, "delete", "--assignment", ASG2)
    assert r.returncode == 0, r
    assert r.json == {"deleted": 0}
    assert snapshot(forge) == before


def test_delete_by_assignment_empty_store(forge):
    r = alloc(forge, "delete", "--assignment", ASG1)
    assert r.returncode == 0, r
    assert r.json == {"deleted": 0}


def test_delete_by_assignment_idempotent(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    r1 = alloc(forge, "delete", "--assignment", ASG1)
    assert r1.json == {"deleted": 1}, r1
    r2 = alloc(forge, "delete", "--assignment", ASG1)
    assert r2.returncode == 0, r2
    assert r2.json == {"deleted": 0}


def test_delete_by_assignment_uses_current_assignment(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add", ids[1]: "add"})
    bind_ok(forge, ASG1, {ids[0]: "remove"})
    r = alloc(forge, "delete", "--assignment", ASG1)
    assert r.returncode == 0, r
    assert r.json == {"deleted": 1}
    assert set(snapshot(forge)) == {ids[0], ids[2]}


def test_delete_by_assignment_frees_assignment_for_add(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    alloc(forge, "delete", "--assignment", ASG1)
    bind_ok(forge, ASG1, {ids[1]: "add"})


# ---------------------------------------------------------------- delete by ids

def test_delete_by_ids(forge):
    ids = make_allocs(forge)
    r = alloc(forge, "delete", "--ids", f"{ids[0]},{ids[2]}")
    assert r.returncode == 0, r
    assert r.json == {"deleted": 2}
    assert set(snapshot(forge)) == {ids[1]}


def test_delete_by_single_id(forge):
    ids = make_allocs(forge)
    r = alloc(forge, "delete", "--ids", ids[1])
    assert r.returncode == 0, r
    assert r.json == {"deleted": 1}
    assert set(snapshot(forge)) == {ids[0], ids[2]}


def test_delete_by_ids_bound_allocations(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    r = alloc(forge, "delete", "--ids", ids[0])
    assert r.returncode == 0, r
    assert r.json == {"deleted": 1}
    assert set(snapshot(forge)) == {ids[1], ids[2]}


def test_delete_by_ids_missing_rejects_all(forge):
    ids = make_allocs(forge)
    before = snapshot(forge)
    r = alloc(forge, "delete", "--ids", f"{ids[0]},{MISSING_UUID}")
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_delete_by_ids_not_idempotent(forge):
    ids = make_allocs(forge)
    r1 = alloc(forge, "delete", "--ids", ids[0])
    assert r1.json == {"deleted": 1}, r1
    r2 = alloc(forge, "delete", "--ids", ids[0])
    assert_error(r2, "not_found")


@pytest.mark.parametrize("fmt", ["{a},,{b}", "{a},", ",{a}"])
def test_delete_by_ids_empty_member_not_found(forge, fmt):
    ids = make_allocs(forge)
    before = snapshot(forge)
    r = alloc(forge, "delete", "--ids", fmt.format(a=ids[0], b=ids[1]))
    assert_error(r, "not_found")
    assert snapshot(forge) == before


def test_delete_by_ids_empty_store(forge):
    r = alloc(forge, "delete", "--ids", MISSING_UUID)
    assert_error(r, "not_found")


# ---------------------------------------------------------------- delete mode validation

def test_delete_requires_a_mode(forge):
    make_allocs(forge)
    before = snapshot(forge)
    r = alloc(forge, "delete")
    assert_error(r, "validation_error")
    assert snapshot(forge) == before


def test_delete_both_modes_rejected(forge):
    ids = make_allocs(forge)
    bind_ok(forge, ASG1, {ids[0]: "add"})
    before = snapshot(forge)
    r = alloc(forge, "delete", "--assignment", ASG1, "--ids", ids[1])
    assert_error(r, "validation_error")
    assert snapshot(forge) == before


def test_delete_both_modes_rejected_even_with_missing_ids(forge):
    make_allocs(forge)
    r = alloc(forge, "delete", "--ids", MISSING_UUID, "--assignment", ASG1)
    assert_error(r, "validation_error")
