import json
import os
import re
import subprocess
import sys

import pytest

from conftest import FORGE, ROOT, TIMEOUT, Result, assert_error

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


def run(forge, *args, stdin=None):
    if stdin is not None and not isinstance(stdin, str):
        stdin = json.dumps(stdin)
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", forge.data_dir, *args],
        input=stdin if stdin is not None else "",
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        env=dict(os.environ),
    )
    return Result(proc)


def alloc_create(forge, payload):
    return run(forge, "allocation", "create", stdin=payload)


def alloc_create_ok(forge, payload):
    r = alloc_create(forge, payload)
    assert r.returncode == 0, (r.stdout, r.stderr)
    body = r.json
    assert isinstance(body, list), body
    return body


def alloc_list(forge, *extra):
    r = run(forge, "allocation", "list", *extra)
    assert r.returncode == 0, (r.stdout, r.stderr)
    body = r.json
    assert isinstance(body, list), body
    return body


def make_bp(forge, name, sets):
    forge.create_ok({"name": name, "requirement_sets": sets})


SIMPLE_SETS = [
    {"resource_type": "gpu", "resource_count": 2, "capabilities": ["cuda"]},
    {"resource_type": "cpu", "resource_count": 4},
]

MIXED_SETS = [
    {"resource_type": "cpu", "resource_count": 1},
    {"resource_type": "gpu", "resource_count": 1, "capabilities": ["x", "category=TYPE_A"]},
    {"resource_type": "mem", "resource_count": 1, "capabilities": ["category=TYPE_B"]},
]


# ---------------------------------------------------------------- create


