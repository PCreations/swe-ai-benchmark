"""Acceptance tests for revision negotiation and feature gating."""
import pytest

from conftest import simple_bp

MISSING_UUID = "00000000-0000-4000-8000-000000000000"
ASG1 = "11111111-1111-4111-8111-111111111111"


def raw_ok(r):
    assert r.returncode == 0, r
    assert isinstance(r.raw, dict), r
    return r.raw


def raw_error(r, category, revision=None):
    assert r.returncode == 1, r
    assert isinstance(r.raw, dict), r
    assert r.raw.get("error") == category, r
    assert "detail" in r.raw, r
    if revision is not None:
        assert r.raw.get("revision") == revision, r
    return r.raw


def make_bp(forge, name="bp", sets=1):
    payload = {
        "name": name,
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 1} for _ in range(sets)
        ],
    }
    return raw_ok(forge.blueprint("create", stdin=payload))


def make_allocs(forge, name="bp", sets=2, *rev):
    make_bp(forge, name, sets)
    out = raw_ok(forge.run("allocation", "create", *rev, stdin={"blueprint_name": name}))
    return out["allocations"]


def make_unit(forge, host="h1", **extra):
    p = {"category": "gpu", "manufacturer": "acme", "host": host, "capacity": 4}
    p.update(extra)
    return raw_ok(forge.run("unit", "create", stdin=p))


# ---------------------------------------------------------------- version

def test_version_reports_range(forge):
    r = forge.run("version")
    assert r.returncode == 0, r
    assert r.raw == {"max_revision": "1.2", "min_revision": "1.0"}, r


def test_version_with_revision_flag_has_no_revision_field(forge):
    r = forge.run("version", "--revision", "1.2")
    assert r.returncode == 0, r
    assert r.raw == {"max_revision": "1.2", "min_revision": "1.0"}, r


# ---------------------------------------------------------------- negotiation

def test_default_revision_is_1_0(forge):
    out = raw_ok(forge.blueprint("create", stdin=simple_bp("a")))
    assert out["revision"] == "1.0"
    assert out["name"] == "a"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1.0", "1.0"),
        ("1.1", "1.1"),
        ("1.2", "1.2"),
        ("latest", "1.2"),
        ("01.002", "1.2"),
        ("001.0", "1.0"),
        ("1.01", "1.1"),
    ],
)
def test_revision_negotiated_and_normalized(forge, value, expected):
    out = raw_ok(forge.blueprint("list", "--revision", value))
    assert out == {"revision": expected, "blueprints": []}


@pytest.mark.parametrize(
    "value",
    ["abc", "1", "1.", ".1", "-1.0", "1.-1", "1.2.3", "", "1.x", "x.1", "1,2", " 1.2", "v1.2"],
)
def test_revision_parse_error(forge, value):
    raw_error(forge.blueprint("list", "--revision", value), "parse_error", "1.0")


def test_revision_flag_without_value_is_parse_error(forge):
    raw_error(forge.blueprint("list", "--revision"), "parse_error", "1.0")


@pytest.mark.parametrize("value", ["1.3", "2.0", "0.9", "0.0", "1.10", "99.99"])
def test_revision_unsupported(forge, value):
    raw_error(forge.blueprint("list", "--revision", value), "unsupported_revision", "1.0")


def test_revision_error_has_no_side_effects(forge):
    raw_error(
        forge.blueprint("create", "--revision", "9.9", stdin=simple_bp("a")),
        "unsupported_revision",
    )
    assert raw_ok(forge.blueprint("list"))["blueprints"] == []


# ---------------------------------------------------------------- envelope

def test_error_responses_include_revision(forge):
    raw_error(forge.blueprint("get", MISSING_UUID), "not_found", "1.0")
    raw_error(forge.blueprint("get", MISSING_UUID, "--revision", "1.1"), "not_found", "1.1")
    raw_error(
        forge.blueprint("create", "--revision", "latest", stdin={"name": ""}),
        "validation_error",
        "1.2",
    )


def test_single_resource_and_action_responses_include_revision(forge):
    bp = raw_ok(forge.blueprint("create", "--revision", "1.1", stdin=simple_bp("a")))
    assert bp["revision"] == "1.1"
    got = raw_ok(forge.blueprint("get", bp["uuid"], "--revision", "1.2"))
    assert got["revision"] == "1.2"
    assert got["uuid"] == bp["uuid"] and got["name"] == "a"
    deleted = raw_ok(forge.blueprint("delete", bp["uuid"], "--revision", "1.1"))
    assert deleted == {"revision": "1.1", "deleted": 1}


