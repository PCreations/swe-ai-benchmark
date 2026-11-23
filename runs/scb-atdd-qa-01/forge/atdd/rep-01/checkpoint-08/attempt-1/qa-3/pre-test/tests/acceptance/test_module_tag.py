"""Acceptance tests for modules (create/list/get/flash) and tags (create/list/get/delete)."""
import json
import re
import subprocess
import sys

import pytest

from conftest import FORGE, Result

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MODULE_KEYS = {"uuid", "unit_uuid", "component_type", "firmware_image", "created_at"}
TAG_KEYS = {"uuid", "module_uuid", "key", "value", "created_at"}
MISSING = "00000000-0000-4000-8000-000000000000"
IMG_A = "aaaaaaaa-1111-4222-8333-444444444444"
IMG_B = "bbbbbbbb-5555-4666-8777-888888888888"
IMG_UNKNOWN = "cccccccc-9999-4999-8999-999999999999"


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


def mk_unit(cli, host="h1"):
    res = cli("unit", "create", stdin={"category": "gpu", "manufacturer": "acme", "host": host, "capacity": 4})
    assert res.code == 0, res
    return res.json


def mk_module(cli, unit_uuid, component_type="pcie", **extra):
    payload = {"unit_uuid": unit_uuid, "component_type": component_type}
    payload.update(extra)
    res = cli("module", "create", stdin=payload)
    assert res.code == 0, res
    return res.json


def mk_tag(cli, module_uuid, key, value="v"):
    res = cli("tag", "create", stdin={"module_uuid": module_uuid, "key": key, "value": value})
    assert res.code == 0, res
    return res.json


def ok_list(res):
    assert res.code == 0, res
    assert isinstance(res.json, list), res
    return res.json


def module_order(m):
    return (m["unit_uuid"], m["created_at"], m["uuid"])


def tag_order(t):
    return (t["module_uuid"], t["key"], t["uuid"])


# ================================================================ module create


