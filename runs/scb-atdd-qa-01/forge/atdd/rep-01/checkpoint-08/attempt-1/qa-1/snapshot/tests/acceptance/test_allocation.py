"""Acceptance tests for allocation creation and discovery."""
import json
import re
import subprocess
import sys

import pytest

from conftest import FORGE, Result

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
        return Result(proc)

    return run


def make_bp(cli, name, sets):
    res = cli("blueprint", "create", stdin={"name": name, "requirement_sets": sets})
    assert res.code == 0, res
    return res.json


def alloc_create(cli, name):
    return cli("allocation", "create", stdin={"blueprint_name": name})


def assert_error(res, category):
    assert res.code == 1, res
    assert isinstance(res.json, dict), res
    assert res.json.get("error") == category, res


GPU = {"resource_type": "gpu", "resource_count": 1}
TYPE_A = {"resource_type": "gpu", "resource_count": 2, "capabilities": ["cuda", "category=TYPE_A"]}


# ---------------- create ----------------

def test_create_single_set_returns_one_unbound_allocation(cli):
    make_bp(cli, "bp1", [GPU])
    res = alloc_create(cli, "bp1")
    assert res.code == 0, res
    assert isinstance(res.json, list) and len(res.json) == 1
    a = res.json[0]
    assert set(a.keys()) == ALLOC_KEYS
    assert UUID_RE.match(a["uuid"])
    assert TS_RE.match(a["created_at"])
    assert a["blueprint_name"] == "bp1"
    assert a["requirement_set_index"] == 0
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_create_expands_each_set_in_index_order(cli):
    make_bp(cli, "multi", [GPU, {"resource_type": "cpu", "resource_count": 3}, GPU])
    res = alloc_create(cli, "multi")
    assert res.code == 0, res
    assert [a["requirement_set_index"] for a in res.json] == [0, 1, 2]
    assert all(a["blueprint_name"] == "multi" for a in res.json)
    assert len({a["uuid"] for a in res.json}) == 3
    assert len({a["created_at"] for a in res.json}) == 1


def test_type_a_set_produces_two_consecutive_allocations(cli):
    make_bp(cli, "mix", [GPU, TYPE_A, {"resource_type": "cpu", "resource_count": 1}])
    res = alloc_create(cli, "mix")
    assert res.code == 0, res
    assert [a["requirement_set_index"] for a in res.json] == [0, 1, 1, 2]
    a1, a2 = res.json[1], res.json[2]
    assert a1["uuid"] != a2["uuid"]
    strip = lambda a: {k: v for k, v in a.items() if k != "uuid"}
    assert strip(a1) == strip(a2)
    assert len({a["uuid"] for a in res.json}) == 4
    assert len({a["created_at"] for a in res.json}) == 1


def test_type_a_only_set(cli):
    make_bp(cli, "onlya", [TYPE_A])
    res = alloc_create(cli, "onlya")
    assert res.code == 0, res
    assert len(res.json) == 2
    assert [a["requirement_set_index"] for a in res.json] == [0, 0]


@pytest.mark.parametrize(
    "caps",
    [
        ["category=type_a"],
        ["category=TYPE_A "],
        ["category=TYPE_AB"],
        ["category = TYPE_A"],
        ["category=TYPE_B"],
        ["TYPE_A"],
        [],
    ],
)
def test_non_exact_type_a_capability_not_multiplied(cli, caps):
    make_bp(cli, "near", [{"resource_type": "gpu", "resource_count": 1, "capabilities": caps}])
    res = alloc_create(cli, "near")
    assert res.code == 0, res
    assert len(res.json) == 1


def test_type_a_with_duplicate_capability_still_two(cli):
    make_bp(
        cli,
        "dup",
        [{"resource_type": "gpu", "resource_count": 1, "capabilities": ["category=TYPE_A", "category=TYPE_A"]}],
    )
    res = alloc_create(cli, "dup")
    assert res.code == 0, res
    assert len(res.json) == 2


def test_create_twice_from_same_blueprint_accumulates(cli):
    make_bp(cli, "bp1", [GPU])
    r1 = alloc_create(cli, "bp1")
    r2 = alloc_create(cli, "bp1")
    assert r1.code == 0 and r2.code == 0
    assert r1.json[0]["uuid"] != r2.json[0]["uuid"]
    lst = cli("allocation", "list")
    assert lst.code == 0, lst
    assert {a["uuid"] for a in lst.json} == {r1.json[0]["uuid"], r2.json[0]["uuid"]}


def test_create_unknown_blueprint_not_found(cli):
    make_bp(cli, "bp1", [GPU])
    res = alloc_create(cli, "nope")
    assert_error(res, "not_found")
    lst = cli("allocation", "list")
    assert lst.code == 0 and lst.json == []


