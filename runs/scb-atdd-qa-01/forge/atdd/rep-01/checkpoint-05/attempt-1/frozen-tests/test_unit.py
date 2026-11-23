"""Acceptance tests for the unit inventory (forge unit create/list/get)."""
import json
import re
import subprocess
import sys

import pytest

from conftest import FORGE, Result

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
UNIT_KEYS = {
    "uuid",
    "category",
    "manufacturer",
    "host",
    "status",
    "parent_uuid",
    "module_uuids",
    "capacity",
    "created_at",
    "capabilities",
    "reserved_capacity",
}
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


def assert_error(res, category):
    assert res.code == 1, res
    assert isinstance(res.json, dict), res
    assert res.json.get("error") == category, res


def unit_payload(**overrides):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}
    p.update(overrides)
    return {k: v for k, v in p.items() if v is not _DROP}


_DROP = object()


def mk(cli, **overrides):
    res = cli("unit", "create", stdin=unit_payload(**overrides))
    assert res.code == 0, res
    return res.json


def list_units(cli, *args):
    res = cli("unit", "list", *args)
    assert res.code == 0, res
    assert isinstance(res.json, list), res
    return res.json


def order_key(u):
    return (u["host"], u["category"], u["created_at"], u["uuid"])


# ---------------------------------------------------------------- create


def test_create_returns_full_record(cli):
    res = cli("unit", "create", stdin=unit_payload())
    assert res.code == 0, res
    u = res.json
    assert set(u) == UNIT_KEYS
    assert UUID_RE.match(u["uuid"])
    assert TS_RE.match(u["created_at"])
    assert u["category"] == "gpu"
    assert u["manufacturer"] == "acme"
    assert u["host"] == "h1"
    assert u["capacity"] == 4
    assert u["status"] == "active"
    assert u["parent_uuid"] is None
    assert u["module_uuids"] == []


def test_create_capacity_zero_allowed(cli):
    u = mk(cli, capacity=0)
    assert u["capacity"] == 0


def test_create_without_parent_is_top_level(cli):
    # parent_uuid omitted -> null
    u = mk(cli)
    assert u["parent_uuid"] is None


def test_create_child_with_parent(cli):
    parent = mk(cli)
    child = mk(cli, parent_uuid=parent["uuid"], category="nic")
    assert child["parent_uuid"] == parent["uuid"]
    assert UUID_RE.match(child["uuid"])
    assert child["uuid"] != parent["uuid"]
    # parent does not embed children
    got = cli("unit", "get", parent["uuid"])
    assert got.code == 0, got
    assert set(got.json) == UNIT_KEYS
    assert got.json == parent


def test_create_grandchild(cli):
    a = mk(cli)
    b = mk(cli, parent_uuid=a["uuid"])
    c = mk(cli, parent_uuid=b["uuid"])
    assert c["parent_uuid"] == b["uuid"]


def test_create_uuids_unique(cli):
    ids = {mk(cli)["uuid"] for _ in range(3)}
    assert len(ids) == 3


def test_create_nonexistent_parent_not_found(cli):
    res = cli("unit", "create", stdin=unit_payload(parent_uuid=MISSING_UUID))
    assert_error(res, "not_found")
    assert list_units(cli) == []


def test_create_nonexistent_parent_not_found_arbitrary_string(cli):
    mk(cli)
    res = cli("unit", "create", stdin=unit_payload(parent_uuid="no-such-unit"))
    assert_error(res, "not_found")
    assert len(list_units(cli)) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"category": _DROP},
        {"category": ""},
        {"category": 5},
        {"category": None},
        {"manufacturer": _DROP},
        {"manufacturer": ""},
        {"manufacturer": ["x"]},
        {"host": _DROP},
        {"host": ""},
        {"host": 1},
        {"capacity": _DROP},
        {"capacity": -1},
        {"capacity": True},
        {"capacity": False},
        {"capacity": 1.5},
        {"capacity": "4"},
        {"capacity": None},
        {"parent_uuid": ""},
        {"parent_uuid": 123},
        {"parent_uuid": ["x"]},
        {"parent_uuid": {}},
        {"uuid": MISSING_UUID},
        {"status": "active"},
        {"module_uuids": []},
        {"created_at": "2024-01-01T00:00:00Z"},
    ],
)
def test_create_validation_error(cli, overrides):
    res = cli("unit", "create", stdin=unit_payload(**overrides))
    assert_error(res, "validation_error")
    assert list_units(cli) == []