def test_module_create_returns_full_object(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"], "pcie")
    assert set(m) == MODULE_KEYS
    assert UUID_RE.match(m["uuid"])
    assert TS_RE.match(m["created_at"])
    assert m["unit_uuid"] == u["uuid"]
    assert m["component_type"] == "pcie"
    assert m["firmware_image"] is None


def test_module_create_with_firmware_image(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    assert m["firmware_image"] == IMG_A


def test_module_create_with_explicit_null_image(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"], firmware_image=None)
    assert m["firmware_image"] is None


def test_module_create_missing_unit_not_found(cli):
    res = cli("module", "create", stdin={"unit_uuid": MISSING, "component_type": "pcie"})
    assert_error(res, "not_found")
    assert ok_list(cli("module", "list")) == []


@pytest.mark.parametrize(
    "payload_extra",
    [
        {},
        {"component_type": ""},
        {"component_type": 5},
        {"component_type": None},
    ],
)
def test_module_create_bad_component_type(cli, payload_extra):
    u = mk_unit(cli)
    payload = {"unit_uuid": u["uuid"], **payload_extra}
    res = cli("module", "create", stdin=payload)
    assert_error(res, "validation_error")
    assert ok_list(cli("module", "list")) == []


def test_module_create_missing_unit_uuid_validation_error(cli):
    res = cli("module", "create", stdin={"component_type": "pcie"})
    assert_error(res, "validation_error")


@pytest.mark.parametrize(
    "image",
    [
        "AAAAAAAA-1111-4222-8333-444444444444",
        "Aaaaaaaa-1111-4222-8333-444444444444",
        "not-a-uuid",
        "",
        "aaaaaaaa11114222833344444444444",
        "gggggggg-1111-4222-8333-444444444444",
    ],
)
def test_module_create_invalid_image(cli, image):
    u = mk_unit(cli)
    res = cli("module", "create", stdin={"unit_uuid": u["uuid"], "component_type": "pcie", "firmware_image": image})
    assert_error(res, "invalid_image")
    assert ok_list(cli("module", "list")) == []


def test_module_create_updates_unit_module_uuids_sorted(cli):
    u = mk_unit(cli)
    other = mk_unit(cli, host="h2")
    ids = [mk_module(cli, u["uuid"])["uuid"] for _ in range(4)]
    mk_module(cli, other["uuid"])
    got = cli("unit", "get", u["uuid"])
    assert got.code == 0, got
    assert got.json["module_uuids"] == sorted(ids)


# ================================================================ module list / get


def test_module_list_empty(cli):
    assert ok_list(cli("module", "list")) == []


def test_module_list_ordering(cli):
    u1 = mk_unit(cli)
    u2 = mk_unit(cli, host="h2")
    created = []
    for i in range(3):
        created.append(mk_module(cli, u2["uuid"], f"t{i}"))
        created.append(mk_module(cli, u1["uuid"], f"t{i}"))
    listed = ok_list(cli("module", "list"))
    assert len(listed) == 6
    for m in listed:
        assert set(m) == MODULE_KEYS
    assert listed == sorted(created, key=module_order)


def test_module_list_unit_filter(cli):
    u1 = mk_unit(cli)
    u2 = mk_unit(cli, host="h2")
    a = mk_module(cli, u1["uuid"])
    mk_module(cli, u2["uuid"])
    b = mk_module(cli, u1["uuid"])
    listed = ok_list(cli("module", "list", "--unit", u1["uuid"]))
    assert listed == sorted([a, b], key=module_order)
    assert ok_list(cli("module", "list", "--unit", MISSING)) == []


def test_module_list_generic_filter_string(cli):
    u = mk_unit(cli)
    a = mk_module(cli, u["uuid"], "pcie")
    mk_module(cli, u["uuid"], "usb")
    mk_module(cli, u["uuid"], "PCIE")
    assert ok_list(cli("module", "list", "--filter", "component_type=pcie")) == [a]


def test_module_list_generic_filter_null(cli):
    u = mk_unit(cli)
    a = mk_module(cli, u["uuid"], "pcie")
    b = mk_module(cli, u["uuid"], "pcie", firmware_image=IMG_A)
    assert ok_list(cli("module", "list", "--filter", "firmware_image=null")) == [a]
    assert ok_list(cli("module", "list", "--filter", f"firmware_image={IMG_A}")) == [b]


def test_module_list_generic_filter_unknown_field(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"])
    assert ok_list(cli("module", "list", "--filter", "nosuchfield=x")) == []


def test_module_list_filter_splits_on_first_equals(cli):
    u = mk_unit(cli)
    a = mk_module(cli, u["uuid"], "a=b")
    mk_module(cli, u["uuid"], "a")
    assert ok_list(cli("module", "list", "--filter", "component_type=a=b")) == [a]


def test_module_list_filters_compose(cli):
    u1 = mk_unit(cli)
    u2 = mk_unit(cli, host="h2")
    a = mk_module(cli, u1["uuid"], "pcie", firmware_image=IMG_A)
    mk_module(cli, u1["uuid"], "pcie")
    mk_module(cli, u1["uuid"], "usb", firmware_image=IMG_A)
    mk_module(cli, u2["uuid"], "pcie", firmware_image=IMG_A)
    listed = ok_list(
        cli(
            "module", "list",
            "--unit", u1["uuid"],
            "--filter", "component_type=pcie",
            "--filter", f"firmware_image={IMG_A}",
        )
    )
    assert listed == [a]


def test_module_list_malformed_filter(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"])
    res = cli("module", "list", "--filter", "component_type")
    assert_error(res, "validation_error")


def test_module_get(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"], "usb", firmware_image=IMG_B)
    res = cli("module", "get", m["uuid"])
    assert res.code == 0, res
    assert res.json == m


def test_module_get_not_found(cli):
    assert_error(cli("module", "get", MISSING), "not_found")


# ================================================================ module flash


def test_flash_success_with_known_image(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    target = mk_module(cli, u["uuid"])
    res = cli("module", "flash", target["uuid"], "--image", IMG_A)
    assert res.code == 0, res
    assert set(res.json) == MODULE_KEYS
    assert res.json["firmware_image"] == IMG_A
    assert res.json["uuid"] == target["uuid"]
    assert res.json["unit_uuid"] == target["unit_uuid"]
    assert res.json["component_type"] == target["component_type"]
    assert res.json["created_at"] == target["created_at"]
    got = cli("module", "get", target["uuid"])
    assert got.json["firmware_image"] == IMG_A


def test_flash_reflects_most_recent(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    mk_module(cli, u["uuid"], firmware_image=IMG_B)
    target = mk_module(cli, u["uuid"])
    assert cli("module", "flash", target["uuid"], "--image", IMG_A).code == 0
    res = cli("module", "flash", target["uuid"], "--image", IMG_B)
    assert res.code == 0, res
    assert res.json["firmware_image"] == IMG_B
    assert cli("module", "get", target["uuid"]).json["firmware_image"] == IMG_B


def test_flash_unknown_image_fails(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    target = mk_module(cli, u["uuid"])
    res = cli("module", "flash", target["uuid"], "--image", IMG_UNKNOWN)
    assert_error(res, "flash_failed")
    assert cli("module", "get", target["uuid"]).json["firmware_image"] is None


def test_flash_failed_keeps_previous_image(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    res = cli("module", "flash", target["uuid"], "--image", IMG_UNKNOWN)
    assert_error(res, "flash_failed")
    assert cli("module", "get", target["uuid"]).json["firmware_image"] == IMG_A


def test_flash_no_known_images_fails(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"])
    assert_error(cli("module", "flash", target["uuid"], "--image", IMG_A), "flash_failed")


def test_flash_missing_module_not_found(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    assert_error(cli("module", "flash", MISSING, "--image", IMG_A), "not_found")
    assert_error(cli("module", "flash", MISSING, "--image", IMG_UNKNOWN), "not_found")


@pytest.mark.parametrize(
    "image",
    [
        "AAAAAAAA-1111-4222-8333-444444444444",
        "aaaaaaaA-1111-4222-8333-444444444444",
        "garbage",
        "aaaaaaaa-1111-4222-8333-44444444444",
        "{aaaaaaaa-1111-4222-8333-444444444444}",
    ],
)
def test_flash_invalid_image_format(cli, image):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    assert_error(cli("module", "flash", target["uuid"], "--image", image), "invalid_image")
    assert cli("module", "get", target["uuid"]).json["firmware_image"] == IMG_A


def test_flash_invalid_image_precedes_not_found(cli):
    assert_error(cli("module", "flash", MISSING, "--image", "NOT-A-UUID"), "invalid_image")
    assert_error(
        cli("module", "flash", MISSING, "--image", "AAAAAAAA-1111-4222-8333-444444444444"),
        "invalid_image",
    )


# ================================================================ tags


@pytest.fixture
def module(cli):
    u = mk_unit(cli)
    return mk_module(cli, u["uuid"])


def test_tag_create(cli, module):
    t = mk_tag(cli, module["uuid"], "env", "prod")
    assert set(t) == TAG_KEYS
    assert UUID_RE.match(t["uuid"])
    assert TS_RE.match(t["created_at"])
    assert t["module_uuid"] == module["uuid"]
    assert t["key"] == "env"
    assert t["value"] == "prod"


@pytest.mark.parametrize("field", ["module_uuid", "key", "value"])
def test_tag_create_missing_field(cli, module, field):
    payload = {"module_uuid": module["uuid"], "key": "k", "value": "v"}
    del payload[field]
    assert_error(cli("tag", "create", stdin=payload), "validation_error")
    assert ok_list(cli("tag", "list")) == []


@pytest.mark.parametrize("field", ["key", "value"])
def test_tag_create_empty_field(cli, module, field):
    payload = {"module_uuid": module["uuid"], "key": "k", "value": "v"}
    payload[field] = ""
    assert_error(cli("tag", "create", stdin=payload), "validation_error")
    assert ok_list(cli("tag", "list")) == []


def test_tag_create_missing_module(cli):
    res = cli("tag", "create", stdin={"module_uuid": MISSING, "key": "k", "value": "v"})
    assert_error(res, "not_found")


def test_tag_create_conflict(cli, module):
    mk_tag(cli, module["uuid"], "env", "prod")
    res = cli("tag", "create", stdin={"module_uuid": module["uuid"], "key": "env", "value": "dev"})
    assert_error(res, "conflict")
    tags = ok_list(cli("tag", "list"))
    assert len(tags) == 1 and tags[0]["value"] == "prod"


def test_tag_key_case_sensitive_and_per_module(cli, module):
    other = mk_module(cli, module["unit_uuid"])
    mk_tag(cli, module["uuid"], "env")
    mk_tag(cli, module["uuid"], "ENV")
    mk_tag(cli, other["uuid"], "env")
    assert len(ok_list(cli("tag", "list"))) == 3


def test_tag_list_ordering_and_filters(cli, module):
    other = mk_module(cli, module["unit_uuid"])
    created = [
        mk_tag(cli, module["uuid"], "zeta"),
        mk_tag(cli, other["uuid"], "alpha"),
        mk_tag(cli, module["uuid"], "alpha"),
        mk_tag(cli, other["uuid"], "mid"),
        mk_tag(cli, module["uuid"], "Mid"),
    ]
    listed = ok_list(cli("tag", "list"))
    for t in listed:
        assert set(t) == TAG_KEYS
    assert listed == sorted(created, key=tag_order)

    by_mod = ok_list(cli("tag", "list", "--module", module["uuid"]))
    assert by_mod == sorted([t for t in created if t["module_uuid"] == module["uuid"]], key=tag_order)

    by_key = ok_list(cli("tag", "list", "--key", "alpha"))
    assert by_key == sorted([t for t in created if t["key"] == "alpha"], key=tag_order)

    assert ok_list(cli("tag", "list", "--key", "mid")) == [created[3]]
    assert ok_list(cli("tag", "list", "--module", other["uuid"], "--key", "alpha")) == [created[1]]
    assert ok_list(cli("tag", "list", "--module", other["uuid"], "--key", "zeta")) == []


def test_tag_get(cli, module):
    t = mk_tag(cli, module["uuid"], "env", "prod")
    res = cli("tag", "get", t["uuid"])
    assert res.code == 0, res
    assert res.json == t


def test_tag_get_not_found(cli):
    assert_error(cli("tag", "get", MISSING), "not_found")


def test_tag_delete(cli, module):
    t = mk_tag(cli, module["uuid"], "env", "prod")
    keep = mk_tag(cli, module["uuid"], "role", "x")
    res = cli("tag", "delete", t["uuid"])
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    assert_error(cli("tag", "get", t["uuid"]), "not_found")
    assert ok_list(cli("tag", "list")) == [keep]
    assert_error(cli("tag", "delete", t["uuid"]), "not_found")
    # key can be reused after deletion
    mk_tag(cli, module["uuid"], "env", "dev")


def test_tag_delete_not_found(cli):
    assert_error(cli("tag", "delete", MISSING), "not_found")


@pytest.mark.parametrize("args", [[], [MISSING], [MISSING, "--value", "x"]])
def test_tag_update_unknown_command(cli, module, args):
    t = mk_tag(cli, module["uuid"], "env", "prod")
    res = cli("tag", "update", *args, stdin={"value": "x"})
    assert_error(res, "unknown_command")
    res = cli("tag", "update", t["uuid"], stdin={"value": "x"})
    assert_error(res, "unknown_command")
    assert cli("tag", "get", t["uuid"]).json["value"] == "prod"
