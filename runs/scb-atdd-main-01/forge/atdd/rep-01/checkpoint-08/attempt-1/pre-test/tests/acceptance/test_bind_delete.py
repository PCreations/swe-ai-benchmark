import json
import subprocess
import sys

import pytest

from conftest import FORGE, legacy_view

ASG1 = "11111111-1111-4111-8111-111111111111"
ASG2 = "22222222-2222-4222-8222-222222222222"
MISSING = "00000000-0000-4000-8000-000000000000"


class R:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.raw = json.loads(proc.stdout)
            self.json = legacy_view(self.raw)
        except (ValueError, TypeError):
            self.raw = None
            self.json = None

    def __repr__(self):
        return f"R(code={self.code}, stdout={self.stdout!r}, stderr={self.stderr!r})"


@pytest.fixture
def cli(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(data_dir), *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return R(proc)

    return run


def assert_error(r, category):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r


def setup_allocs(cli, n=3):
    r = cli(
        "blueprint",
        "create",
        stdin={
            "name": "bp",
            "requirement_sets": [{"resource_type": "gpu", "resource_count": 1} for _ in range(n)],
        },
    )
    assert r.code == 0, r
    r = cli("allocation", "create", stdin={"blueprint_name": "bp"})
    assert r.code == 0, r
    assert len(r.json) == n
    return [a["uuid"] for a in r.json]


def get(cli, uuid):
    r = cli("allocation", "get", uuid)
    assert r.code == 0, r
    return r.json


def snapshot(cli):
    r = cli("allocation", "list")
    assert r.code == 0, r
    return r.json


def bind(cli, assignment, ops):
    return cli("allocation", "bind", stdin={"assignment_id": assignment, "allocations": ops})


def bind_ok(cli, assignment, ops):
    r = bind(cli, assignment, ops)
    assert r.code == 0, r
    assert r.json == {"status": "accepted"}, r
    return r


# ---------- bind ----------

def test_bind_add_sets_bound_and_assignment(cli):
    ids = setup_allocs(cli, 3)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[1]: "add"})
    for u in ids[:2]:
        a = get(cli, u)
        assert a["binding_status"] == "bound"
        assert a["assignment_id"] == ASG1
    a = get(cli, ids[2])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_bind_response_exact(cli):
    ids = setup_allocs(cli, 1)
    r = bind(cli, ASG1, {ids[0]: "add"})
    assert r.code == 0, r
    assert r.json == {"status": "accepted"}


def test_bind_preserves_other_fields(cli):
    ids = setup_allocs(cli, 1)
    before = get(cli, ids[0])
    bind_ok(cli, ASG1, {ids[0]: "add"})
    after = get(cli, ids[0])
    for k in ("uuid", "blueprint_name", "requirement_set_index", "created_at"):
        assert after[k] == before[k]


def test_bind_visible_in_list_filters(cli):
    ids = setup_allocs(cli, 3)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[2]: "add"})
    r = cli("allocation", "list", "--assignment", ASG1)
    assert r.code == 0, r
    assert sorted(a["uuid"] for a in r.json) == sorted([ids[0], ids[2]])
    r = cli("allocation", "list", "--status", "bound")
    assert sorted(a["uuid"] for a in r.json) == sorted([ids[0], ids[2]])
    r = cli("allocation", "list", "--status", "unbound")
    assert [a["uuid"] for a in r.json] == [ids[1]]


def test_bind_remove_unbinds(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[1]: "add"})
    bind_ok(cli, ASG1, {ids[0]: "remove"})
    a = get(cli, ids[0])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None
    b = get(cli, ids[1])
    assert b["binding_status"] == "bound"
    assert b["assignment_id"] == ASG1


def test_bind_remove_already_unbound_noop(cli):
    ids = setup_allocs(cli, 2)
    before = snapshot(cli)
    bind_ok(cli, ASG1, {ids[0]: "remove"})
    assert snapshot(cli) == before


def test_bind_remove_ignores_payload_assignment(cli):
    ids = setup_allocs(cli, 1)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    bind_ok(cli, ASG2, {ids[0]: "remove"})
    a = get(cli, ids[0])
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_bind_remove_only_bypasses_duplicate_guard(cli):
    ids = setup_allocs(cli, 3)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[1]: "add"})
    bind_ok(cli, ASG1, {ids[1]: "remove", ids[2]: "remove"})
    assert get(cli, ids[0])["assignment_id"] == ASG1
    assert get(cli, ids[1])["binding_status"] == "unbound"


def test_bind_mixed_add_and_remove(cli):
    ids = setup_allocs(cli, 3)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    bind_ok(cli, ASG2, {ids[0]: "remove", ids[1]: "add"})
    assert get(cli, ids[0])["binding_status"] == "unbound"
    b = get(cli, ids[1])
    assert b["binding_status"] == "bound"
    assert b["assignment_id"] == ASG2


