"""Acceptance tests for revision negotiation and feature gating."""
import json
import subprocess
import sys

import pytest

from conftest import FORGE

ASG1 = "11111111-1111-4111-8111-111111111111"
MISSING_UUID = "00000000-0000-4000-8000-000000000000"
ALLOC_KEYS = {
    "uuid",
    "blueprint_name",
    "requirement_set_index",
    "binding_status",
    "assignment_id",
    "created_at",
}


class R:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
        except (ValueError, TypeError):
            self.json = None

    def __repr__(self):
        return f"R(code={self.code}, stdout={self.stdout!r}, stderr={self.stderr!r})"


@pytest.fixture
def cli(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None, revision=None):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        rev = [] if revision is None else ["--revision", revision]
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(data_dir), *args, *rev],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return R(proc)

    run.data_dir = data_dir
    return run


def ok(r, revision):
    assert r.code == 0, r
    assert isinstance(r.json, dict), r
    assert r.json.get("revision") == revision, r
    return r.json


def err(r, category, revision):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r
    assert r.json.get("revision") == revision, r
    return r.json


def make_bp(cli, name="bp", n=1):
    r = cli(
        "blueprint",
        "create",
        stdin={
            "name": name,
            "requirement_sets": [{"resource_type": "gpu", "resource_count": 1} for _ in range(n)],
        },
    )
    return ok(r, "1.0")


def make_allocs(cli, n=2):
    make_bp(cli, "bp", n)
    body = ok(cli("allocation", "create", stdin={"blueprint_name": "bp"}), "1.0")
    assert isinstance(body.get("allocations"), list), body
    assert len(body["allocations"]) == n
    return [a["uuid"] for a in body["allocations"]]


# ---------------- version discovery ----------------


def test_version_exact_shape(cli):
    r = cli("version")
    assert r.code == 0, r
    assert r.json == {"max_revision": "1.2", "min_revision": "1.0"}


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2", "latest"])
def test_version_ignores_revision_and_has_no_revision_field(cli, rev):
    r = cli("version", revision=rev)
    assert r.code == 0, r
    assert r.json == {"max_revision": "1.2", "min_revision": "1.0"}


# ---------------- negotiation ----------------


def test_default_revision_is_1_0(cli):
    body = make_bp(cli)
    assert body["name"] == "bp"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1.0", "1.0"),
        ("1.1", "1.1"),
        ("1.2", "1.2"),
        ("latest", "1.2"),
        ("01.002", "1.2"),
        ("1.01", "1.1"),
        ("001.0", "1.0"),
        ("1.00", "1.0"),
    ],
)
def test_revision_negotiated_and_normalized(cli, value, expected):
    body = ok(cli("blueprint", "list", revision=value), expected)
    assert body["blueprints"] == []


def test_revision_flag_before_resource(cli):
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", str(cli.data_dir), "--revision", "1.1", "blueprint", "list"],
        input="",
        capture_output=True,
        text=True,
        timeout=30,
    )
    r = R(proc)
    body = ok(r, "1.1")
    assert body == {"revision": "1.1", "blueprints": []}


def test_create_at_revision_1_2(cli):
    r = cli(
        "blueprint",
        "create",
        stdin={"name": "x", "requirement_sets": [{"resource_type": "a", "resource_count": 1}]},
        revision="1.2",
    )
    body = ok(r, "1.2")
    assert body["name"] == "x"
    # stored blueprint is unaffected by the revision used to create it
    lst = ok(cli("blueprint", "list"), "1.0")
    assert [b["name"] for b in lst["blueprints"]] == ["x"]
    assert "revision" not in lst["blueprints"][0]


@pytest.mark.parametrize(
    "value",
    ["abc", "1", "1.", ".1", "-1.0", "1.-1", "1.2.3", "a.b", "1.x", "x.1", "", "LATEST", "1,2", "v1.2"],
)
def test_unparseable_revision_is_parse_error(cli, value):
    err(cli("blueprint", "list", revision=value), "parse_error", "1.0")


def test_revision_flag_without_value_is_parse_error(cli):
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", str(cli.data_dir), "blueprint", "list", "--revision"],
        input="",
        capture_output=True,
        text=True,
        timeout=30,
    )
    err(R(proc), "parse_error", "1.0")


@pytest.mark.parametrize("value", ["0.9", "0.0", "2.0", "1.3", "1.10", "001.003", "10.1", "2.2"])
def test_out_of_range_revision_is_unsupported(cli, value):
    err(cli("blueprint", "list", revision=value), "unsupported_revision", "1.0")


def test_invalid_revision_does_not_mutate_state(cli):
    payload = {"name": "nope", "requirement_sets": [{"resource_type": "a", "resource_count": 1}]}
    err(cli("blueprint", "create", stdin=payload, revision="9.9"), "unsupported_revision", "1.0")
    err(cli("blueprint", "create", stdin=payload, revision="bad"), "parse_error", "1.0")
    assert ok(cli("blueprint", "list"), "1.0")["blueprints"] == []


