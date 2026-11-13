import re

import pytest

from conftest import assert_error

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MODULE_KEYS = {"uuid", "unit_uuid", "component_type", "firmware_image", "created_at"}
TAG_KEYS = {"uuid", "module_uuid", "key", "value", "created_at"}
MISSING_UUID = "00000000-0000-4000-8000-000000000000"
IMG_A = "11111111-2222-4333-8444-555555555555"
IMG_B = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
IMG_UNKNOWN = "99999999-9999-4999-8999-999999999999"


def unit_ok(forge, host="h1", category="gpu"):
    r = forge.run(
        "unit", "create",
        stdin={"category": category, "manufacturer": "acme", "host": host, "capacity": 4},
    )
    assert r.returncode == 0, r
    return r.json


def module_create(forge, payload):
    return forge.run("module", "create", stdin=payload)


def module_ok(forge, unit_uuid, component_type="pcie", firmware_image=None, include_fw=True):
    p = {"unit_uuid": unit_uuid, "component_type": component_type}
    if include_fw:
        p["firmware_image"] = firmware_image
    r = module_create(forge, p)
    assert r.returncode == 0, r
    assert isinstance(r.json, dict), r
    return r.json


def module_list(forge, *args):
    r = forge.run("module", "list", *args)
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    return r.json


def tag_create(forge, payload):
    return forge.run("tag", "create", stdin=payload)


def tag_ok(forge, module_uuid, key, value):
    r = tag_create(forge, {"module_uuid": module_uuid, "key": key, "value": value})
    assert r.returncode == 0, r
    assert isinstance(r.json, dict), r
    return r.json


def tag_list(forge, *args):
    r = forge.run("tag", "list", *args)
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    return r.json


def mod_order(m):
    return (m["unit_uuid"], m["created_at"], m["uuid"])


def tag_order(t):
    return (t["module_uuid"], t["key"], t["uuid"])


# ---------------------------------------------------------------- module create

def test_module_create_returns_full_record(forge):
    u = unit_ok(forge)
    m = module_ok(forge, u["uuid"], component_type="pcie", include_fw=False)
    assert set(m.keys()) == MODULE_KEYS, m
    assert UUID_RE.match(m["uuid"]), m
    assert TS_RE.match(m["created_at"]), m
    assert m["unit_uuid"] == u["uuid"]
    assert m["component_type"] == "pcie"
    assert m["firmware_image"] is None


def test_module_create_with_firmware_image(forge):
    u = unit_ok(forge)
    m = module_ok(forge, u["uuid"], firmware_image=IMG_A)
    assert m["firmware_image"] == IMG_A


def test_module_create_explicit_null_firmware(forge):
    u = unit_ok(forge)
    m = module_ok(forge, u["uuid"], firmware_image=None)
    assert m["firmware_image"] is None


def test_module_create_updates_unit_module_uuids_sorted(forge):
    u = unit_ok(forge)
    ids = [module_ok(forge, u["uuid"])["uuid"] for _ in range(3)]
    r = forge.run("unit", "get", u["uuid"])
    assert r.returncode == 0, r
    assert r.json["module_uuids"] == sorted(ids), r
    other = unit_ok(forge, host="h2")
    r = forge.run("unit", "get", other["uuid"])
    assert r.json["module_uuids"] == []


