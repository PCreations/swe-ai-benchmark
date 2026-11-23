"""Acceptance tests for revision negotiation, response envelope and feature gating."""
import json
import os
import subprocess
import sys

import pytest

from conftest import FORGE, ROOT, TIMEOUT, Result, assert_error, detail_text

MISSING_UUID = "00000000-0000-4000-8000-000000000000"
IMG = "11111111-2222-4333-8444-555555555555"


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


def ok(result):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    body = result.raw
    assert isinstance(body, dict), body
    return body


def make_bp(forge, name="bp-1", sets=None):
    sets = sets or [{"resource_type": "gpu", "resource_count": 1}]
    body = ok(run(forge, "blueprint", "create", stdin={"name": name, "requirement_sets": sets}))
    return body


def make_allocs(forge, name="bp-alloc"):
    make_bp(forge, name, [
        {"resource_type": "gpu", "resource_count": 1},
        {"resource_type": "mem", "resource_count": 1},
    ])
    body = ok(run(forge, "allocation", "create", stdin={"blueprint_name": name}))
    return [a["uuid"] for a in body["allocations"]]


def make_unit(forge, host="h1", caps=None):
    payload = {"category": "gpu", "manufacturer": "acme", "host": host, "capacity": 4}
    if caps is not None:
        payload["capabilities"] = caps
    return ok(run(forge, "unit", "create", stdin=payload))


# ------------------------------------------------------------------ version


def test_version_reports_range_exactly(forge):
    r = run(forge, "version")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.raw == {"max_revision": "1.2", "min_revision": "1.0"}


@pytest.mark.parametrize("rev", ["1.0", "1.1", "latest"])
def test_version_never_includes_revision_field(forge, rev):
    r = run(forge, "version", "--revision", rev)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.raw == {"max_revision": "1.2", "min_revision": "1.0"}


# ------------------------------------------------------------------ negotiation


def test_default_revision_is_1_0(forge):
    body = ok(run(forge, "blueprint", "list"))
    assert body == {"revision": "1.0", "blueprints": []}


@pytest.mark.parametrize("rev,expected", [
    ("1.0", "1.0"),
    ("1.1", "1.1"),
    ("1.2", "1.2"),
    ("latest", "1.2"),
    ("01.002", "1.2"),
    ("001.0", "1.0"),
    ("1.01", "1.1"),
    ("1.00", "1.0"),
])
def test_revision_negotiated_and_normalized(forge, rev, expected):
    body = ok(run(forge, "blueprint", "list", "--revision", rev))
    assert body == {"revision": expected, "blueprints": []}


def test_revision_flag_before_resource(forge):
    body = ok(run(forge, "--revision", "1.1", "blueprint", "list"))
    assert body == {"revision": "1.1", "blueprints": []}


@pytest.mark.parametrize("rev", [
    "abc", "1", "1.", ".1", "1.0.0", "1.x", "x.1", "-1.0", "1.-1", "", "1,2", "v1.2",
])
def test_unparseable_revision_is_parse_error(forge, rev):
    r = run(forge, "blueprint", "list", "--revision", rev)
    body = assert_error(r, "parse_error")
    assert body["revision"] == "1.0"


def test_revision_flag_without_value_is_parse_error(forge):
    r = run(forge, "blueprint", "list", "--revision")
    body = assert_error(r, "parse_error")
    assert body["revision"] == "1.0"


@pytest.mark.parametrize("rev", ["1.3", "2.0", "0.9", "0.0", "1.10", "0.2", "3.1"])
def test_out_of_range_revision_is_unsupported(forge, rev):
    r = run(forge, "blueprint", "list", "--revision", rev)
    body = assert_error(r, "unsupported_revision")
    assert body["revision"] == "1.0"


def test_invalid_revision_does_not_mutate(forge):
    r = run(forge, "blueprint", "create", "--revision", "9.9",
            stdin={"name": "nope", "requirement_sets": [{"resource_type": "a", "resource_count": 1}]})
    assert_error(r, "unsupported_revision")
    r = run(forge, "blueprint", "create", "--revision", "bad",
            stdin={"name": "nope", "requirement_sets": [{"resource_type": "a", "resource_count": 1}]})
    assert_error(r, "parse_error")
    assert ok(run(forge, "blueprint", "list"))["blueprints"] == []


