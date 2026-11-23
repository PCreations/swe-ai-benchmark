"""Acceptance tests for modules (`forge module ...`) and tags (`forge tag ...`)."""
import json
import os
import re
import subprocess
import sys

import pytest

from conftest import FORGE, ROOT, TIMEOUT, Result, assert_error

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MODULE_KEYS = {"uuid", "unit_uuid", "component_type", "firmware_image", "created_at"}
TAG_KEYS = {"uuid", "module_uuid", "key", "value", "created_at"}
MISSING_UUID = "00000000-0000-4000-8000-000000000000"
IMG_A = "11111111-2222-4333-8444-555555555555"
IMG_B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
IMG_UNKNOWN = "99999999-8888-4777-8666-555555555555"


def run(forge, resource, *args, stdin=None):
    if stdin is not None and not isinstance(stdin, str):
        stdin = json.dumps(stdin)
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", forge.data_dir, resource, *args],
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
    return result.json


def make_unit(forge, host="h1"):
    return ok(run(forge, "unit", "create", stdin={
        "category": "gpu", "manufacturer": "acme", "host": host, "capacity": 4,
    }))


def make_module(forge, unit_uuid, component_type="pcie", firmware_image=None, include_fw=False):
    payload = {"unit_uuid": unit_uuid, "component_type": component_type}
    if firmware_image is not None or include_fw:
        payload["firmware_image"] = firmware_image
    return ok(run(forge, "module", "create", stdin=payload))


def make_tag(forge, module_uuid, key, value="v"):
    return ok(run(forge, "tag", "create", stdin={
        "module_uuid": module_uuid, "key": key, "value": value,
    }))


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ---------------------------------------------------------------- module create

def test_module_create_returns_module_object(forge, unit):
    m = make_module(forge, unit["uuid"], component_type="pcie")
    assert set(m) == MODULE_KEYS
    assert UUID_RE.match(m["uuid"])
    assert m["unit_uuid"] == unit["uuid"]
    assert m["component_type"] == "pcie"
    assert m["firmware_image"] is None
    assert TS_RE.match(m["created_at"])


def test_module_create_with_firmware_image(forge, unit):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    assert m["firmware_image"] == IMG_A


def test_module_create_with_explicit_null_firmware(forge, unit):
    m = make_module(forge, unit["uuid"], firmware_image=None, include_fw=True)
    assert m["firmware_image"] is None


def test_module_create_unknown_unit_not_found(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    assert_error(r, "not_found")


@pytest.mark.parametrize("payload_extra", [
    {},                          # missing component_type
    {"component_type": ""},
    {"component_type": 5},
    {"component_type": None},
])
def test_module_create_invalid_component_type(forge, unit, payload_extra):
    payload = {"unit_uuid": unit["uuid"], **payload_extra}
    assert_error(run(forge, "module", "create", stdin=payload), "validation_error")
    assert ok(run(forge, "module", "list")) == []


def test_module_create_missing_unit_uuid(forge):
    r = run(forge, "module", "create", stdin={"component_type": "pcie"})
    assert_error(r, "validation_error")
    assert ok(run(forge, "module", "list")) == []


@pytest.mark.parametrize("bad", [
    "11111111-2222-4333-8444-55555555555G",
    "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE",
    "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeeE",
    "not-a-uuid",
    "",
    "aaaaaaaabbbb4ccc8dddeeeeeeeeeeee",
])
def test_module_create_invalid_firmware_image(forge, unit, bad):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": bad,
    })
    assert_error(r, "invalid_image")
    assert ok(run(forge, "module", "list")) == []


def test_unit_module_uuids_updated_and_sorted(forge, unit):
    ids = [make_module(forge, unit["uuid"])["uuid"] for _ in range(4)]
    u = ok(run(forge, "unit", "get", unit["uuid"]))
    assert u["module_uuids"] == sorted(ids)
    listed = [x for x in ok(run(forge, "unit", "list")) if x["uuid"] == unit["uuid"]][0]
    assert listed["module_uuids"] == sorted(ids)