def test_blueprint_list_envelope(forge):
    bp = make_bp(forge, "a")
    out = raw_ok(forge.blueprint("list", "--revision", "1.1"))
    assert set(out) == {"revision", "blueprints"}
    assert out["revision"] == "1.1"
    assert [b["uuid"] for b in out["blueprints"]] == [bp["uuid"]]
    assert "revision" not in out["blueprints"][0]


def test_allocation_create_and_list_envelope(forge):
    make_bp(forge, "bp", 2)
    created = raw_ok(forge.run("allocation", "create", stdin={"blueprint_name": "bp"}))
    assert set(created) == {"revision", "allocations"}
    assert created["revision"] == "1.0"
    assert len(created["allocations"]) == 2
    out = raw_ok(forge.run("allocation", "list"))
    assert set(out) == {"revision", "allocations"}
    assert out["revision"] == "1.0"
    assert sorted(a["uuid"] for a in out["allocations"]) == sorted(
        a["uuid"] for a in created["allocations"]
    )


def test_allocation_bind_response_includes_revision(forge):
    ids = [a["uuid"] for a in make_allocs(forge)]
    r = forge.run(
        "allocation", "bind", "--revision", "1.1",
        stdin={"assignment_id": ASG1, "allocations": {ids[0]: "add"}},
    )
    assert raw_ok(r) == {"revision": "1.1", "status": "accepted"}


def test_unit_list_envelope(forge):
    u = make_unit(forge)
    assert u["revision"] == "1.0"
    out = raw_ok(forge.run("unit", "list", "--revision", "1.2"))
    assert set(out) == {"revision", "units"}
    assert out["revision"] == "1.2"
    assert [x["uuid"] for x in out["units"]] == [u["uuid"]]


def test_ledger_capabilities_envelope(forge):
    u = make_unit(forge, capabilities=["b", "a"])
    # Units are created active; cycle through inactive to exercise activate.
    raw_ok(forge.run("unit", "deactivate", u["uuid"]))
    raw_ok(forge.run("unit", "activate", u["uuid"]))
    out = raw_ok(forge.run("ledger", "capabilities", "--revision", "1.1"))
    assert out == {"revision": "1.1", "capabilities": ["a", "b"]}


def test_ledger_capabilities_empty_envelope(forge):
    out = raw_ok(forge.run("ledger", "capabilities"))
    assert out == {"revision": "1.0", "capabilities": []}


def test_module_and_tag_list_envelope(forge):
    u = make_unit(forge)
    m = raw_ok(forge.run("module", "create", stdin={"unit_uuid": u["uuid"], "component_type": "pcie"}))
    assert m["revision"] == "1.0"
    out = raw_ok(forge.run("module", "list", "--revision", "1.1"))
    assert set(out) == {"revision", "modules"}
    assert out["revision"] == "1.1"
    assert [x["uuid"] for x in out["modules"]] == [m["uuid"]]

    t = raw_ok(forge.run("tag", "create", stdin={"module_uuid": m["uuid"], "key": "k", "value": "v"}))
    assert t["revision"] == "1.0"
    out = raw_ok(forge.run("tag", "list", "--revision", "latest"))
    assert set(out) == {"revision", "tags"}
    assert out["revision"] == "1.2"
    assert [x["uuid"] for x in out["tags"]] == [t["uuid"]]


def test_empty_collections_envelope(forge):
    assert raw_ok(forge.run("allocation", "list")) == {"revision": "1.0", "allocations": []}
    assert raw_ok(forge.run("unit", "list")) == {"revision": "1.0", "units": []}
    assert raw_ok(forge.run("module", "list")) == {"revision": "1.0", "modules": []}
    assert raw_ok(forge.run("tag", "list")) == {"revision": "1.0", "tags": []}


# ---------------------------------------------------------------- get by name

def test_get_by_uuid_works_at_all_revisions(forge):
    bp = make_bp(forge, "alpha")
    for rev, expected in (("1.0", "1.0"), ("1.1", "1.1"), ("1.2", "1.2")):
        out = raw_ok(forge.blueprint("get", bp["uuid"], "--revision", rev))
        assert out["uuid"] == bp["uuid"]
        assert out["revision"] == expected
    out = raw_ok(forge.blueprint("get", bp["uuid"]))
    assert out["revision"] == "1.0"


@pytest.mark.parametrize("rev", [None, "1.0", "1.1"])
def test_get_by_name_too_low(forge, rev):
    make_bp(forge, "alpha")
    args = ["get", "alpha"] + (["--revision", rev] if rev else [])
    out = raw_error(forge.blueprint(*args), "revision_too_low", rev or "1.0")
    assert "blueprint get-by-name" in str(out["detail"])


