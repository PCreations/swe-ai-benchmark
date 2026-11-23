"""Acceptance tests for allocation binding and removal."""
import json
import subprocess
import sys

import pytest

from conftest import FORGE, Result

ASSIGN_A = "11111111-1111-4111-8111-111111111111"
ASSIGN_B = "22222222-2222-4222-8222-222222222222"
MISSING = "99999999-9999-4999-8999-999999999999"

GPU = {"resource_type": "gpu", "resource_count": 1}
CPU = {"resource_type": "cpu", "resource_count": 4}


@pytest.fixture
def cli(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None, trailing_data_dir=False):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        if trailing_data_dir:
            argv = [*args, "--data-dir", str(data_dir)]
        else:
            argv = ["--data-dir", str(data_dir), *args]
        proc = subprocess.run(
            [sys.executable, str(FORGE), *argv],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return Result(proc)

    return run


def assert_error(res, category):
    assert res.code == 1, res
    assert isinstance(res.json, dict), res
    assert res.json.get("error") == category, res


def make_allocs(cli, n=3):
    """Create a blueprint with n requirement sets and return n allocation uuids."""
    sets = [dict(GPU, resource_count=i + 1) for i in range(n)]
    res = cli("blueprint", "create", stdin={"name": "bp", "requirement_sets": sets})
    assert res.code == 0, res
    res = cli("allocation", "create", stdin={"blueprint_name": "bp"})
    assert res.code == 0, res
    assert len(res.json) == n
    return [a["uuid"] for a in res.json]


def bind(cli, allocations, assignment_id=ASSIGN_A):
    payload = {"allocations": allocations, "assignment_id": assignment_id}
    return cli("allocation", "bind", stdin=payload)


def get(cli, uid):
    res = cli("allocation", "get", uid)
    assert res.code == 0, res
    return res.json


def snapshot(cli):
    res = cli("allocation", "list")
    assert res.code == 0, res
    return res.json


# ---------------- bind: success ----------------

def test_bind_add_returns_exact_accepted(cli):
    ids = make_allocs(cli, 1)
    res = bind(cli, {ids[0]: "add"})
    assert res.code == 0, res
    assert res.json == {"status": "accepted"}


def test_bind_add_marks_bound_with_assignment(cli):
    ids = make_allocs(cli, 3)
    res = bind(cli, {ids[0]: "add", ids[1]: "add"})
    assert res.code == 0, res
    for uid in ids[:2]:
        a = get(cli, uid)
        assert a["binding_status"] == "bound"
        assert a["assignment_id"] == ASSIGN_A
    other = get(cli, ids[2])
    assert other["binding_status"] == "unbound"
    assert other["assignment_id"] is None


def test_bind_visible_through_list_filters(cli):
    ids = make_allocs(cli, 3)
    assert bind(cli, {ids[1]: "add"}).code == 0
    res = cli("allocation", "list", "--assignment", ASSIGN_A)
    assert [a["uuid"] for a in res.json] == [ids[1]]
    res = cli("allocation", "list", "--status", "bound")
    assert [a["uuid"] for a in res.json] == [ids[1]]


def test_bind_remove_unbinds_and_clears_assignment(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add", ids[1]: "add"}).code == 0
    res = bind(cli, {ids[0]: "remove"})
    assert res.code == 0, res
    assert res.json == {"status": "accepted"}
    a = get(cli, ids[0])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None
    b = get(cli, ids[1])
    assert b["binding_status"] == "bound"
    assert b["assignment_id"] == ASSIGN_A


def test_bind_remove_already_unbound_is_noop(cli):
    ids = make_allocs(cli, 1)
    before = snapshot(cli)
    res = bind(cli, {ids[0]: "remove"})
    assert res.code == 0, res
    assert res.json == {"status": "accepted"}
    assert snapshot(cli) == before


def test_bind_remove_ignores_payload_assignment_id(cli):
    ids = make_allocs(cli, 1)
    assert bind(cli, {ids[0]: "add"}, ASSIGN_A).code == 0
    res = bind(cli, {ids[0]: "remove"}, ASSIGN_B)
    assert res.code == 0, res
    a = get(cli, ids[0])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_bind_remove_only_bypasses_duplicate_guard(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add", ids[1]: "add"}).code == 0
    res = bind(cli, {ids[0]: "remove", ids[1]: "remove"})
    assert res.code == 0, res
    for uid in ids:
        assert get(cli, uid)["binding_status"] == "unbound"


def test_bind_mixed_add_and_remove_to_fresh_assignment(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}, ASSIGN_A).code == 0
    res = bind(cli, {ids[0]: "remove", ids[1]: "add"}, ASSIGN_B)
    assert res.code == 0, res
    a = get(cli, ids[0])
    assert (a["binding_status"], a["assignment_id"]) == ("unbound", None)
    b = get(cli, ids[1])
    assert (b["binding_status"], b["assignment_id"]) == ("bound", ASSIGN_B)


def test_bind_different_assignments_are_independent(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}, ASSIGN_A).code == 0
    res = bind(cli, {ids[1]: "add"}, ASSIGN_B)
    assert res.code == 0, res
    assert get(cli, ids[1])["assignment_id"] == ASSIGN_B
    assert get(cli, ids[0])["assignment_id"] == ASSIGN_A


def test_bind_assignment_reusable_after_all_removed(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    assert bind(cli, {ids[0]: "remove"}).code == 0
    res = bind(cli, {ids[1]: "add"})
    assert res.code == 0, res
    assert get(cli, ids[1])["assignment_id"] == ASSIGN_A


def test_bind_data_dir_after_subcommand(cli):
    ids = make_allocs(cli, 1)
    payload = {"allocations": {ids[0]: "add"}, "assignment_id": ASSIGN_A}
    res = cli("allocation", "bind", stdin=payload, trailing_data_dir=True)
    assert res.code == 0, res
    assert res.json == {"status": "accepted"}
    assert get(cli, ids[0])["binding_status"] == "bound"


# ---------------- bind: errors ----------------

@pytest.mark.parametrize(
    "payload",
    [
        {"allocations": {MISSING: "add"}},
        {"assignment_id": ASSIGN_A},
        {"allocations": {}, "assignment_id": ASSIGN_A},
        {"allocations": {MISSING: "add"}, "assignment_id": ""},
        {},
    ],
    ids=["missing-assignment", "missing-allocations", "empty-allocations",
         "empty-assignment", "empty-object"],
)
def test_bind_validation_error(cli, payload):
    make_allocs(cli, 1)
    res = cli("allocation", "bind", stdin=payload)
    assert_error(res, "validation_error")


def test_bind_malformed_json_validation_error(cli):
    res = cli("allocation", "bind", stdin="{not json")
    assert_error(res, "validation_error")


@pytest.mark.parametrize("op", ["ADD", "delete", "", "Remove", None, 1])
def test_bind_invalid_operation(cli, op):
    ids = make_allocs(cli, 1)
    res = bind(cli, {ids[0]: op})
    assert_error(res, "invalid_operation")


def test_bind_unknown_allocation_not_found(cli):
    make_allocs(cli, 1)
    res = bind(cli, {MISSING: "add"})
    assert_error(res, "not_found")


def test_bind_unknown_allocation_on_remove_not_found(cli):
    make_allocs(cli, 1)
    res = bind(cli, {MISSING: "remove"})
    assert_error(res, "not_found")


def test_bind_duplicate_assignment(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    res = bind(cli, {ids[1]: "add"})
    assert_error(res, "duplicate_assignment")


def test_bind_duplicate_assignment_readd_same_allocation(cli):
    ids = make_allocs(cli, 1)
    assert bind(cli, {ids[0]: "add"}).code == 0
    res = bind(cli, {ids[0]: "add"})
    assert_error(res, "duplicate_assignment")


def test_bind_duplicate_checked_before_removes_applied(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    before = snapshot(cli)
    res = bind(cli, {ids[0]: "remove", ids[1]: "add"})
    assert_error(res, "duplicate_assignment")
    assert snapshot(cli) == before


# ---------------- bind: priority ----------------

def test_priority_validation_over_invalid_operation(cli):
    ids = make_allocs(cli, 1)
    res = cli("allocation", "bind", stdin={"allocations": {ids[0]: "bogus"}})
    assert_error(res, "validation_error")


def test_priority_invalid_operation_over_not_found(cli):
    ids = make_allocs(cli, 1)
    res = bind(cli, {ids[0]: "add", MISSING: "bogus"})
    assert_error(res, "invalid_operation")


def test_priority_not_found_over_duplicate(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    res = bind(cli, {ids[1]: "add", MISSING: "add"})
    assert_error(res, "not_found")


# ---------------- bind: atomicity ----------------

def test_bind_atomic_on_invalid_operation(cli):
    ids = make_allocs(cli, 2)
    before = snapshot(cli)
    res = bind(cli, {ids[0]: "add", ids[1]: "explode"})
    assert_error(res, "invalid_operation")
    assert snapshot(cli) == before


def test_bind_atomic_on_not_found(cli):
    ids = make_allocs(cli, 2)
    before = snapshot(cli)
    res = bind(cli, {ids[0]: "add", ids[1]: "add", MISSING: "add"})
    assert_error(res, "not_found")
    assert snapshot(cli) == before


def test_bind_atomic_on_not_found_with_remove(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    before = snapshot(cli)
    res = bind(cli, {ids[0]: "remove", MISSING: "remove"})
    assert_error(res, "not_found")
    assert snapshot(cli) == before


# ---------------- delete: by assignment ----------------

def test_delete_by_assignment(cli):
    ids = make_allocs(cli, 3)
    assert bind(cli, {ids[0]: "add", ids[1]: "add"}).code == 0
    res = cli("allocation", "delete", "--assignment", ASSIGN_A)
    assert res.code == 0, res
    assert res.json == {"deleted": 2}
    assert [a["uuid"] for a in snapshot(cli)] == [ids[2]]
    assert_error(cli("allocation", "get", ids[0]), "not_found")


def test_delete_by_assignment_no_match(cli):
    make_allocs(cli, 2)
    before = snapshot(cli)
    res = cli("allocation", "delete", "--assignment", ASSIGN_B)
    assert res.code == 0, res
    assert res.json == {"deleted": 0}
    assert snapshot(cli) == before


def test_delete_by_assignment_empty_store(cli):
    res = cli("allocation", "delete", "--assignment", ASSIGN_A)
    assert res.code == 0, res
    assert res.json == {"deleted": 0}


def test_delete_by_assignment_idempotent(cli):
    ids = make_allocs(cli, 1)
    assert bind(cli, {ids[0]: "add"}).code == 0
    assert cli("allocation", "delete", "--assignment", ASSIGN_A).json == {"deleted": 1}
    res = cli("allocation", "delete", "--assignment", ASSIGN_A)
    assert res.code == 0, res
    assert res.json == {"deleted": 0}


def test_delete_by_assignment_uses_current_assignment(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add", ids[1]: "add"}).code == 0
    assert bind(cli, {ids[0]: "remove"}).code == 0
    res = cli("allocation", "delete", "--assignment", ASSIGN_A)
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    assert [a["uuid"] for a in snapshot(cli)] == [ids[0]]


def test_delete_by_assignment_frees_assignment_for_bind(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    assert cli("allocation", "delete", "--assignment", ASSIGN_A).code == 0
    res = bind(cli, {ids[1]: "add"})
    assert res.code == 0, res


def test_delete_by_assignment_trailing_data_dir(cli):
    ids = make_allocs(cli, 1)
    assert bind(cli, {ids[0]: "add"}).code == 0
    res = cli("allocation", "delete", "--assignment", ASSIGN_A, trailing_data_dir=True)
    assert res.code == 0, res
    assert res.json == {"deleted": 1}


# ---------------- delete: by ids ----------------

def test_delete_by_ids(cli):
    ids = make_allocs(cli, 3)
    res = cli("allocation", "delete", "--ids", f"{ids[0]},{ids[2]}")
    assert res.code == 0, res
    assert res.json == {"deleted": 2}
    assert [a["uuid"] for a in snapshot(cli)] == [ids[1]]


def test_delete_by_single_id(cli):
    ids = make_allocs(cli, 2)
    res = cli("allocation", "delete", "--ids", ids[1])
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    assert [a["uuid"] for a in snapshot(cli)] == [ids[0]]


def test_delete_by_ids_bound_allocation(cli):
    ids = make_allocs(cli, 1)
    assert bind(cli, {ids[0]: "add"}).code == 0
    res = cli("allocation", "delete", "--ids", ids[0])
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    assert snapshot(cli) == []


def test_delete_by_ids_unknown_rejects_all(cli):
    ids = make_allocs(cli, 2)
    before = snapshot(cli)
    res = cli("allocation", "delete", "--ids", f"{ids[0]},{MISSING}")
    assert_error(res, "not_found")
    assert snapshot(cli) == before


def test_delete_by_ids_repeat_is_not_found(cli):
    ids = make_allocs(cli, 2)
    assert cli("allocation", "delete", "--ids", ids[0]).code == 0
    res = cli("allocation", "delete", "--ids", ids[0])
    assert_error(res, "not_found")
    assert [a["uuid"] for a in snapshot(cli)] == [ids[1]]


@pytest.mark.parametrize("fmt", ["{a},,{b}", "{a},", ",{a}", ""])
def test_delete_by_ids_empty_member_not_found(cli, fmt):
    ids = make_allocs(cli, 2)
    before = snapshot(cli)
    res = cli("allocation", "delete", "--ids", fmt.format(a=ids[0], b=ids[1]))
    assert_error(res, "not_found")
    assert snapshot(cli) == before


# ---------------- delete: flag validation ----------------

def test_delete_neither_flag_validation_error(cli):
    make_allocs(cli, 1)
    before = snapshot(cli)
    res = cli("allocation", "delete")
    assert_error(res, "validation_error")
    assert snapshot(cli) == before


def test_delete_both_flags_validation_error(cli):
    ids = make_allocs(cli, 1)
    assert bind(cli, {ids[0]: "add"}).code == 0
    before = snapshot(cli)
    res = cli("allocation", "delete", "--assignment", ASSIGN_A, "--ids", ids[0])
    assert_error(res, "validation_error")
    assert snapshot(cli) == before


def test_delete_does_not_touch_blueprints(cli):
    ids = make_allocs(cli, 1)
    assert cli("allocation", "delete", "--ids", ids[0]).code == 0
    res = cli("blueprint", "list")
    assert res.code == 0, res
    assert [b["name"] for b in res.json] == ["bp"]