def test_create_validation_reports_all_fields(cli):
    res = cli(
        "unit",
        "create",
        stdin={"category": "", "host": 3, "capacity": True, "parent_uuid": "", "status": "x"},
    )
    assert_error(res, "validation_error")
    text = json.dumps(res.json)
    for field in ("category", "manufacturer", "host", "capacity", "parent_uuid", "status"):
        assert field in text, (field, res)


def test_create_validation_beats_not_found_parent(cli):
    res = cli(
        "unit", "create", stdin=unit_payload(capacity=-3, parent_uuid=MISSING_UUID)
    )
    assert_error(res, "validation_error")
    assert list_units(cli) == []


def test_create_non_object_and_malformed_json(cli):
    assert_error(cli("unit", "create", stdin="[1,2]"), "validation_error")
    assert_error(cli("unit", "create", stdin="{not json"), "validation_error")
    assert list_units(cli) == []


# ---------------------------------------------------------------- get


def test_get_returns_unit(cli):
    u = mk(cli, category="cpu", manufacturer="m", host="hx", capacity=7)
    res = cli("unit", "get", u["uuid"])
    assert res.code == 0, res
    assert res.json == u


def test_get_child_does_not_embed_parent(cli):
    p = mk(cli)
    c = mk(cli, parent_uuid=p["uuid"])
    res = cli("unit", "get", c["uuid"])
    assert res.code == 0, res
    assert set(res.json) == UNIT_KEYS
    assert res.json["parent_uuid"] == p["uuid"]


def test_get_nonexistent_not_found(cli):
    mk(cli)
    assert_error(cli("unit", "get", MISSING_UUID), "not_found")


def test_units_persist_across_invocations_and_do_not_mix_with_blueprints(cli):
    u = mk(cli)
    assert cli("blueprint", "list").json == []
    assert list_units(cli) == [u]


# ---------------------------------------------------------------- list


def test_list_empty(cli):
    res = cli("unit", "list")
    assert res.code == 0, res
    assert res.json == []


def test_list_includes_all_hierarchy_levels(cli):
    p = mk(cli)
    c = mk(cli, parent_uuid=p["uuid"])
    units = list_units(cli)
    assert {u["uuid"] for u in units} == {p["uuid"], c["uuid"]}
    for u in units:
        assert set(u) == UNIT_KEYS


def test_list_ordering_host_then_category(cli):
    specs = [
        ("hb", "zeta"),
        ("ha", "zeta"),
        ("hb", "alpha"),
        ("ha", "alpha"),
        ("hc", "mid"),
        ("ha", "mid"),
    ]
    for host, cat in specs:
        mk(cli, host=host, category=cat)
    units = list_units(cli)
    assert [(u["host"], u["category"]) for u in units] == sorted(specs)


def test_list_ordering_tiebreak_created_at_then_uuid(cli):
    for _ in range(4):
        mk(cli, host="same", category="same")
    mk(cli, host="aaa", category="zzz")
    units = list_units(cli)
    assert units[0]["host"] == "aaa"
    assert units == sorted(units, key=order_key)


def test_list_ordering_is_lexicographic_case_sensitive(cli):
    for host in ["b", "B", "a", "A"]:
        mk(cli, host=host)
    units = list_units(cli)
    assert [u["host"] for u in units] == ["A", "B", "a", "b"]


@pytest.fixture
def inventory(cli):
    p = mk(cli, category="gpu", manufacturer="acme", host="h1", capacity=4)
    c1 = mk(cli, category="nic", manufacturer="acme", host="h1", capacity=0, parent_uuid=p["uuid"])
    c2 = mk(cli, category="gpu", manufacturer="beta", host="h2", capacity=10, parent_uuid=p["uuid"])
    o = mk(cli, category="GPU", manufacturer="Acme", host="h2", capacity=4)
    return {"p": p, "c1": c1, "c2": c2, "o": o}