def test_module_create_missing_unit_not_found(forge):
    r = module_create(forge, {"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    assert_error(r, "not_found")


@pytest.mark.parametrize("payload", [
    {},
    {"component_type": "pcie"},
])
def test_module_create_missing_unit_uuid_validation(forge, payload):
    assert_error(module_create(forge, payload), "validation_error")
    assert module_list(forge) == []


@pytest.mark.parametrize("ctype", ["__missing__", "", None, 5, ["pcie"]])
def test_module_create_bad_component_type(forge, ctype):
    u = unit_ok(forge)
    p = {"unit_uuid": u["uuid"]}
    if ctype != "__missing__":
        p["component_type"] = ctype
    assert_error(module_create(forge, p), "validation_error")
    assert module_list(forge) == []


@pytest.mark.parametrize("img", [
    "not-a-uuid",
    IMG_B.upper(),
    "AAAAAAAA-bbbb-4ccc-8ddd-eeeeeeeeeeee",
    "11111111222243338444555555555555",
    "",
    "11111111-2222-4333-8444-55555555555",
])
def test_module_create_invalid_firmware_image(forge, img):
    u = unit_ok(forge)
    r = module_create(forge, {"unit_uuid": u["uuid"], "component_type": "pcie",
                              "firmware_image": img})
    assert_error(r, "invalid_image")
    assert module_list(forge) == []


# ---------------------------------------------------------------- module get / list

def test_module_get_roundtrip(forge):
    u = unit_ok(forge)
    m = module_ok(forge, u["uuid"], firmware_image=IMG_A)
    r = forge.run("module", "get", m["uuid"])
    assert r.returncode == 0, r
    assert r.json == m


def test_module_get_missing(forge):
    assert_error(forge.run("module", "get", MISSING_UUID), "not_found")


def test_module_list_empty(forge):
    assert module_list(forge) == []


def test_module_list_ordering(forge):
    u1 = unit_ok(forge, host="a")
    u2 = unit_ok(forge, host="b")
    created = []
    for u in (u2, u1, u2, u1, u2):
        created.append(module_ok(forge, u["uuid"]))
    got = module_list(forge)
    assert len(got) == 5
    assert got == sorted(created, key=mod_order)
    for m in got:
        assert set(m.keys()) == MODULE_KEYS


def test_module_list_filter_unit(forge):
    u1 = unit_ok(forge, host="a")
    u2 = unit_ok(forge, host="b")
    a = [module_ok(forge, u1["uuid"]) for _ in range(2)]
    module_ok(forge, u2["uuid"])
    got = module_list(forge, "--unit", u1["uuid"])
    assert got == sorted(a, key=mod_order)
    assert module_list(forge, "--unit", MISSING_UUID) == []


def test_module_list_generic_filters(forge):
    u1 = unit_ok(forge, host="a")
    u2 = unit_ok(forge, host="b")
    m1 = module_ok(forge, u1["uuid"], component_type="pcie", firmware_image=IMG_A)
    m2 = module_ok(forge, u1["uuid"], component_type="usb")
    m3 = module_ok(forge, u2["uuid"], component_type="pcie")
    ids = lambda ms: sorted(m["uuid"] for m in ms)  # noqa: E731
    assert ids(module_list(forge, "--filter", "component_type=pcie")) == ids([m1, m3])
    assert ids(module_list(forge, "--filter", "component_type=PCIE")) == []
    assert ids(module_list(forge, "--filter", "firmware_image=null")) == ids([m2, m3])
    assert ids(module_list(forge, "--filter", f"firmware_image={IMG_A}")) == ids([m1])
    assert module_list(forge, "--filter", "nosuchfield=x") == []
    # conjunctive composition
    assert ids(module_list(forge, "--filter", "component_type=pcie",
                           "--filter", "firmware_image=null")) == ids([m3])
    assert ids(module_list(forge, "--unit", u1["uuid"],
                           "--filter", "component_type=pcie")) == ids([m1])
    assert ids(module_list(forge, "--filter", f"unit_uuid={u2['uuid']}")) == ids([m3])


def test_module_list_filter_split_on_first_equals(forge):
    u = unit_ok(forge)
    m = module_ok(forge, u["uuid"], component_type="a=b")
    module_ok(forge, u["uuid"], component_type="a")
    got = module_list(forge, "--filter", "component_type=a=b")
    assert [x["uuid"] for x in got] == [m["uuid"]]


def test_module_list_malformed_filter(forge):
    u = unit_ok(forge)
    module_ok(forge, u["uuid"])
    assert_error(forge.run("module", "list", "--filter", "component_type"),
                 "validation_error")


# ---------------------------------------------------------------- flash

def test_flash_success_with_known_image(forge):
    u = unit_ok(forge)
    module_ok(forge, u["uuid"], firmware_image=IMG_A)
    target = module_ok(forge, u["uuid"])
    r = forge.run("module", "flash", target["uuid"], "--image", IMG_A)
    assert r.returncode == 0, r
    assert set(r.json.keys()) == MODULE_KEYS
    assert r.json["firmware_image"] == IMG_A
    assert r.json["uuid"] == target["uuid"]
    assert r.json["unit_uuid"] == target["unit_uuid"]
    assert r.json["component_type"] == target["component_type"]
    assert r.json["created_at"] == target["created_at"]
    g = forge.run("module", "get", target["uuid"])
    assert g.json["firmware_image"] == IMG_A


def test_flash_reflects_most_recent(forge):
    u = unit_ok(forge)
    module_ok(forge, u["uuid"], firmware_image=IMG_A)
    module_ok(forge, u["uuid"], firmware_image=IMG_B)
    t = module_ok(forge, u["uuid"])
    assert forge.run("module", "flash", t["uuid"], "--image", IMG_A).returncode == 0
    r = forge.run("module", "flash", t["uuid"], "--image", IMG_B)
    assert r.returncode == 0, r
    assert r.json["firmware_image"] == IMG_B
    assert forge.run("module", "get", t["uuid"]).json["firmware_image"] == IMG_B


def test_flash_same_image_on_self(forge):
    u = unit_ok(forge)
    m = module_ok(forge, u["uuid"], firmware_image=IMG_A)
    r = forge.run("module", "flash", m["uuid"], "--image", IMG_A)
    assert r.returncode == 0, r
    assert r.json == m


def test_flash_unknown_image_fails(forge):
    u = unit_ok(forge)
    module_ok(forge, u["uuid"], firmware_image=IMG_A)
    t = module_ok(forge, u["uuid"])
    assert_error(forge.run("module", "flash", t["uuid"], "--image", IMG_UNKNOWN),
                 "flash_failed")
    assert forge.run("module", "get", t["uuid"]).json["firmware_image"] is None


def test_flash_failed_with_no_images_at_all(forge):
    u = unit_ok(forge)
    t = module_ok(forge, u["uuid"])
    assert_error(forge.run("module", "flash", t["uuid"], "--image", IMG_A), "flash_failed")


def test_flash_failed_preserves_previous_image(forge):
    u = unit_ok(forge)
    t = module_ok(forge, u["uuid"], firmware_image=IMG_A)
    assert_error(forge.run("module", "flash", t["uuid"], "--image", IMG_UNKNOWN),
                 "flash_failed")
    assert forge.run("module", "get", t["uuid"]).json["firmware_image"] == IMG_A


@pytest.mark.parametrize("img", [
    IMG_B.upper(),
    "11111111-2222-4333-8444-55555555555A",
    "garbage",
    "",
    "11111111-2222-4333-8444-5555555555555",
])
def test_flash_invalid_image_format(forge, img):
    u = unit_ok(forge)
    t = module_ok(forge, u["uuid"], firmware_image=IMG_A)
    assert_error(forge.run("module", "flash", t["uuid"], "--image", img), "invalid_image")
    assert forge.run("module", "get", t["uuid"]).json["firmware_image"] == IMG_A


def test_flash_invalid_image_beats_not_found(forge):
    assert_error(forge.run("module", "flash", MISSING_UUID, "--image", "BAD"),
                 "invalid_image")
    assert_error(forge.run("module", "flash", MISSING_UUID, "--image", IMG_B.upper()),
                 "invalid_image")


def test_flash_missing_module_not_found(forge):
    # well-formed but unknown image + missing module -> not_found (module check first)
    assert_error(forge.run("module", "flash", MISSING_UUID, "--image", IMG_UNKNOWN),
                 "not_found")
    u = unit_ok(forge)
    module_ok(forge, u["uuid"], firmware_image=IMG_A)
    assert_error(forge.run("module", "flash", MISSING_UUID, "--image", IMG_A), "not_found")


# ---------------------------------------------------------------- tags

@pytest.fixture
def mod(forge):
    u = unit_ok(forge)
    return module_ok(forge, u["uuid"])


def test_tag_create_returns_record(forge, mod):
    t = tag_ok(forge, mod["uuid"], "env", "prod")
    assert set(t.keys()) == TAG_KEYS, t
    assert UUID_RE.match(t["uuid"]), t
    assert TS_RE.match(t["created_at"]), t
    assert t["module_uuid"] == mod["uuid"]
    assert t["key"] == "env"
    assert t["value"] == "prod"


def test_tag_get_roundtrip(forge, mod):
    t = tag_ok(forge, mod["uuid"], "env", "prod")
    r = forge.run("tag", "get", t["uuid"])
    assert r.returncode == 0, r
    assert r.json == t


def test_tag_get_missing(forge):
    assert_error(forge.run("tag", "get", MISSING_UUID), "not_found")


@pytest.mark.parametrize("drop,override", [
    ("module_uuid", None), ("key", None), ("value", None),
    (None, ("key", "")), (None, ("value", "")), (None, ("module_uuid", "")),
    (None, ("key", None)), (None, ("value", 3)),
])
def test_tag_create_validation(forge, mod, drop, override):
    p = {"module_uuid": mod["uuid"], "key": "k", "value": "v"}
    if drop:
        del p[drop]
    if override:
        p[override[0]] = override[1]
    assert_error(tag_create(forge, p), "validation_error")
    assert tag_list(forge) == []


def test_tag_create_missing_module(forge):
    r = tag_create(forge, {"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    assert_error(r, "not_found")


def test_tag_create_conflict(forge, mod):
    tag_ok(forge, mod["uuid"], "env", "prod")
    assert_error(tag_create(forge, {"module_uuid": mod["uuid"], "key": "env", "value": "x"}),
                 "conflict")
    assert len(tag_list(forge)) == 1


def test_tag_key_case_sensitive_and_per_module(forge, mod):
    tag_ok(forge, mod["uuid"], "env", "prod")
    tag_ok(forge, mod["uuid"], "ENV", "prod")
    other = module_ok(forge, mod["unit_uuid"])
    tag_ok(forge, other["uuid"], "env", "prod")
    assert len(tag_list(forge)) == 3


def test_tag_list_order_and_filters(forge):
    u = unit_ok(forge)
    m1 = module_ok(forge, u["uuid"])
    m2 = module_ok(forge, u["uuid"])
    created = [
        tag_ok(forge, m2["uuid"], "zeta", "1"),
        tag_ok(forge, m1["uuid"], "beta", "2"),
        tag_ok(forge, m2["uuid"], "alpha", "3"),
        tag_ok(forge, m1["uuid"], "alpha", "4"),
        tag_ok(forge, m1["uuid"], "Alpha", "5"),
    ]
    got = tag_list(forge)
    assert got == sorted(created, key=tag_order)
    for t in got:
        assert set(t.keys()) == TAG_KEYS
    assert tag_list(forge, "--module", m1["uuid"]) == sorted(
        [t for t in created if t["module_uuid"] == m1["uuid"]], key=tag_order)
    assert tag_list(forge, "--key", "alpha") == sorted(
        [t for t in created if t["key"] == "alpha"], key=tag_order)
    both = tag_list(forge, "--module", m2["uuid"], "--key", "alpha")
    assert [t["value"] for t in both] == ["3"]
    assert tag_list(forge, "--key", "ALPHA") == []
    assert tag_list(forge, "--module", MISSING_UUID) == []


def test_tag_list_empty(forge):
    assert tag_list(forge) == []


def test_tag_delete(forge, mod):
    t = tag_ok(forge, mod["uuid"], "env", "prod")
    keep = tag_ok(forge, mod["uuid"], "zone", "a")
    r = forge.run("tag", "delete", t["uuid"])
    assert r.returncode == 0, r
    assert r.json == {"deleted": 1}
    assert_error(forge.run("tag", "get", t["uuid"]), "not_found")
    assert tag_list(forge) == [keep]
    assert_error(forge.run("tag", "delete", t["uuid"]), "not_found")
    # key can be reused after deletion
    tag_ok(forge, mod["uuid"], "env", "dev")


def test_tag_delete_missing(forge):
    assert_error(forge.run("tag", "delete", MISSING_UUID), "not_found")


@pytest.mark.parametrize("args", [[], ["x"], ["--value", "v"]])
def test_tag_update_unknown_command(forge, mod, args):
    t = tag_ok(forge, mod["uuid"], "env", "prod")
    a = [t["uuid"]] + args if args != [] else []
    r = forge.run("tag", "update", *a)
    assert_error(r, "unknown_command")
    assert forge.run("tag", "get", t["uuid"]).json == t