def test_bind_rebind_after_full_removal(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    bind_ok(cli, ASG1, {ids[0]: "remove"})
    bind_ok(cli, ASG1, {ids[1]: "add"})
    assert get(cli, ids[1])["assignment_id"] == ASG1


def test_bind_different_assignments_independent(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    bind_ok(cli, ASG2, {ids[1]: "add"})
    assert get(cli, ids[0])["assignment_id"] == ASG1
    assert get(cli, ids[1])["assignment_id"] == ASG2


# ---------- bind errors ----------

@pytest.mark.parametrize(
    "payload",
    [
        {"allocations": {"X": "add"}},
        {"assignment_id": ASG1},
        {"assignment_id": ASG1, "allocations": {}},
        {},
    ],
)
def test_bind_validation_errors(cli, payload):
    ids = setup_allocs(cli, 1)
    payload = json.loads(json.dumps(payload).replace('"X"', json.dumps(ids[0])))
    before = snapshot(cli)
    r = cli("allocation", "bind", stdin=payload)
    assert_error(r, "validation_error")
    assert snapshot(cli) == before


def test_bind_validation_before_invalid_operation(cli):
    ids = setup_allocs(cli, 1)
    r = cli("allocation", "bind", stdin={"allocations": {ids[0]: "bogus"}})
    assert_error(r, "validation_error")


@pytest.mark.parametrize("op", ["bogus", "ADD", "Remove", "", "delete"])
def test_bind_invalid_operation(cli, op):
    ids = setup_allocs(cli, 2)
    before = snapshot(cli)
    r = bind(cli, ASG1, {ids[0]: "add", ids[1]: op})
    assert_error(r, "invalid_operation")
    assert snapshot(cli) == before


def test_bind_invalid_operation_before_not_found(cli):
    ids = setup_allocs(cli, 1)
    r = bind(cli, ASG1, {MISSING: "add", ids[0]: "nope"})
    assert_error(r, "invalid_operation")


def test_bind_not_found_atomic(cli):
    ids = setup_allocs(cli, 2)
    before = snapshot(cli)
    r = bind(cli, ASG1, {ids[0]: "add", MISSING: "add", ids[1]: "add"})
    assert_error(r, "not_found")
    assert snapshot(cli) == before


def test_bind_not_found_on_remove(cli):
    ids = setup_allocs(cli, 1)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    before = snapshot(cli)
    r = bind(cli, ASG1, {ids[0]: "remove", MISSING: "remove"})
    assert_error(r, "not_found")
    assert snapshot(cli) == before


def test_bind_not_found_before_duplicate(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    r = bind(cli, ASG1, {ids[1]: "add", MISSING: "add"})
    assert_error(r, "not_found")


def test_bind_duplicate_assignment(cli):
    ids = setup_allocs(cli, 3)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    before = snapshot(cli)
    r = bind(cli, ASG1, {ids[1]: "add", ids[2]: "add"})
    assert_error(r, "duplicate_assignment")
    assert snapshot(cli) == before


def test_bind_duplicate_assignment_with_mixed_ops_atomic(cli):
    ids = setup_allocs(cli, 3)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    before = snapshot(cli)
    r = bind(cli, ASG1, {ids[0]: "remove", ids[1]: "add"})
    assert_error(r, "duplicate_assignment")
    assert snapshot(cli) == before


def test_bind_duplicate_assignment_same_allocation(cli):
    ids = setup_allocs(cli, 1)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    r = bind(cli, ASG1, {ids[0]: "add"})
    assert_error(r, "duplicate_assignment")


# ---------- delete by assignment ----------

def test_delete_by_assignment(cli):
    ids = setup_allocs(cli, 4)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[2]: "add"})
    bind_ok(cli, ASG2, {ids[3]: "add"})
    r = cli("allocation", "delete", "--assignment", ASG1)
    assert r.code == 0, r
    assert r.json == {"deleted": 2}
    remaining = sorted(a["uuid"] for a in snapshot(cli))
    assert remaining == sorted([ids[1], ids[3]])
    assert_error(cli("allocation", "get", ids[0]), "not_found")


def test_delete_by_assignment_no_match(cli):
    setup_allocs(cli, 2)
    before = snapshot(cli)
    r = cli("allocation", "delete", "--assignment", ASG1)
    assert r.code == 0, r
    assert r.json == {"deleted": 0}
    assert snapshot(cli) == before


def test_delete_by_assignment_idempotent(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[1]: "add"})
    r = cli("allocation", "delete", "--assignment", ASG1)
    assert r.json == {"deleted": 2}, r
    r = cli("allocation", "delete", "--assignment", ASG1)
    assert r.code == 0, r
    assert r.json == {"deleted": 0}


