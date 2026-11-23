"""Acceptance tests for revision negotiation, response envelope and feature gating."""
import json
import subprocess
import sys

import pytest

from conftest import FORGE, Result

MISSING_UUID = "00000000-0000-4000-8000-000000000000"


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


def ok(res):
    assert res.code == 0, res
    assert isinstance(res.raw, dict), res
    return res.raw


def assert_error(res, category, revision):
    assert res.code == 1, res
    assert isinstance(res.raw, dict), res
    assert res.raw.get("error") == category, res
    assert res.raw.get("revision") == revision, res


def make_bp(cli, name, caps=None):
    rs = {"resource_type": "gpu", "resource_count": 1}
    if caps is not None:
        rs["capabilities"] = caps
    return ok(cli("blueprint", "create", stdin={"name": name, "requirement_sets": [rs]}))


def make_alloc(cli, bp_name):
    make_bp(cli, bp_name)
    body = ok(cli("allocation", "create", stdin={"blueprint_name": bp_name}))
    return body["allocations"][0]["uuid"]


# ---------------------------------------------------------------- version discovery

def test_version_returns_supported_range(cli):
    res = cli("version")
    assert res.code == 0, res
    assert res.raw == {"max_revision": "1.2", "min_revision": "1.0"}


def test_version_has_no_revision_field_even_with_flag(cli):
    res = cli("version", "--revision", "latest")
    assert res.code == 0, res
    assert res.raw == {"max_revision": "1.2", "min_revision": "1.0"}


# ---------------------------------------------------------------- negotiation

def test_default_revision_is_1_0(cli):
    assert ok(cli("blueprint", "list")) == {"revision": "1.0", "blueprints": []}


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1.0", "1.0"),
        ("1.1", "1.1"),
        ("1.2", "1.2"),
        ("latest", "1.2"),
        ("01.002", "1.2"),
        ("1.00", "1.0"),
        ("001.1", "1.1"),
    ],
)
def test_revision_negotiated_and_normalized(cli, value, expected):
    assert ok(cli("blueprint", "list", "--revision", value)) == {
        "revision": expected,
        "blueprints": [],
    }


@pytest.mark.parametrize(
    "value",
    ["abc", "1", "1.", ".1", "-1.0", "1.-1", "1.2.3", "1.x", "x.1", "", "one.two", "1,2"],
)
def test_unparseable_revision_is_parse_error(cli, value):
    res = cli("blueprint", "list", "--revision", value)
    assert_error(res, "parse_error", "1.0")


@pytest.mark.parametrize("value", ["2.0", "1.3", "0.9", "0.0", "1.10", "3.1", "01.003"])
def test_out_of_range_revision_is_unsupported(cli, value):
    res = cli("blueprint", "list", "--revision", value)
    assert_error(res, "unsupported_revision", "1.0")


def test_revision_flag_without_value_is_parse_error(cli):
    res = cli("blueprint", "list", "--revision")
    assert_error(res, "parse_error", "1.0")


