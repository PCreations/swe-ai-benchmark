"""Acceptance tests for the unit inventory (`forge unit ...`)."""
import json
import os
import re
import subprocess
import sys

import pytest

from conftest import FORGE, ROOT, TIMEOUT, Result, assert_error, detail_text

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
UNIT_KEYS = {
    "uuid", "category", "manufacturer", "host", "status",
    "parent_uuid", "module_uuids", "capacity", "created_at",
    "capabilities", "reserved_capacity",
}
MISSING_UUID = "00000000-0000-4000-8000-000000000000"


def run(forge, *args, stdin=None):
    if stdin is not None and not isinstance(stdin, str):
        stdin = json.dumps(stdin)
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", forge.data_dir, "unit", *args],
        input=stdin if stdin is not None else "",
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        env=dict(os.environ),
    )
    return Result(proc)


def unit_payload(**overrides):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}
    p.update(overrides)
    return {k: v for k, v in p.items() if v is not _DROP}


_DROP = object()


def create(forge, payload):
    return run(forge, "create", stdin=payload)


def create_ok(forge, **overrides):
    r = create(forge, unit_payload(**overrides))
    assert r.returncode == 0, (r.stdout, r.stderr)
    body = r.json
    assert isinstance(body, dict), body
    return body


def list_units(forge, *args):
    r = run(forge, "list", *args)
    assert r.returncode == 0, (r.stdout, r.stderr)
    body = r.json
    assert isinstance(body, list), body
    return body


def uuids(units):
    return [u["uuid"] for u in units]


# ------------------------------------------------------------------ create

def test_create_returns_full_record(forge):
    u = create_ok(forge, category="cpu", manufacturer="intel", host="node-a", capacity=16)
    assert set(u) == UNIT_KEYS
    assert UUID_RE.match(u["uuid"])
    assert u["category"] == "cpu"
    assert u["manufacturer"] == "intel"
    assert u["host"] == "node-a"
    assert u["capacity"] == 16
    assert u["status"] == "active"
    assert u["parent_uuid"] is None
    assert u["module_uuids"] == []
    assert TS_RE.match(u["created_at"])


def test_create_zero_capacity_allowed(forge):
    u = create_ok(forge, capacity=0)
    assert u["capacity"] == 0


def test_create_with_parent(forge):
    parent = create_ok(forge, category="chassis")
    child = create_ok(forge, category="gpu", parent_uuid=parent["uuid"])
    assert child["parent_uuid"] == parent["uuid"]
    assert child["uuid"] != parent["uuid"]
    # parent does not embed children
    got = run(forge, "get", parent["uuid"])
    assert got.returncode == 0
    assert set(got.json) == UNIT_KEYS
    assert got.json["parent_uuid"] is None


@pytest.mark.parametrize("field", ["category", "manufacturer", "host", "capacity"])
def test_create_missing_required_field(forge, field):
    r = create(forge, unit_payload(**{field: _DROP}))
    body = assert_error(r, "validation_error")
    assert field in detail_text(body)


@pytest.mark.parametrize("field", ["category", "manufacturer", "host"])
@pytest.mark.parametrize("value", ["", 5, None, ["x"]])
def test_create_invalid_string_field(forge, field, value):
    r = create(forge, unit_payload(**{field: value}))
    body = assert_error(r, "validation_error")
    assert field in detail_text(body)


@pytest.mark.parametrize("value", [-1, True, False, 1.5, "4", None, [1]])
def test_create_invalid_capacity(forge, value):
    r = create(forge, unit_payload(capacity=value))
    body = assert_error(r, "validation_error")
    assert "capacity" in detail_text(body)


@pytest.mark.parametrize("value", ["", 5, ["x"], {"a": 1}, True])
def test_create_invalid_parent_uuid(forge, value):
    r = create(forge, unit_payload(parent_uuid=value))
    body = assert_error(r, "validation_error")
    assert "parent_uuid" in detail_text(body)


def test_create_nonexistent_parent_not_found(forge):
    r = create(forge, unit_payload(parent_uuid=MISSING_UUID))
    assert_error(r, "not_found")
    assert list_units(forge) == []


def test_create_parent_must_be_unit_uuid_not_other_string(forge):
    create_ok(forge)
    r = create(forge, unit_payload(parent_uuid="not-a-real-unit"))
    assert_error(r, "not_found")