# ------------------------------------------------------------------ envelope


def test_single_resource_includes_revision(forge):
    bp = make_bp(forge)
    assert bp["revision"] == "1.0"
    assert bp["name"] == "bp-1"
    got = ok(run(forge, "blueprint", "get", bp["uuid"], "--revision", "1.1"))
    assert got["revision"] == "1.1"
    assert {k: v for k, v in got.items() if k != "revision"} == \
        {k: v for k, v in bp.items() if k != "revision"}


def test_blueprint_list_envelope(forge):
    bp = make_bp(forge)
    body = ok(run(forge, "blueprint", "list", "--revision", "latest"))
    assert set(body) == {"revision", "blueprints"}
    assert body["revision"] == "1.2"
    assert [b["uuid"] for b in body["blueprints"]] == [bp["uuid"]]
    assert "revision" not in body["blueprints"][0]


def test_action_responses_include_revision(forge):
    bp = make_bp(forge)
    body = ok(run(forge, "blueprint", "delete", bp["uuid"], "--revision", "1.1"))
    assert body == {"deleted": 1, "revision": "1.1"}


def test_error_responses_include_negotiated_revision(forge):
    r = run(forge, "blueprint", "get", MISSING_UUID, "--revision", "1.2")
    body = assert_error(r, "not_found")
    assert body["revision"] == "1.2"
    r = run(forge, "blueprint", "get", MISSING_UUID)
    body = assert_error(r, "not_found")
    assert body["revision"] == "1.0"
    r = run(forge, "blueprint", "create", "--revision", "1.1", stdin="{bad")
    body = assert_error(r, "validation_error")
    assert body["revision"] == "1.1"


def test_allocation_create_and_list_envelope(forge):
    make_bp(forge, "bp-a")
    created = ok(run(forge, "allocation", "create", "--revision", "1.0",
                     stdin={"blueprint_name": "bp-a"}))
    assert set(created) == {"revision", "allocations"}
    assert created["revision"] == "1.0"
    assert len(created["allocations"]) == 1
    listed = ok(run(forge, "allocation", "list"))
    assert set(listed) == {"revision", "allocations"}
    assert [a["uuid"] for a in listed["allocations"]] == [created["allocations"][0]["uuid"]]


def test_allocation_bind_and_delete_include_revision(forge):
    ids = make_allocs(forge)
    body = ok(run(forge, "allocation", "bind", "--revision", "1.1",
                  stdin={"assignment_id": "asg", "allocations": {ids[0]: "add"}}))
    assert body == {"status": "accepted", "revision": "1.1"}
    body = ok(run(forge, "allocation", "delete", "--ids", ids[1], "--revision", "1.2"))
    assert body == {"deleted": 1, "revision": "1.2"}


def test_unit_responses_envelope(forge):
    u = make_unit(forge, caps=["b", "a"])
    assert u["revision"] == "1.0"
    listed = ok(run(forge, "unit", "list", "--revision", "1.2"))
    assert set(listed) == {"revision", "units"}
    assert listed["revision"] == "1.2"
    assert [x["uuid"] for x in listed["units"]] == [u["uuid"]]
    got = ok(run(forge, "unit", "get", u["uuid"], "--revision", "1.1"))
    assert got["revision"] == "1.1" and got["uuid"] == u["uuid"]
    deact = ok(run(forge, "unit", "deactivate", u["uuid"], "--revision", "1.2"))
    assert deact["revision"] == "1.2" and deact["status"] == "inactive"


def test_ledger_capabilities_envelope(forge):
    make_unit(forge, caps=["zeta", "alpha"])
    body = ok(run(forge, "ledger", "capabilities", "--revision", "1.1"))
    assert body == {"revision": "1.1", "capabilities": ["alpha", "zeta"]}
    empty_dir_body = ok(run(forge, "ledger", "capabilities"))
    assert empty_dir_body["revision"] == "1.0"