def test_unsupported_revision_does_not_mutate(cli):
    res = cli(
        "blueprint", "create", "--revision", "9.9",
        stdin={"name": "a", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
    )
    assert_error(res, "unsupported_revision", "1.0")
    assert ok(cli("blueprint", "list"))["blueprints"] == []


# ---------------------------------------------------------------- envelope

def test_single_resource_includes_revision(cli):
    bp = make_bp(cli, "a")
    assert bp["revision"] == "1.0"
    assert bp["name"] == "a"
    got = ok(cli("blueprint", "get", bp["uuid"], "--revision", "1.1"))
    assert got["revision"] == "1.1"
    assert got["uuid"] == bp["uuid"]


def test_blueprint_list_envelope(cli):
    bp = make_bp(cli, "a")
    body = ok(cli("blueprint", "list", "--revision", "1.2"))
    assert set(body) == {"revision", "blueprints"}
    assert body["revision"] == "1.2"
    assert [b["uuid"] for b in body["blueprints"]] == [bp["uuid"]]


def test_allocation_create_and_list_envelope(cli):
    make_bp(cli, "a")
    created = ok(cli("allocation", "create", "--revision", "1.1", stdin={"blueprint_name": "a"}))
    assert set(created) == {"revision", "allocations"}
    assert created["revision"] == "1.1"
    assert len(created["allocations"]) == 1
    listed = ok(cli("allocation", "list"))
    assert set(listed) == {"revision", "allocations"}
    assert listed["revision"] == "1.0"
    assert [a["uuid"] for a in listed["allocations"]] == [created["allocations"][0]["uuid"]]


def test_unit_module_tag_ledger_list_envelopes(cli):
    unit = ok(cli("unit", "create", stdin={
        "category": "gpu", "manufacturer": "acme", "host": "h1",
        "capacity": 4, "capabilities": ["cuda"],
    }))
    assert unit["revision"] == "1.0"
    module = ok(cli("module", "create", stdin={"unit_uuid": unit["uuid"], "component_type": "nic"}))
    assert module["revision"] == "1.0"
    tag = ok(cli("tag", "create", stdin={"module_uuid": module["uuid"], "key": "k", "value": "v"}))
    assert tag["revision"] == "1.0"

    units = ok(cli("unit", "list", "--revision", "1.2"))
    assert set(units) == {"revision", "units"} and units["revision"] == "1.2"
    assert [u["uuid"] for u in units["units"]] == [unit["uuid"]]

    modules = ok(cli("module", "list", "--revision", "1.2"))
    assert set(modules) == {"revision", "modules"} and modules["revision"] == "1.2"
    assert [m["uuid"] for m in modules["modules"]] == [module["uuid"]]

    tags = ok(cli("tag", "list", "--revision", "1.2"))
    assert set(tags) == {"revision", "tags"} and tags["revision"] == "1.2"
    assert [t["uuid"] for t in tags["tags"]] == [tag["uuid"]]

    caps = ok(cli("ledger", "capabilities", "--revision", "1.2"))
    assert caps == {"revision": "1.2", "capabilities": ["cuda"]}


def test_empty_collections_use_envelope(cli):
    for resource, key in [
        ("blueprint", "blueprints"), ("allocation", "allocations"), ("unit", "units"),
        ("module", "modules"), ("tag", "tags"),
    ]:
        assert ok(cli(resource, "list")) == {"revision": "1.0", key: []}
    assert ok(cli("ledger", "capabilities")) == {"revision": "1.0", "capabilities": []}


def test_action_responses_include_revision(cli):
    bp = make_bp(cli, "a")
    assert ok(cli("blueprint", "delete", bp["uuid"], "--revision", "1.2")) == {
        "deleted": 1, "revision": "1.2",
    }
    uid = make_alloc(cli, "b")
    assert ok(cli("allocation", "bind", "--revision", "1.1", stdin={
        "assignment_id": "as-1", "allocations": {uid: "add"},
    })) == {"status": "accepted", "revision": "1.1"}


def test_regular_errors_include_negotiated_revision(cli):
    res = cli("blueprint", "get", MISSING_UUID, "--revision", "1.1")
    assert_error(res, "not_found", "1.1")
    res = cli("unit", "get", MISSING_UUID)
    assert_error(res, "not_found", "1.0")
    res = cli("blueprint", "create", "--revision", "latest", stdin={"name": ""})
    assert_error(res, "validation_error", "1.2")


# ---------------------------------------------------------------- blueprint get by name

def test_get_by_name_at_1_2(cli):
    bp = make_bp(cli, "alpha")
    make_bp(cli, "beta")
    got = ok(cli("blueprint", "get", "alpha", "--revision", "1.2"))
    assert got["revision"] == "1.2"
    assert got["uuid"] == bp["uuid"]
    assert got["name"] == "alpha"
    assert got["requirement_sets"] == bp["requirement_sets"]


def test_get_by_name_latest(cli):
    bp = make_bp(cli, "alpha")
    got = ok(cli("blueprint", "get", "alpha", "--revision", "latest"))
    assert got["uuid"] == bp["uuid"] and got["revision"] == "1.2"


def test_get_by_name_missing_at_1_2_is_not_found(cli):
    make_bp(cli, "alpha")
    assert_error(cli("blueprint", "get", "nope", "--revision", "1.2"), "not_found", "1.2")


@pytest.mark.parametrize("rev,expected", [(None, "1.0"), ("1.0", "1.0"), ("1.1", "1.1")])
def test_get_by_name_below_1_2_is_revision_too_low(cli, rev, expected):
    make_bp(cli, "alpha")
    args = ["blueprint", "get", "alpha"] + (["--revision", rev] if rev else [])
    res = cli(*args)
    assert_error(res, "revision_too_low", expected)
    assert "blueprint get-by-name" in json.dumps(res.raw.get("detail"))


def test_get_by_name_below_1_2_too_low_even_if_name_missing(cli):
    res = cli("blueprint", "get", "nope", "--revision", "1.1")
    assert_error(res, "revision_too_low", "1.1")


def test_uppercase_uuid_is_treated_as_name(cli):
    bp = make_bp(cli, "alpha")
    res = cli("blueprint", "get", bp["uuid"].upper(), "--revision", "1.0")
    assert_error(res, "revision_too_low", "1.0")


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_get_by_uuid_works_at_any_revision(cli, rev):
    bp = make_bp(cli, "alpha")
    got = ok(cli("blueprint", "get", bp["uuid"], "--revision", rev))
    assert got["uuid"] == bp["uuid"] and got["revision"] == rev


def test_get_missing_uuid_at_1_0_is_not_found(cli):
    assert_error(cli("blueprint", "get", MISSING_UUID), "not_found", "1.0")


# ---------------------------------------------------------------- tenant_id in bind

@pytest.mark.parametrize("rev", [None, "1.0"])
def test_tenant_id_below_1_1_is_revision_too_low(cli, rev):
    uid = make_alloc(cli, "a")
    args = ["allocation", "bind"] + (["--revision", rev] if rev else [])
    res = cli(*args, stdin={
        "assignment_id": "as-1", "allocations": {uid: "add"}, "tenant_id": "t-1",
    })
    assert_error(res, "revision_too_low", "1.0")
    assert "tenant_id in allocation bind" in json.dumps(res.raw.get("detail"))
    a = ok(cli("allocation", "get", uid))
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_tenant_id_stored_and_visible(cli, rev):
    uid = make_alloc(cli, "a")
    res = cli("allocation", "bind", "--revision", rev, stdin={
        "assignment_id": "as-1", "allocations": {uid: "add"}, "tenant_id": "t-1",
    })
    assert ok(res) == {"status": "accepted", "revision": rev}
    got = ok(cli("allocation", "get", uid, "--revision", rev))
    assert got["tenant_id"] == "t-1"
    assert got["binding_status"] == "bound" and got["assignment_id"] == "as-1"
    listed = ok(cli("allocation", "list", "--revision", rev))
    assert [a["tenant_id"] for a in listed["allocations"]] == ["t-1"]


def test_tenant_id_applied_to_each_affected_allocation(cli):
    make_bp(cli, "a", caps=["category=TYPE_A"])
    created = ok(cli("allocation", "create", stdin={"blueprint_name": "a"}))["allocations"]
    assert len(created) == 2
    ids = [a["uuid"] for a in created]
    ok(cli("allocation", "bind", "--revision", "1.1", stdin={
        "assignment_id": "as-1", "allocations": {i: "add" for i in ids}, "tenant_id": "t-9",
    }))
    listed = ok(cli("allocation", "list", "--revision", "1.1"))["allocations"]
    assert sorted(a["tenant_id"] for a in listed) == ["t-9", "t-9"]


def test_tenant_id_hidden_below_1_1(cli):
    uid = make_alloc(cli, "a")
    ok(cli("allocation", "bind", "--revision", "1.2", stdin={
        "assignment_id": "as-1", "allocations": {uid: "add"}, "tenant_id": "t-1",
    }))
    got = ok(cli("allocation", "get", uid))
    assert "tenant_id" not in got
    assert got["revision"] == "1.0"
    listed = ok(cli("allocation", "list", "--revision", "1.0"))
    assert all("tenant_id" not in a for a in listed["allocations"])


def test_tenant_id_null_when_unset(cli):
    uid = make_alloc(cli, "a")
    got = ok(cli("allocation", "get", uid, "--revision", "1.1"))
    assert "tenant_id" in got and got["tenant_id"] is None
    listed = ok(cli("allocation", "list", "--revision", "1.2"))
    assert [a["tenant_id"] for a in listed["allocations"]] == [None]


def test_bind_without_tenant_id_at_1_0_still_works(cli):
    uid = make_alloc(cli, "a")
    res = cli("allocation", "bind", stdin={"assignment_id": "as-1", "allocations": {uid: "add"}})
    assert ok(res) == {"status": "accepted", "revision": "1.0"}