@pytest.mark.parametrize("field,value", [
    ("uuid", MISSING_UUID),
    ("status", "active"),
    ("module_uuids", []),
    ("created_at", "2024-01-01T00:00:00Z"),
])
def test_create_system_fields_rejected(forge, field, value):
    r = create(forge, unit_payload(**{field: value}))
    body = assert_error(r, "validation_error")
    assert field in detail_text(body)
    assert list_units(forge) == []


def test_create_enumerates_all_failing_fields(forge):
    r = create(forge, {"category": "", "host": 3, "capacity": -2,
                       "parent_uuid": "", "status": "x"})
    body = assert_error(r, "validation_error")
    text = detail_text(body)
    for f in ("category", "manufacturer", "host", "capacity", "parent_uuid", "status"):
        assert f in text, (f, text)


def test_create_non_object_payload(forge):
    r = create(forge, [1, 2])
    assert_error(r, "validation_error")


def test_failed_create_does_not_persist(forge):
    create(forge, unit_payload(capacity=-1))
    assert list_units(forge) == []


# ------------------------------------------------------------------ get

def test_get_returns_created_unit(forge):
    u = create_ok(forge, host="hx", capacity=7)
    r = run(forge, "get", u["uuid"])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == u


def test_get_nonexistent_not_found(forge):
    create_ok(forge)
    assert_error(run(forge, "get", MISSING_UUID), "not_found")


def test_get_child_does_not_embed_parent(forge):
    p = create_ok(forge)
    c = create_ok(forge, parent_uuid=p["uuid"])
    got = run(forge, "get", c["uuid"]).json
    assert set(got) == UNIT_KEYS
    assert got["parent_uuid"] == p["uuid"]


# ------------------------------------------------------------------ list

def test_list_empty(forge):
    assert list_units(forge) == []


def test_list_returns_all_including_children(forge):
    p = create_ok(forge, host="h1")
    c = create_ok(forge, host="h1", parent_uuid=p["uuid"])
    got = list_units(forge)
    assert sorted(uuids(got)) == sorted([p["uuid"], c["uuid"]])
    for u in got:
        assert set(u) == UNIT_KEYS


def test_list_ordering_host_then_category(forge):
    specs = [("h2", "gpu"), ("h1", "nic"), ("h2", "cpu"), ("h1", "cpu"), ("H0", "zzz")]
    created = {}
    for host, cat in specs:
        created[(host, cat)] = create_ok(forge, host=host, category=cat)["uuid"]
    got = list_units(forge)
    expected = [created[k] for k in [("H0", "zzz"), ("h1", "cpu"), ("h1", "nic"),
                                     ("h2", "cpu"), ("h2", "gpu")]]
    assert uuids(got) == expected


def test_list_ordering_tie_break_created_at_then_uuid(forge):
    for _ in range(5):
        create_ok(forge, host="same", category="same")
    got = list_units(forge)
    assert len(got) == 5
    keys = [(u["created_at"], u["uuid"]) for u in got]
    assert keys == sorted(keys)


@pytest.fixture
def populated(forge):
    a = create_ok(forge, category="gpu", manufacturer="acme", host="h1", capacity=4)
    b = create_ok(forge, category="gpu", manufacturer="beta", host="h2", capacity=8)
    c = create_ok(forge, category="cpu", manufacturer="acme", host="h1", capacity=4,
                  parent_uuid=a["uuid"])
    d = create_ok(forge, category="GPU", manufacturer="Acme", host="H1", capacity=0)
    return forge, {"a": a, "b": b, "c": c, "d": d}


def ids(units_by_name, *names):
    return sorted(units_by_name[n]["uuid"] for n in names)


def test_list_filter_category(populated):
    forge, u = populated
    assert sorted(uuids(list_units(forge, "--category", "gpu"))) == ids(u, "a", "b")


def test_list_filter_manufacturer_case_sensitive(populated):
    forge, u = populated
    assert sorted(uuids(list_units(forge, "--manufacturer", "acme"))) == ids(u, "a", "c")
    assert sorted(uuids(list_units(forge, "--manufacturer", "Acme"))) == ids(u, "d")


def test_list_filter_host(populated):
    forge, u = populated
    assert sorted(uuids(list_units(forge, "--host", "h1"))) == ids(u, "a", "c")