def test_module_uuids_only_on_parent_unit(forge):
    u1 = make_unit(forge, "h1")
    u2 = make_unit(forge, "h2")
    m = make_module(forge, u1["uuid"])
    assert ok(run(forge, "unit", "get", u1["uuid"]))["module_uuids"] == [m["uuid"]]
    assert ok(run(forge, "unit", "get", u2["uuid"]))["module_uuids"] == []


# ---------------------------------------------------------------- module list/get

def test_module_list_empty(forge):
    assert ok(run(forge, "module", "list")) == []


def test_module_list_and_get(forge, unit):
    m = make_module(forge, unit["uuid"], component_type="usb", firmware_image=IMG_A)
    listed = ok(run(forge, "module", "list"))
    assert listed == [m]
    assert ok(run(forge, "module", "get", m["uuid"])) == m


def test_module_get_not_found(forge):
    assert_error(run(forge, "module", "get", MISSING_UUID), "not_found")


def test_module_list_ordering(forge):
    units = [make_unit(forge, f"h{i}") for i in range(3)]
    created = []
    for u in reversed(units):
        for _ in range(2):
            created.append(make_module(forge, u["uuid"]))
    listed = ok(run(forge, "module", "list"))
    expected = sorted(created, key=lambda m: (m["unit_uuid"], m["created_at"], m["uuid"]))
    assert listed == expected


def test_module_list_unit_filter(forge):
    u1 = make_unit(forge, "h1")
    u2 = make_unit(forge, "h2")
    a = make_module(forge, u1["uuid"])
    make_module(forge, u2["uuid"])
    assert ok(run(forge, "module", "list", "--unit", u1["uuid"])) == [a]
    assert ok(run(forge, "module", "list", "--unit", MISSING_UUID)) == []


def test_module_list_generic_filters(forge):
    u1 = make_unit(forge, "h1")
    u2 = make_unit(forge, "h2")
    a = make_module(forge, u1["uuid"], component_type="pcie", firmware_image=IMG_A)
    b = make_module(forge, u1["uuid"], component_type="usb")
    c = make_module(forge, u2["uuid"], component_type="pcie")

    def lst(*args):
        return {m["uuid"] for m in ok(run(forge, "module", "list", *args))}

    assert lst("--filter", "component_type=pcie") == {a["uuid"], c["uuid"]}
    assert lst("--filter", "component_type=PCIE") == set()
    assert lst("--filter", "firmware_image=null") == {b["uuid"], c["uuid"]}
    assert lst("--filter", f"firmware_image={IMG_A}") == {a["uuid"]}
    assert lst("--filter", "component_type=pcie", "--filter", "firmware_image=null") == {c["uuid"]}
    assert lst("--unit", u1["uuid"], "--filter", "component_type=pcie") == {a["uuid"]}
    assert lst("--filter", f"unit_uuid={u2['uuid']}") == {c["uuid"]}
    assert lst("--filter", "nonexistent=pcie") == set()


def test_module_list_filter_splits_on_first_equals(forge, unit):
    m = make_module(forge, unit["uuid"], component_type="a=b")
    assert ok(run(forge, "module", "list", "--filter", "component_type=a=b")) == [m]


def test_module_list_filter_without_equals(forge, unit):
    make_module(forge, unit["uuid"])
    assert_error(run(forge, "module", "list", "--filter", "component_type"), "validation_error")


# ---------------------------------------------------------------- flash