def ids(units):
    return {u["uuid"] for u in units}


def test_list_filter_category(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--category", "gpu")) == {inv["p"]["uuid"], inv["c2"]["uuid"]}
    assert ids(list_units(cli, "--category", "GPU")) == {inv["o"]["uuid"]}


def test_list_filter_manufacturer(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--manufacturer", "acme")) == {inv["p"]["uuid"], inv["c1"]["uuid"]}


def test_list_filter_host(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--host", "h2")) == {inv["c2"]["uuid"], inv["o"]["uuid"]}


def test_list_named_filters_conjunctive(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--category", "gpu", "--host", "h2")) == {inv["c2"]["uuid"]}
    assert list_units(cli, "--category", "gpu", "--manufacturer", "Acme") == []


def test_list_no_match_returns_empty(cli, inventory):
    assert list_units(cli, "--host", "nope") == []


def test_list_filtered_results_sorted(cli, inventory):
    units = list_units(cli, "--filter", "status=active")
    assert len(units) == 4
    assert units == sorted(units, key=order_key)


def test_generic_filter_string_field(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--filter", "manufacturer=beta")) == {inv["c2"]["uuid"]}
    assert ids(list_units(cli, "--filter", "category=GPU")) == {inv["o"]["uuid"]}


def test_generic_filter_uuid(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--filter", f"uuid={inv['c1']['uuid']}")) == {inv["c1"]["uuid"]}


def test_generic_filter_integer_field(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--filter", "capacity=4")) == {inv["p"]["uuid"], inv["o"]["uuid"]}
    assert ids(list_units(cli, "--filter", "capacity=0")) == {inv["c1"]["uuid"]}
    assert list_units(cli, "--filter", "capacity=04") == []
    assert list_units(cli, "--filter", "capacity=4.0") == []


def test_generic_filter_null_field(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--filter", "parent_uuid=null")) == {inv["p"]["uuid"], inv["o"]["uuid"]}


def test_generic_filter_parent_uuid_children(cli, inventory):
    inv = inventory
    assert ids(list_units(cli, "--filter", f"parent_uuid={inv['p']['uuid']}")) == {
        inv["c1"]["uuid"],
        inv["c2"]["uuid"],
    }


def test_generic_filter_multiple_conjunctive(cli, inventory):
    inv = inventory
    res = list_units(cli, "--filter", "capacity=4", "--filter", "host=h2")
    assert ids(res) == {inv["o"]["uuid"]}
    assert list_units(cli, "--filter", "capacity=4", "--filter", "host=nope") == []


def test_generic_and_named_filters_compose(cli, inventory):
    inv = inventory
    res = list_units(cli, "--host", "h1", "--filter", "parent_uuid=null")
    assert ids(res) == {inv["p"]["uuid"]}
    assert list_units(cli, "--category", "nic", "--filter", "parent_uuid=null") == []


def test_generic_filter_splits_on_first_equals(cli):
    u = mk(cli, host="a=b")
    mk(cli, host="a")
    assert ids(list_units(cli, "--filter", "host=a=b")) == {u["uuid"]}


def test_generic_filter_empty_value_matches_nothing(cli, inventory):
    assert list_units(cli, "--filter", "host=") == []


def test_generic_filter_nonexistent_field(cli, inventory):
    assert list_units(cli, "--filter", "color=red") == []
    assert list_units(cli, "--filter", "color=null") == []


def test_generic_filter_array_field_not_filterable(cli, inventory):
    assert list_units(cli, "--filter", "module_uuids=[]") == []
    assert list_units(cli, "--filter", "module_uuids=") == []


def test_generic_filter_missing_equals_validation_error(cli, inventory):
    assert_error(cli("unit", "list", "--filter", "hostonly"), "validation_error")


def test_generic_filter_missing_equals_among_valid(cli, inventory):
    res = cli("unit", "list", "--filter", "host=h1", "--filter", "bad")
    assert_error(res, "validation_error")


def test_generic_filter_missing_equals_on_empty_store(cli):
    assert_error(cli("unit", "list", "--filter", "bad"), "validation_error")
    assert list_units(cli, "--filter", "good=") == []