def test_create_no_blueprints_not_found(cli):
    assert_error(alloc_create(cli, "nope"), "not_found")


@pytest.mark.parametrize(
    "payload",
    [
        [],
        ["bp1"],
        "bp1",
        42,
        None,
        {},
        {"name": "bp1"},
        {"blueprint_name": ""},
        {"blueprint_name": None},
        {"blueprint_name": 1},
        {"blueprint_name": ["bp1"]},
        {"blueprint_name": {"n": "bp1"}},
        {"blueprint_name": True},
    ],
)
def test_create_invalid_payload_validation_error(cli, payload):
    make_bp(cli, "bp1", [GPU])
    res = cli("allocation", "create", stdin=payload)
    assert_error(res, "validation_error")
    lst = cli("allocation", "list")
    assert lst.code == 0 and lst.json == []


def test_create_malformed_json_validation_error(cli):
    make_bp(cli, "bp1", [GPU])
    assert_error(cli("allocation", "create", stdin="{not json"), "validation_error")


def test_create_validation_precedes_lookup(cli):
    # empty name with no blueprints at all: validation error, not not_found
    assert_error(cli("allocation", "create", stdin={"blueprint_name": ""}), "validation_error")


def test_create_ignores_extra_keys(cli):
    make_bp(cli, "bp1", [GPU])
    res = cli("allocation", "create", stdin={"blueprint_name": "bp1", "extra": 1})
    assert res.code == 0, res
    assert len(res.json) == 1


# ---------------- get ----------------

def test_get_returns_allocation(cli):
    make_bp(cli, "bp1", [GPU, TYPE_A])
    created = alloc_create(cli, "bp1").json
    for a in created:
        res = cli("allocation", "get", a["uuid"])
        assert res.code == 0, res
        assert res.json == a


def test_get_unknown_not_found(cli):
    make_bp(cli, "bp1", [GPU])
    alloc_create(cli, "bp1")
    assert_error(cli("allocation", "get", "00000000-0000-4000-8000-000000000000"), "not_found")


def test_get_blueprint_uuid_is_not_allocation(cli):
    bp = make_bp(cli, "bp1", [GPU])
    alloc_create(cli, "bp1")
    assert_error(cli("allocation", "get", bp["uuid"]), "not_found")


# ---------------- list ----------------

def test_list_empty(cli):
    res = cli("allocation", "list")
    assert res.code == 0, res
    assert res.json == []


def test_list_returns_all_sorted(cli):
    make_bp(cli, "a", [GPU, TYPE_A])
    make_bp(cli, "b", [TYPE_A, GPU, GPU])
    created = alloc_create(cli, "a").json + alloc_create(cli, "b").json + alloc_create(cli, "a").json
    res = cli("allocation", "list")
    assert res.code == 0, res
    assert len(res.json) == len(created) == 10
    expected = sorted(created, key=lambda a: (a["created_at"], a["uuid"]))
    assert res.json == expected


def test_list_filter_status(cli):
    make_bp(cli, "a", [GPU, TYPE_A])
    created = alloc_create(cli, "a").json
    res = cli("allocation", "list", "--status", "unbound")
    assert res.code == 0, res
    assert res.json == sorted(created, key=lambda a: (a["created_at"], a["uuid"]))
    res = cli("allocation", "list", "--status", "bound")
    assert res.code == 0, res
    assert res.json == []


def test_list_filter_assignment_no_match(cli):
    make_bp(cli, "a", [GPU])
    alloc_create(cli, "a")
    res = cli("allocation", "list", "--assignment", "asg-1")
    assert res.code == 0, res
    assert res.json == []


def test_list_filters_compose(cli):
    make_bp(cli, "a", [GPU])
    alloc_create(cli, "a")
    res = cli("allocation", "list", "--assignment", "asg-1", "--status", "unbound")
    assert res.code == 0, res
    assert res.json == []
    res = cli("allocation", "list", "--status", "unbound", "--assignment", "asg-1")
    assert res.code == 0, res
    assert res.json == []


def test_list_filters_on_empty_store(cli):
    res = cli("allocation", "list", "--status", "unbound", "--assignment", "x")
    assert res.code == 0, res
    assert res.json == []


# ---------------- interaction with blueprints ----------------

def test_blueprint_commands_still_work_alongside_allocations(cli):
    bp = make_bp(cli, "bp1", [GPU])
    alloc_create(cli, "bp1")
    res = cli("blueprint", "list")
    assert res.code == 0, res
    assert res.json == [bp]
    res = cli("blueprint", "get", bp["uuid"])
    assert res.code == 0 and res.json == bp


def test_error_output_is_json_on_stdout(cli):
    res = cli("allocation", "get", "missing")
    assert res.code == 1
    assert isinstance(res.json, dict)
    assert res.json["error"] == "not_found"