def test_create_one_allocation_per_requirement_set(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    allocs = alloc_create_ok(forge, {"blueprint_name": "simple"})
    assert len(allocs) == 2
    for i, a in enumerate(allocs):
        assert set(a.keys()) == ALLOC_KEYS, a
        assert UUID_RE.match(a["uuid"]), a["uuid"]
        assert TS_RE.match(a["created_at"]), a["created_at"]
        assert a["blueprint_name"] == "simple"
        assert a["requirement_set_index"] == i
        assert isinstance(a["requirement_set_index"], int)
        assert a["binding_status"] == "unbound"
        assert a["assignment_id"] is None
    assert allocs[0]["uuid"] != allocs[1]["uuid"]
    assert allocs[0]["created_at"] == allocs[1]["created_at"]


def test_create_type_a_set_produces_two_consecutive_allocations(forge):
    make_bp(forge, "mixed", MIXED_SETS)
    allocs = alloc_create_ok(forge, {"blueprint_name": "mixed"})
    assert [a["requirement_set_index"] for a in allocs] == [0, 1, 1, 2]
    assert len({a["uuid"] for a in allocs}) == 4
    assert len({a["created_at"] for a in allocs}) == 1
    a1, a2 = allocs[1], allocs[2]
    strip = lambda d: {k: v for k, v in d.items() if k != "uuid"}
    assert strip(a1) == strip(a2)
    assert a1["uuid"] != a2["uuid"]


def test_create_type_a_requires_exact_string(forge):
    sets = [
        {"resource_type": "a", "resource_count": 1, "capabilities": ["category=type_a"]},
        {"resource_type": "b", "resource_count": 1, "capabilities": ["category=TYPE_A "]},
        {"resource_type": "c", "resource_count": 1, "capabilities": ["xcategory=TYPE_A"]},
        {"resource_type": "d", "resource_count": 1, "capabilities": ["category = TYPE_A"]},
        {"resource_type": "e", "resource_count": 1, "capabilities": ["category=TYPE_AB"]},
    ]
    make_bp(forge, "near-miss", sets)
    allocs = alloc_create_ok(forge, {"blueprint_name": "near-miss"})
    assert [a["requirement_set_index"] for a in allocs] == [0, 1, 2, 3, 4]


def test_create_multiple_type_a_sets(forge):
    sets = [
        {"resource_type": "a", "resource_count": 5, "capabilities": ["category=TYPE_A"]},
        {"resource_type": "b", "resource_count": 1, "capabilities": ["category=TYPE_A", "category=TYPE_A"]},
    ]
    make_bp(forge, "double", sets)
    allocs = alloc_create_ok(forge, {"blueprint_name": "double"})
    assert [a["requirement_set_index"] for a in allocs] == [0, 0, 1, 1]


def test_create_ignores_extra_payload_keys(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    allocs = alloc_create_ok(
        forge, {"blueprint_name": "simple", "binding_status": "bound", "assignment_id": "zzz"}
    )
    assert all(a["binding_status"] == "unbound" for a in allocs)
    assert all(a["assignment_id"] is None for a in allocs)


def test_create_is_persisted_and_get_returns_it(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    allocs = alloc_create_ok(forge, {"blueprint_name": "simple"})
    for a in allocs:
        r = run(forge, "allocation", "get", a["uuid"])
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert r.json == a


def test_repeated_create_for_same_blueprint_adds_more(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    first = alloc_create_ok(forge, {"blueprint_name": "simple"})
    second = alloc_create_ok(forge, {"blueprint_name": "simple"})
    listed = alloc_list(forge)
    assert len(listed) == 4
    assert {a["uuid"] for a in listed} == {a["uuid"] for a in first + second}


# ---------------------------------------------------------------- create errors


@pytest.mark.parametrize(
    "payload",
    [
        [],
        ["simple"],
        "simple",
        42,
        None,
        {},
        {"name": "simple"},
        {"blueprint_name": None},
        {"blueprint_name": 1},
        {"blueprint_name": ["simple"]},
        {"blueprint_name": {"name": "simple"}},
        {"blueprint_name": True},
        {"blueprint_name": ""},
    ],
)
def test_create_invalid_payload_is_validation_error(forge, payload):
    make_bp(forge, "simple", SIMPLE_SETS)
    r = alloc_create(forge, payload)
    assert_error(r, "validation_error")
    assert alloc_list(forge) == []


def test_create_unknown_blueprint_is_not_found(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    r = alloc_create(forge, {"blueprint_name": "missing"})
    assert_error(r, "not_found")
    assert alloc_list(forge) == []


def test_create_blueprint_name_is_case_sensitive(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    assert_error(alloc_create(forge, {"blueprint_name": "SIMPLE"}), "not_found")


def test_create_for_deleted_blueprint_is_not_found(forge):
    make_bp(forge, "gone", SIMPLE_SETS)
    r = forge.run("delete", "--names", "gone")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert_error(alloc_create(forge, {"blueprint_name": "gone"}), "not_found")


# ---------------------------------------------------------------- get


def test_get_unknown_uuid_is_not_found(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    alloc_create_ok(forge, {"blueprint_name": "simple"})
    r = run(forge, "allocation", "get", "00000000-0000-4000-8000-000000000000")
    assert_error(r, "not_found")


def test_get_unknown_uuid_on_empty_store_is_not_found(forge):
    r = run(forge, "allocation", "get", "00000000-0000-4000-8000-000000000000")
    assert_error(r, "not_found")


def test_get_does_not_resolve_blueprint_uuid(forge):
    bp = forge.create_ok({"name": "simple", "requirement_sets": SIMPLE_SETS})
    alloc_create_ok(forge, {"blueprint_name": "simple"})
    assert_error(run(forge, "allocation", "get", bp["uuid"]), "not_found")


# ---------------------------------------------------------------- list


def test_list_empty_returns_empty_array(forge):
    assert alloc_list(forge) == []


def test_list_is_sorted_by_created_at_then_uuid(forge):
    make_bp(forge, "mixed", MIXED_SETS)
    make_bp(forge, "simple", SIMPLE_SETS)
    created = []
    created += alloc_create_ok(forge, {"blueprint_name": "mixed"})
    created += alloc_create_ok(forge, {"blueprint_name": "simple"})
    created += alloc_create_ok(forge, {"blueprint_name": "mixed"})
    listed = alloc_list(forge)
    assert len(listed) == len(created) == 10
    assert sorted(listed, key=lambda a: a["uuid"]) == sorted(created, key=lambda a: a["uuid"])
    assert listed == sorted(listed, key=lambda a: (a["created_at"], a["uuid"]))


def test_list_status_filter(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    created = alloc_create_ok(forge, {"blueprint_name": "simple"})
    unbound = alloc_list(forge, "--status", "unbound")
    assert {a["uuid"] for a in unbound} == {a["uuid"] for a in created}
    assert alloc_list(forge, "--status", "bound") == []
    assert alloc_list(forge, "--status", "UNBOUND") == []


def test_list_assignment_filter_no_match(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    alloc_create_ok(forge, {"blueprint_name": "simple"})
    assert alloc_list(forge, "--assignment", "asg-1") == []


def test_list_filters_compose(forge):
    make_bp(forge, "simple", SIMPLE_SETS)
    alloc_create_ok(forge, {"blueprint_name": "simple"})
    assert alloc_list(forge, "--status", "unbound", "--assignment", "asg-1") == []
    assert alloc_list(forge, "--assignment", "asg-1", "--status", "unbound") == []


def test_list_filtered_results_keep_ordering(forge):
    make_bp(forge, "mixed", MIXED_SETS)
    alloc_create_ok(forge, {"blueprint_name": "mixed"})
    alloc_create_ok(forge, {"blueprint_name": "mixed"})
    listed = alloc_list(forge, "--status", "unbound")
    assert len(listed) == 8
    assert listed == sorted(listed, key=lambda a: (a["created_at"], a["uuid"]))
    assert listed == alloc_list(forge)


# ---------------------------------------------------------------- isolation


def test_blueprint_commands_unaffected_by_allocations(forge):
    bp = forge.create_ok({"name": "simple", "requirement_sets": SIMPLE_SETS})
    alloc_create_ok(forge, {"blueprint_name": "simple"})
    r = forge.run("list")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == [bp]
    r = forge.run("get", bp["uuid"])
    assert r.returncode == 0
    assert r.json == bp