@pytest.mark.parametrize("rev", ["1.2", "latest"])
def test_get_by_name_found(forge, rev):
    make_bp(forge, "other")
    bp = make_bp(forge, "alpha")
    out = raw_ok(forge.blueprint("get", "alpha", "--revision", rev))
    assert out["revision"] == "1.2"
    assert out["uuid"] == bp["uuid"]
    assert out["name"] == "alpha"


def test_get_by_name_not_found(forge):
    make_bp(forge, "alpha")
    raw_error(forge.blueprint("get", "beta", "--revision", "1.2"), "not_found", "1.2")


def test_get_uppercase_uuid_is_name_lookup(forge):
    bp = make_bp(forge, "alpha")
    upper = bp["uuid"].upper()
    out = raw_error(forge.blueprint("get", upper), "revision_too_low", "1.0")
    assert "blueprint get-by-name" in str(out["detail"])
    raw_error(forge.blueprint("get", upper, "--revision", "1.2"), "not_found", "1.2")


def test_get_missing_uuid_not_found_at_low_revision(forge):
    raw_error(forge.blueprint("get", MISSING_UUID, "--revision", "1.0"), "not_found", "1.0")


def test_get_by_name_that_looks_like_uuid_name(forge):
    # A name that is not in UUID format is looked up by name.
    bp = make_bp(forge, "not-a-uuid-1234")
    out = raw_ok(forge.blueprint("get", "not-a-uuid-1234", "--revision", "1.2"))
    assert out["uuid"] == bp["uuid"]


# ---------------------------------------------------------------- tenant_id

def bind(forge, payload, *rev):
    return forge.run("allocation", "bind", *rev, stdin=payload)


@pytest.mark.parametrize("rev", [None, "1.0"])
def test_bind_tenant_id_too_low(forge, rev):
    ids = [a["uuid"] for a in make_allocs(forge)]
    rev_args = ["--revision", rev] if rev else []
    out = raw_error(
        bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add"}, "tenant_id": "t1"}, *rev_args),
        "revision_too_low",
        "1.0",
    )
    assert "tenant_id in allocation bind" in str(out["detail"])
    # No state change.
    got = raw_ok(forge.run("allocation", "get", ids[0]))
    assert got["binding_status"] == "unbound"
    assert got["assignment_id"] is None


def test_tenant_id_hidden_below_1_1(forge):
    ids = [a["uuid"] for a in make_allocs(forge)]
    raw_ok(bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add"}, "tenant_id": "t1"},
                "--revision", "1.1"))
    got = raw_ok(forge.run("allocation", "get", ids[0], "--revision", "1.0"))
    assert "tenant_id" not in got
    assert got["binding_status"] == "bound"
    lst = raw_ok(forge.run("allocation", "list"))
    assert all("tenant_id" not in a for a in lst["allocations"])


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_bind_with_tenant_id_stored_and_visible(forge, rev):
    ids = [a["uuid"] for a in make_allocs(forge, "bp", 3)]
    out = raw_ok(bind(
        forge,
        {"assignment_id": ASG1, "allocations": {ids[0]: "add", ids[1]: "add"}, "tenant_id": "tenant-x"},
        "--revision", rev,
    ))
    assert out == {"revision": rev, "status": "accepted"}
    for u in ids[:2]:
        got = raw_ok(forge.run("allocation", "get", u, "--revision", rev))
        assert got["tenant_id"] == "tenant-x"
        assert got["revision"] == rev
    got = raw_ok(forge.run("allocation", "get", ids[2], "--revision", rev))
    assert "tenant_id" in got and got["tenant_id"] is None
    lst = raw_ok(forge.run("allocation", "list", "--revision", rev))
    by_id = {a["uuid"]: a for a in lst["allocations"]}
    assert by_id[ids[0]]["tenant_id"] == "tenant-x"
    assert by_id[ids[1]]["tenant_id"] == "tenant-x"
    assert by_id[ids[2]]["tenant_id"] is None


def test_tenant_id_null_when_never_set(forge):
    ids = [a["uuid"] for a in make_allocs(forge)]
    raw_ok(bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add"}}, "--revision", "1.1"))
    got = raw_ok(forge.run("allocation", "get", ids[0], "--revision", "1.1"))
    assert got["tenant_id"] is None
    assert got["binding_status"] == "bound"
    got = raw_ok(forge.run("allocation", "get", ids[1], "--revision", "latest"))
    assert got["tenant_id"] is None


def test_bind_without_tenant_id_at_1_0_still_works(forge):
    ids = [a["uuid"] for a in make_allocs(forge)]
    out = raw_ok(bind(forge, {"assignment_id": ASG1, "allocations": {ids[0]: "add"}}))
    assert out == {"revision": "1.0", "status": "accepted"}