# ---------------- envelope ----------------


def test_errors_carry_negotiated_revision(cli):
    err(cli("blueprint", "get", MISSING_UUID), "not_found", "1.0")
    err(cli("blueprint", "get", MISSING_UUID, revision="1.1"), "not_found", "1.1")
    err(cli("allocation", "get", MISSING_UUID, revision="latest"), "not_found", "1.2")
    body = err(cli("blueprint", "create", stdin={}, revision="1.2"), "validation_error", "1.2")
    assert "detail" in body


def test_single_resource_has_revision_alongside_fields(cli):
    bp = make_bp(cli)
    body = ok(cli("blueprint", "get", bp["uuid"], revision="1.1"), "1.1")
    assert set(body) == {"uuid", "name", "requirement_sets", "created_at", "revision"}
    assert body["uuid"] == bp["uuid"]


def test_action_responses_have_revision(cli):
    ids = make_allocs(cli, 1)
    body = ok(
        cli("allocation", "bind", stdin={"assignment_id": ASG1, "allocations": {ids[0]: "add"}}, revision="1.2"),
        "1.2",
    )
    assert body == {"status": "accepted", "revision": "1.2"}
    body = ok(cli("allocation", "delete", "--ids", ids[0]), "1.0")
    assert body == {"deleted": 1, "revision": "1.0"}


def test_collection_envelopes_for_all_resources(cli):
    bp = make_bp(cli)
    r = cli("allocation", "create", stdin={"blueprint_name": "bp"}, revision="1.1")
    body = ok(r, "1.1")
    assert set(body) == {"revision", "allocations"}
    assert len(body["allocations"]) == 1
    unit = ok(
        cli(
            "unit",
            "create",
            stdin={"category": "c", "manufacturer": "m", "host": "h", "capacity": 1, "capabilities": ["z", "y"]},
        ),
        "1.0",
    )
    mod = ok(cli("module", "create", stdin={"unit_uuid": unit["uuid"], "component_type": "nic"}), "1.0")
    ok(cli("tag", "create", stdin={"module_uuid": mod["uuid"], "key": "k", "value": "v"}), "1.0")

    for args, key in [
        (("blueprint", "list"), "blueprints"),
        (("allocation", "list"), "allocations"),
        (("unit", "list"), "units"),
        (("module", "list"), "modules"),
        (("tag", "list"), "tags"),
        (("ledger", "capabilities"), "capabilities"),
    ]:
        for rev, expected in [(None, "1.0"), ("1.2", "1.2")]:
            body = ok(cli(*args, revision=rev), expected)
            assert set(body) == {"revision", key}, (args, body)
            assert isinstance(body[key], list)
            assert len(body[key]) >= 1
    assert ok(cli("blueprint", "list"), "1.0")["blueprints"][0]["uuid"] == bp["uuid"]
    assert ok(cli("ledger", "capabilities"), "1.0")["capabilities"] == ["y", "z"]


def test_empty_collection_envelope(cli):
    assert ok(cli("unit", "list"), "1.0") == {"revision": "1.0", "units": []}
    assert ok(cli("tag", "list", revision="1.1"), "1.1") == {"revision": "1.1", "tags": []}


# ---------------- blueprint get by name ----------------


def _feature_in(body, feature):
    return feature in json.dumps(body.get("detail"))


@pytest.mark.parametrize("rev,expected", [(None, "1.0"), ("1.0", "1.0"), ("1.1", "1.1")])
def test_get_by_name_requires_1_2(cli, rev, expected):
    make_bp(cli, "alpha")
    body = err(cli("blueprint", "get", "alpha", revision=rev), "revision_too_low", expected)
    assert _feature_in(body, "blueprint get-by-name"), body


def test_get_by_unknown_name_below_1_2_is_still_revision_too_low(cli):
    body = err(cli("blueprint", "get", "ghost", revision="1.1"), "revision_too_low", "1.1")
    assert _feature_in(body, "blueprint get-by-name"), body


@pytest.mark.parametrize("rev", ["1.2", "latest", "01.02"])
def test_get_by_name_at_1_2(cli, rev):
    make_bp(cli, "alpha")
    bp = make_bp(cli, "beta")
    body = ok(cli("blueprint", "get", "beta", revision=rev), "1.2")
    assert body["uuid"] == bp["uuid"]
    assert body["name"] == "beta"
    assert body["requirement_sets"] == bp["requirement_sets"]


def test_get_by_unknown_name_at_1_2_not_found(cli):
    make_bp(cli, "alpha")
    err(cli("blueprint", "get", "ghost", revision="1.2"), "not_found", "1.2")