def test_module_and_tag_envelopes(forge):
    u = make_unit(forge)
    m = ok(run(forge, "module", "create", "--revision", "1.1",
               stdin={"unit_uuid": u["uuid"], "component_type": "pcie", "firmware_image": IMG}))
    assert m["revision"] == "1.1"
    modules = ok(run(forge, "module", "list", "--revision", "1.2"))
    assert set(modules) == {"revision", "modules"}
    assert [x["uuid"] for x in modules["modules"]] == [m["uuid"]]
    t = ok(run(forge, "tag", "create", stdin={"module_uuid": m["uuid"], "key": "k", "value": "v"}))
    assert t["revision"] == "1.0"
    tags = ok(run(forge, "tag", "list", "--revision", "latest"))
    assert set(tags) == {"revision", "tags"}
    assert tags["revision"] == "1.2"
    assert [x["uuid"] for x in tags["tags"]] == [t["uuid"]]
    deleted = ok(run(forge, "tag", "delete", t["uuid"], "--revision", "1.1"))
    assert deleted == {"deleted": 1, "revision": "1.1"}


# ------------------------------------------------------------------ blueprint get by name


@pytest.mark.parametrize("rev", [None, "1.0", "1.1"])
def test_get_by_name_requires_1_2(forge, rev):
    make_bp(forge, "named")
    args = ["blueprint", "get", "named"] + (["--revision", rev] if rev else [])
    body = assert_error(run(forge, *args), "revision_too_low")
    assert "blueprint get-by-name" in detail_text(body)
    assert body["revision"] == (rev or "1.0")


@pytest.mark.parametrize("rev", ["1.2", "latest", "01.02"])
def test_get_by_name_at_1_2(forge, rev):
    make_bp(forge, "other")
    bp = make_bp(forge, "named")
    got = ok(run(forge, "blueprint", "get", "named", "--revision", rev))
    assert got["revision"] == "1.2"
    assert got["uuid"] == bp["uuid"]
    assert got["name"] == "named"
    assert got["requirement_sets"] == bp["requirement_sets"]


def test_get_by_name_not_found_at_1_2(forge):
    make_bp(forge, "named")
    body = assert_error(run(forge, "blueprint", "get", "missing", "--revision", "1.2"),
                        "not_found")
    assert body["revision"] == "1.2"


def test_get_by_name_missing_at_low_revision_is_too_low(forge):
    body = assert_error(run(forge, "blueprint", "get", "missing", "--revision", "1.1"),
                        "revision_too_low")
    assert "blueprint get-by-name" in detail_text(body)


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_get_by_uuid_works_at_every_revision(forge, rev):
    bp = make_bp(forge)
    got = ok(run(forge, "blueprint", "get", bp["uuid"], "--revision", rev))
    assert got["uuid"] == bp["uuid"]
    assert got["revision"] == rev


@pytest.mark.parametrize("rev", ["1.0", "1.2"])
def test_get_missing_uuid_not_found_at_every_revision(forge, rev):
    body = assert_error(run(forge, "blueprint", "get", MISSING_UUID, "--revision", rev),
                        "not_found")
    assert body["revision"] == rev


def test_uppercase_uuid_is_treated_as_name(forge):
    bp = make_bp(forge)
    upper = bp["uuid"].upper()
    body = assert_error(run(forge, "blueprint", "get", upper), "revision_too_low")
    assert "blueprint get-by-name" in detail_text(body)
    assert_error(run(forge, "blueprint", "get", upper, "--revision", "1.2"), "not_found")


def test_get_by_name_that_looks_like_uuid_is_uuid_lookup(forge):
    # A blueprint whose *name* is in UUID format is looked up by uuid, not name.
    make_bp(forge, MISSING_UUID)
    body = assert_error(run(forge, "blueprint", "get", MISSING_UUID, "--revision", "1.2"),
                        "not_found")
    assert body["revision"] == "1.2"


# ------------------------------------------------------------------ tenant_id in bind