def test_flash_with_known_image_success(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    target = make_module(forge, unit["uuid"])
    r = ok(run(forge, "module", "flash", target["uuid"], "--image", IMG_A))
    assert set(r) == MODULE_KEYS
    assert r["uuid"] == target["uuid"]
    assert r["firmware_image"] == IMG_A
    assert r["created_at"] == target["created_at"]
    assert r["component_type"] == target["component_type"]
    assert ok(run(forge, "module", "get", target["uuid"]))["firmware_image"] == IMG_A


def test_flash_reflects_most_recent(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    make_module(forge, unit["uuid"], firmware_image=IMG_B)
    t = make_module(forge, unit["uuid"])
    ok(run(forge, "module", "flash", t["uuid"], "--image", IMG_A))
    ok(run(forge, "module", "flash", t["uuid"], "--image", IMG_B))
    assert ok(run(forge, "module", "get", t["uuid"]))["firmware_image"] == IMG_B


def test_flash_unknown_image_fails(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    t = make_module(forge, unit["uuid"])
    assert_error(run(forge, "module", "flash", t["uuid"], "--image", IMG_UNKNOWN), "flash_failed")
    assert ok(run(forge, "module", "get", t["uuid"]))["firmware_image"] is None


def test_flash_no_known_images(forge, unit):
    t = make_module(forge, unit["uuid"])
    assert_error(run(forge, "module", "flash", t["uuid"], "--image", IMG_A), "flash_failed")


def test_flash_same_image_onto_itself(forge, unit):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    r = ok(run(forge, "module", "flash", m["uuid"], "--image", IMG_A))
    assert r["firmware_image"] == IMG_A


def test_flash_image_no_longer_stored_is_unknown(forge, unit):
    a = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    make_module(forge, unit["uuid"], firmware_image=IMG_B)
    ok(run(forge, "module", "flash", a["uuid"], "--image", IMG_B))
    # IMG_A is no longer stored on any module
    t = make_module(forge, unit["uuid"])
    assert_error(run(forge, "module", "flash", t["uuid"], "--image", IMG_A), "flash_failed")


@pytest.mark.parametrize("bad", [
    "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE",
    "aaaaaaaa-bbbb-4ccc-8ddd-EEEEEEEEEEEE",
    "not-a-uuid",
    "aaaaaaaabbbb4ccc8dddeeeeeeeeeeee",
    "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeeg",
    "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee",
])
def test_flash_invalid_image_format(forge, unit, bad):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    assert_error(run(forge, "module", "flash", m["uuid"], "--image", bad), "invalid_image")
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_flash_invalid_image_precedes_not_found(forge):
    r = run(forge, "module", "flash", MISSING_UUID, "--image", "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE")
    assert_error(r, "invalid_image")


def test_flash_missing_module_with_valid_image(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    assert_error(run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A), "not_found")
    assert_error(run(forge, "module", "flash", MISSING_UUID, "--image", IMG_UNKNOWN), "not_found")


# ---------------------------------------------------------------- tags

@pytest.fixture
def module(forge, unit):
    return make_module(forge, unit["uuid"])


def test_tag_create_returns_tag(forge, module):
    t = make_tag(forge, module["uuid"], "env", "prod")
    assert set(t) == TAG_KEYS
    assert UUID_RE.match(t["uuid"])
    assert t["module_uuid"] == module["uuid"]
    assert t["key"] == "env"
    assert t["value"] == "prod"
    assert TS_RE.match(t["created_at"])


@pytest.mark.parametrize("field", ["module_uuid", "key", "value"])
def test_tag_create_missing_field(forge, module, field):
    payload = {"module_uuid": module["uuid"], "key": "k", "value": "v"}
    del payload[field]
    assert_error(run(forge, "tag", "create", stdin=payload), "validation_error")


@pytest.mark.parametrize("field", ["key", "value"])
def test_tag_create_empty_field(forge, module, field):
    payload = {"module_uuid": module["uuid"], "key": "k", "value": "v"}
    payload[field] = ""
    assert_error(run(forge, "tag", "create", stdin=payload), "validation_error")
    assert ok(run(forge, "tag", "list")) == []


def test_tag_create_unknown_module(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    assert_error(r, "not_found")


def test_tag_create_duplicate_conflict(forge, module):
    first = make_tag(forge, module["uuid"], "env", "prod")
    r = run(forge, "tag", "create", stdin={"module_uuid": module["uuid"], "key": "env", "value": "dev"})
    assert_error(r, "conflict")
    assert ok(run(forge, "tag", "list")) == [first]


def test_tag_key_case_sensitive_and_per_module(forge, unit, module):
    other = make_module(forge, unit["uuid"])
    make_tag(forge, module["uuid"], "env")
    make_tag(forge, module["uuid"], "Env")
    make_tag(forge, other["uuid"], "env")
    assert len(ok(run(forge, "tag", "list"))) == 3


def test_tag_get(forge, module):
    t = make_tag(forge, module["uuid"], "env", "prod")
    assert ok(run(forge, "tag", "get", t["uuid"])) == t


def test_tag_get_not_found(forge):
    assert_error(run(forge, "tag", "get", MISSING_UUID), "not_found")


def test_tag_delete(forge, module):
    t = make_tag(forge, module["uuid"], "env", "prod")
    keep = make_tag(forge, module["uuid"], "role", "x")
    assert ok(run(forge, "tag", "delete", t["uuid"])) == {"deleted": 1}
    assert_error(run(forge, "tag", "get", t["uuid"]), "not_found")
    assert ok(run(forge, "tag", "list")) == [keep]
    assert_error(run(forge, "tag", "delete", t["uuid"]), "not_found")


def test_tag_delete_allows_recreate(forge, module):
    t = make_tag(forge, module["uuid"], "env", "prod")
    ok(run(forge, "tag", "delete", t["uuid"]))
    t2 = make_tag(forge, module["uuid"], "env", "dev")
    assert t2["value"] == "dev"


def test_tag_delete_not_found(forge):
    assert_error(run(forge, "tag", "delete", MISSING_UUID), "not_found")


def test_tag_list_empty(forge):
    assert ok(run(forge, "tag", "list")) == []


def test_tag_list_ordering_and_filters(forge, unit):
    m1 = make_module(forge, unit["uuid"])
    m2 = make_module(forge, unit["uuid"])
    tags = []
    for m in (m2, m1):
        for k in ("zeta", "Alpha", "beta"):
            tags.append(make_tag(forge, m["uuid"], k, f"{k}-val"))
    listed = ok(run(forge, "tag", "list"))
    assert listed == sorted(tags, key=lambda t: (t["module_uuid"], t["key"], t["uuid"]))

    by_mod = ok(run(forge, "tag", "list", "--module", m1["uuid"]))
    assert [t["key"] for t in by_mod] == ["Alpha", "beta", "zeta"]
    assert all(t["module_uuid"] == m1["uuid"] for t in by_mod)

    by_key = ok(run(forge, "tag", "list", "--key", "beta"))
    assert [t["module_uuid"] for t in by_key] == sorted([m1["uuid"], m2["uuid"]])
    assert ok(run(forge, "tag", "list", "--key", "BETA")) == []

    both = ok(run(forge, "tag", "list", "--module", m2["uuid"], "--key", "zeta"))
    assert len(both) == 1 and both[0]["module_uuid"] == m2["uuid"] and both[0]["key"] == "zeta"
    assert ok(run(forge, "tag", "list", "--module", MISSING_UUID)) == []


@pytest.mark.parametrize("args", [
    (),
    (MISSING_UUID,),
    ("some-uuid", "--key", "k"),
])
def test_tag_update_unknown_command(forge, module, args):
    t = make_tag(forge, module["uuid"], "env", "prod")
    assert_error(run(forge, "tag", "update", *args), "unknown_command")
    assert_error(run(forge, "tag", "update", t["uuid"]), "unknown_command")
    assert ok(run(forge, "tag", "get", t["uuid"])) == t