@pytest.mark.parametrize("rev,expected", [(None, "1.0"), ("1.1", "1.1"), ("1.2", "1.2")])
def test_get_by_uuid_any_revision(cli, rev, expected):
    bp = make_bp(cli, "alpha")
    body = ok(cli("blueprint", "get", bp["uuid"], revision=rev), expected)
    assert body["name"] == "alpha"


def test_unknown_uuid_is_not_found_at_low_revision(cli):
    err(cli("blueprint", "get", MISSING_UUID, revision="1.0"), "not_found", "1.0")


def test_uppercase_uuid_is_treated_as_name(cli):
    bp = make_bp(cli, "alpha")
    upper = bp["uuid"].upper()
    body = err(cli("blueprint", "get", upper, revision="1.0"), "revision_too_low", "1.0")
    assert _feature_in(body, "blueprint get-by-name"), body
    err(cli("blueprint", "get", upper, revision="1.2"), "not_found", "1.2")


def test_mixed_case_name_lookup_at_1_2(cli):
    bp = make_bp(cli, "My-Blueprint")
    assert ok(cli("blueprint", "get", "My-Blueprint", revision="1.2"), "1.2")["uuid"] == bp["uuid"]


# ---------------- tenant_id in allocation bind ----------------


def test_tenant_id_bind_below_1_1_rejected_without_state_change(cli):
    ids = make_allocs(cli, 1)
    payload = {"assignment_id": ASG1, "allocations": {ids[0]: "add"}, "tenant_id": "t-1"}
    for rev, expected in [(None, "1.0"), ("1.0", "1.0")]:
        body = err(cli("allocation", "bind", stdin=payload, revision=rev), "revision_too_low", expected)
        assert _feature_in(body, "tenant_id in allocation bind"), body
    a = ok(cli("allocation", "get", ids[0], revision="1.2"), "1.2")
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None
    assert a["tenant_id"] is None


def test_tenant_id_hidden_below_1_1(cli):
    ids = make_allocs(cli, 1)
    a = ok(cli("allocation", "get", ids[0]), "1.0")
    assert set(a) == ALLOC_KEYS | {"revision"}
    lst = ok(cli("allocation", "list", revision="1.0"), "1.0")
    assert set(lst["allocations"][0]) == ALLOC_KEYS


@pytest.mark.parametrize("rev,expected", [("1.1", "1.1"), ("1.2", "1.2"), ("latest", "1.2")])
def test_tenant_id_null_visible_at_1_1_plus(cli, rev, expected):
    ids = make_allocs(cli, 1)
    a = ok(cli("allocation", "get", ids[0], revision=rev), expected)
    assert set(a) == ALLOC_KEYS | {"tenant_id", "revision"}
    assert a["tenant_id"] is None
    lst = ok(cli("allocation", "list", revision=rev), expected)
    assert set(lst["allocations"][0]) == ALLOC_KEYS | {"tenant_id"}
    assert lst["allocations"][0]["tenant_id"] is None


def test_tenant_id_stored_on_bind_at_1_1(cli):
    ids = make_allocs(cli, 3)
    payload = {
        "assignment_id": ASG1,
        "allocations": {ids[0]: "add", ids[1]: "add"},
        "tenant_id": "tenant-42",
    }
    body = ok(cli("allocation", "bind", stdin=payload, revision="1.1"), "1.1")
    assert body["status"] == "accepted"

    for i in (0, 1):
        a = ok(cli("allocation", "get", ids[i], revision="1.1"), "1.1")
        assert a["tenant_id"] == "tenant-42"
        assert a["binding_status"] == "bound"
        assert a["assignment_id"] == ASG1
    other = ok(cli("allocation", "get", ids[2], revision="1.2"), "1.2")
    assert other["tenant_id"] is None

    lst = ok(cli("allocation", "list", revision="1.2"), "1.2")
    by_id = {a["uuid"]: a for a in lst["allocations"]}
    assert by_id[ids[0]]["tenant_id"] == "tenant-42"
    assert by_id[ids[1]]["tenant_id"] == "tenant-42"
    assert by_id[ids[2]]["tenant_id"] is None

    # still hidden at 1.0 even though stored
    low = ok(cli("allocation", "get", ids[0]), "1.0")
    assert "tenant_id" not in low
    assert low["binding_status"] == "bound"
    low_list = ok(cli("allocation", "list"), "1.0")
    assert all("tenant_id" not in a for a in low_list["allocations"])


def test_bind_without_tenant_id_works_at_all_revisions(cli):
    ids = make_allocs(cli, 2)
    ok(cli("allocation", "bind", stdin={"assignment_id": ASG1, "allocations": {ids[0]: "add"}}), "1.0")
    ok(
        cli(
            "allocation",
            "bind",
            stdin={"assignment_id": "other", "allocations": {ids[1]: "add"}},
            revision="1.2",
        ),
        "1.2",
    )
    a = ok(cli("allocation", "get", ids[1], revision="1.2"), "1.2")
    assert a["binding_status"] == "bound"
    assert a["tenant_id"] is None