def test_tenant_id_hidden_below_1_1(forge):
    ids = make_allocs(forge)
    got = ok(run(forge, "allocation", "get", ids[0]))
    assert "tenant_id" not in got
    listed = ok(run(forge, "allocation", "list", "--revision", "1.0"))
    assert all("tenant_id" not in a for a in listed["allocations"])


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_tenant_id_null_when_unset_at_1_1_plus(forge, rev):
    ids = make_allocs(forge)
    got = ok(run(forge, "allocation", "get", ids[0], "--revision", rev))
    assert "tenant_id" in got and got["tenant_id"] is None
    listed = ok(run(forge, "allocation", "list", "--revision", rev))
    assert len(listed["allocations"]) == 2
    assert all("tenant_id" in a and a["tenant_id"] is None for a in listed["allocations"])


@pytest.mark.parametrize("rev", [None, "1.0"])
def test_tenant_id_in_bind_below_1_1_rejected(forge, rev):
    ids = make_allocs(forge)
    args = ["allocation", "bind"] + (["--revision", rev] if rev else [])
    r = run(forge, *args, stdin={"assignment_id": "asg", "tenant_id": "t-1",
                                 "allocations": {ids[0]: "add"}})
    body = assert_error(r, "revision_too_low")
    assert "tenant_id in allocation bind" in detail_text(body)
    assert body["revision"] == "1.0"
    # nothing bound
    got = ok(run(forge, "allocation", "get", ids[0], "--revision", "1.1"))
    assert got["binding_status"] == "unbound"
    assert got["assignment_id"] is None
    assert got["tenant_id"] is None


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_tenant_id_stored_and_visible(forge, rev):
    ids = make_allocs(forge)
    body = ok(run(forge, "allocation", "bind", "--revision", rev,
                  stdin={"assignment_id": "asg", "tenant_id": "t-1",
                         "allocations": {ids[0]: "add"}}))
    assert body == {"status": "accepted", "revision": rev}
    got = ok(run(forge, "allocation", "get", ids[0], "--revision", rev))
    assert got["tenant_id"] == "t-1"
    assert got["binding_status"] == "bound"
    assert got["assignment_id"] == "asg"
    other = ok(run(forge, "allocation", "get", ids[1], "--revision", rev))
    assert other["tenant_id"] is None
    listed = ok(run(forge, "allocation", "list", "--revision", "latest"))
    by_id = {a["uuid"]: a for a in listed["allocations"]}
    assert by_id[ids[0]]["tenant_id"] == "t-1"
    assert by_id[ids[1]]["tenant_id"] is None


def test_tenant_id_stored_but_hidden_at_1_0(forge):
    ids = make_allocs(forge)
    ok(run(forge, "allocation", "bind", "--revision", "1.1",
           stdin={"assignment_id": "asg", "tenant_id": "t-9", "allocations": {ids[0]: "add"}}))
    got = ok(run(forge, "allocation", "get", ids[0], "--revision", "1.0"))
    assert "tenant_id" not in got
    assert got["binding_status"] == "bound"
    listed = ok(run(forge, "allocation", "list", "--status", "bound"))
    assert len(listed["allocations"]) == 1
    assert "tenant_id" not in listed["allocations"][0]
    again = ok(run(forge, "allocation", "get", ids[0], "--revision", "1.2"))
    assert again["tenant_id"] == "t-9"


def test_bind_without_tenant_id_at_1_1_leaves_null(forge):
    ids = make_allocs(forge)
    ok(run(forge, "allocation", "bind", "--revision", "1.1",
           stdin={"assignment_id": "asg", "allocations": {ids[0]: "add"}}))
    got = ok(run(forge, "allocation", "get", ids[0], "--revision", "1.1"))
    assert got["binding_status"] == "bound"
    assert got["tenant_id"] is None


def test_bind_without_tenant_id_at_1_0_still_works(forge):
    ids = make_allocs(forge)
    body = ok(run(forge, "allocation", "bind",
                  stdin={"assignment_id": "asg", "allocations": {ids[0]: "add"}}))
    assert body == {"status": "accepted", "revision": "1.0"}