def test_delete_by_assignment_uses_current_assignment(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add", ids[1]: "add"})
    bind_ok(cli, ASG1, {ids[1]: "remove"})
    r = cli("allocation", "delete", "--assignment", ASG1)
    assert r.json == {"deleted": 1}, r
    assert [a["uuid"] for a in snapshot(cli)] == [ids[1]]


def test_delete_by_assignment_empty_store(cli):
    r = cli("allocation", "delete", "--assignment", ASG1)
    assert r.code == 0, r
    assert r.json == {"deleted": 0}


def test_delete_by_assignment_allows_rebinding(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    cli("allocation", "delete", "--assignment", ASG1)
    bind_ok(cli, ASG1, {ids[1]: "add"})


# ---------- delete by ids ----------

def test_delete_by_ids(cli):
    ids = setup_allocs(cli, 3)
    r = cli("allocation", "delete", "--ids", f"{ids[0]},{ids[2]}")
    assert r.code == 0, r
    assert r.json == {"deleted": 2}
    assert [a["uuid"] for a in snapshot(cli)] == [ids[1]]


def test_delete_by_single_id(cli):
    ids = setup_allocs(cli, 2)
    r = cli("allocation", "delete", "--ids", ids[1])
    assert r.code == 0, r
    assert r.json == {"deleted": 1}
    assert [a["uuid"] for a in snapshot(cli)] == [ids[0]]


def test_delete_by_ids_bound_allocation(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    r = cli("allocation", "delete", "--ids", ids[0])
    assert r.json == {"deleted": 1}, r
    assert [a["uuid"] for a in snapshot(cli)] == [ids[1]]


def test_delete_by_ids_missing_atomic(cli):
    ids = setup_allocs(cli, 2)
    before = snapshot(cli)
    r = cli("allocation", "delete", "--ids", f"{ids[0]},{MISSING}")
    assert_error(r, "not_found")
    assert snapshot(cli) == before


def test_delete_by_ids_not_idempotent(cli):
    ids = setup_allocs(cli, 2)
    r = cli("allocation", "delete", "--ids", ids[0])
    assert r.json == {"deleted": 1}, r
    r = cli("allocation", "delete", "--ids", ids[0])
    assert_error(r, "not_found")
    assert [a["uuid"] for a in snapshot(cli)] == [ids[1]]


@pytest.mark.parametrize("fmt", ["{a},,{b}", "{a},", ",{a}", ""])
def test_delete_by_ids_empty_member_not_found(cli, fmt):
    ids = setup_allocs(cli, 2)
    before = snapshot(cli)
    r = cli("allocation", "delete", "--ids", fmt.format(a=ids[0], b=ids[1]))
    assert_error(r, "not_found")
    assert snapshot(cli) == before


# ---------- delete flag validation ----------

def test_delete_requires_mode(cli):
    setup_allocs(cli, 1)
    before = snapshot(cli)
    r = cli("allocation", "delete")
    assert_error(r, "validation_error")
    assert snapshot(cli) == before


def test_delete_both_modes_rejected(cli):
    ids = setup_allocs(cli, 2)
    bind_ok(cli, ASG1, {ids[0]: "add"})
    before = snapshot(cli)
    r = cli("allocation", "delete", "--assignment", ASG1, "--ids", ids[1])
    assert_error(r, "validation_error")
    assert snapshot(cli) == before


def test_delete_both_modes_rejected_even_if_ids_missing(cli):
    setup_allocs(cli, 1)
    r = cli("allocation", "delete", "--ids", MISSING, "--assignment", ASG1)
    assert_error(r, "validation_error")


# ---------- spec-form argument order (--data-dir after subcommand) ----------

def _raw(tmp_path, *args, stdin=""):
    proc = subprocess.run(
        [sys.executable, str(FORGE), *args],
        input=stdin, capture_output=True, text=True, timeout=30, cwd=str(tmp_path),
    )
    return R(proc)


def test_bind_and_delete_with_trailing_data_dir(cli, tmp_path):
    ids = setup_allocs(cli, 2)
    dd = str(tmp_path / "data")
    r = _raw(tmp_path, "allocation", "bind", "--data-dir", dd,
             stdin=json.dumps({"assignment_id": ASG1, "allocations": {ids[0]: "add"}}))
    assert r.code == 0, r
    assert r.json == {"status": "accepted"}
    r = _raw(tmp_path, "allocation", "delete", "--assignment", ASG1, "--data-dir", dd)
    assert r.code == 0, r
    assert r.json == {"deleted": 1}
    r = _raw(tmp_path, "allocation", "delete", "--ids", ids[1], "--data-dir", dd)
    assert r.code == 0, r
    assert r.json == {"deleted": 1}