def test_list_named_filters_conjunctive(populated):
    forge, u = populated
    got = list_units(forge, "--category", "gpu", "--host", "h1")
    assert uuids(got) == [u["a"]["uuid"]]
    assert list_units(forge, "--category", "cpu", "--host", "h2") == []


def test_list_no_match_empty(populated):
    forge, _ = populated
    assert list_units(forge, "--category", "nonexistent") == []


def test_generic_filter_string(populated):
    forge, u = populated
    got = list_units(forge, "--filter", "manufacturer=beta")
    assert uuids(got) == [u["b"]["uuid"]]


def test_generic_filter_integer(populated):
    forge, u = populated
    assert sorted(uuids(list_units(forge, "--filter", "capacity=4"))) == ids(u, "a", "c")
    assert uuids(list_units(forge, "--filter", "capacity=0")) == [u["d"]["uuid"]]
    assert list_units(forge, "--filter", "capacity=04") == []


def test_generic_filter_null(populated):
    forge, u = populated
    got = list_units(forge, "--filter", "parent_uuid=null")
    assert sorted(uuids(got)) == ids(u, "a", "b", "d")


def test_generic_filter_parent_uuid(populated):
    forge, u = populated
    got = list_units(forge, "--filter", f"parent_uuid={u['a']['uuid']}")
    assert uuids(got) == [u["c"]["uuid"]]


def test_generic_filter_uuid_and_status(populated):
    forge, u = populated
    assert uuids(list_units(forge, "--filter", f"uuid={u['b']['uuid']}")) == [u["b"]["uuid"]]
    assert len(list_units(forge, "--filter", "status=active")) == 4


def test_generic_filter_splits_on_first_equals(populated):
    forge, _ = populated
    # value "acme=x" matches nothing; must not be an error
    assert list_units(forge, "--filter", "manufacturer=acme=x") == []


def test_generic_filter_split_first_equals_matches(forge):
    u = create_ok(forge, manufacturer="a=b")
    create_ok(forge, manufacturer="a")
    assert uuids(list_units(forge, "--filter", "manufacturer=a=b")) == [u["uuid"]]


def test_generic_filter_empty_value(populated):
    forge, _ = populated
    assert list_units(forge, "--filter", "host=") == []


def test_generic_filter_unknown_field_matches_none(populated):
    forge, _ = populated
    assert list_units(forge, "--filter", "color=red") == []
    assert list_units(forge, "--filter", "color=null") == []


def test_generic_filter_array_field_not_filterable(populated):
    forge, _ = populated
    assert list_units(forge, "--filter", "module_uuids=[]") == []
    assert list_units(forge, "--filter", "module_uuids=") == []


def test_generic_filter_multiple_conjunctive(populated):
    forge, u = populated
    got = list_units(forge, "--filter", "manufacturer=acme", "--filter", "category=cpu")
    assert uuids(got) == [u["c"]["uuid"]]


def test_generic_and_named_compose(populated):
    forge, u = populated
    got = list_units(forge, "--host", "h1", "--filter", "category=gpu")
    assert uuids(got) == [u["a"]["uuid"]]
    assert list_units(forge, "--host", "h2", "--filter", "capacity=4") == []


def test_generic_filter_missing_equals(populated):
    forge, _ = populated
    r = run(forge, "list", "--filter", "manufacturer")
    assert_error(r, "validation_error")


def test_generic_filter_missing_equals_among_valid(populated):
    forge, _ = populated
    r = run(forge, "list", "--filter", "host=h1", "--filter", "bogus")
    assert_error(r, "validation_error")


def test_filtered_list_keeps_ordering(populated):
    forge, u = populated
    got = list_units(forge, "--filter", "status=active")
    keys = [(x["host"], x["category"], x["created_at"], x["uuid"]) for x in got]
    assert keys == sorted(keys)
    # H1 < h1 < h2 ; within h1: cpu < gpu
    assert uuids(got) == [u["d"]["uuid"], u["c"]["uuid"], u["a"]["uuid"], u["b"]["uuid"]]


def test_units_persist_and_do_not_affect_blueprints(forge):
    u = create_ok(forge)
    r = forge.run("list")
    assert r.returncode == 0
    assert r.json == []
    assert uuids(list_units(forge)) == [u["uuid"]]
