import json
import re
import subprocess
import sys

import pytest

from conftest import FORGE, legacy_view

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MISSING = "00000000-0000-4000-8000-000000000000"
IMG1 = "aaaaaaaa-1111-4111-8111-111111111111"
IMG2 = "bbbbbbbb-2222-4222-8222-222222222222"
IMG_UNKNOWN = "cccccccc-3333-4333-8333-333333333333"
MODULE_KEYS = {"uuid", "unit_uuid", "component_type", "firmware_image", "created_at"}
TAG_KEYS = {"uuid", "module_uuid", "key", "value", "created_at"}


class R:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.raw = json.loads(proc.stdout)
            self.json = legacy_view(self.raw)
        except (ValueError, TypeError):
            self.raw = None
            self.json = None

    def __repr__(self):
        return f"R(code={self.code}, stdout={self.stdout!r}, stderr={self.stderr!r})"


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
        return R(proc)

    return run


def assert_error(r, category):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r


def make_unit(cli, host="h1"):
    r = cli(
        "unit",
        "create",
        stdin={"category": "c", "manufacturer": "m", "host": host, "capacity": 1},
    )
    assert r.code == 0, r
    return r.json["uuid"]


def make_module(cli, unit, component_type="i2c", firmware_image=None, include_fw=True):
    body = {"unit_uuid": unit, "component_type": component_type}
    if include_fw:
        body["firmware_image"] = firmware_image
    r = cli("module", "create", stdin=body)
    assert r.code == 0, r
    return r.json


def make_tag(cli, module, key, value="v"):
    r = cli("tag", "create", stdin={"module_uuid": module, "key": key, "value": value})
    assert r.code == 0, r
    return r.json


def module_sort_key(m):
    return (m["unit_uuid"], m["created_at"], m["uuid"])


def tag_sort_key(t):
    return (t["module_uuid"], t["key"], t["uuid"])


# ---------------- module create ----------------


def test_module_create_returns_full_object(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit, "spi", IMG1)
    assert set(m.keys()) == MODULE_KEYS
    assert UUID_RE.match(m["uuid"])
    assert m["unit_uuid"] == unit
    assert m["component_type"] == "spi"
    assert m["firmware_image"] == IMG1
    assert TS_RE.match(m["created_at"])


def test_module_create_without_firmware_is_null(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit, include_fw=False)
    assert m["firmware_image"] is None
    m2 = make_module(cli, unit, firmware_image=None)
    assert m2["firmware_image"] is None
    assert m["uuid"] != m2["uuid"]


def test_module_create_updates_unit_module_uuids_sorted(cli):
    unit = make_unit(cli)
    other = make_unit(cli, host="h2")
    ids = [make_module(cli, unit)["uuid"] for _ in range(4)]
    make_module(cli, other)
    r = cli("unit", "get", unit)
    assert r.code == 0, r
    assert r.json["module_uuids"] == sorted(ids)
    r = cli("unit", "list")
    assert r.code == 0, r
    u = next(x for x in r.json if x["uuid"] == unit)
    assert u["module_uuids"] == sorted(ids)


def test_module_create_nonexistent_unit(cli):
    make_unit(cli)
    r = cli("module", "create", stdin={"unit_uuid": MISSING, "component_type": "i2c"})
    assert_error(r, "not_found")
    r = cli("module", "list")
    assert r.code == 0, r
    assert r.json == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"component_type": "i2c"},
        {"unit_uuid": "UNIT"},
        {"unit_uuid": "UNIT", "component_type": ""},
        {"unit_uuid": "UNIT", "component_type": 5},
        {"unit_uuid": "UNIT", "component_type": None},
    ],
)
def test_module_create_validation_error(cli, body):
    unit = make_unit(cli)
    body = {k: (unit if v == "UNIT" else v) for k, v in body.items()}
    r = cli("module", "create", stdin=body)
    assert_error(r, "validation_error")
    r = cli("module", "list")
    assert r.code == 0, r
    assert r.json == []


@pytest.mark.parametrize(
    "image",
    [
        "AAAAAAAA-1111-4111-8111-111111111111",
        "Aaaaaaaa-1111-4111-8111-111111111111",
        "not-a-uuid",
        "aaaaaaaa11114111811111111111111",
        "aaaaaaaa-1111-4111-8111-11111111111",
        "gggggggg-1111-4111-8111-111111111111",
        "",
    ],
)
def test_module_create_invalid_firmware_image(cli, image):
    unit = make_unit(cli)
    r = cli(
        "module",
        "create",
        stdin={"unit_uuid": unit, "component_type": "i2c", "firmware_image": image},
    )
    assert_error(r, "invalid_image")


# ---------------- module get / list ----------------


def test_module_get(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit, "uart", IMG1)
    r = cli("module", "get", m["uuid"])
    assert r.code == 0, r
    assert r.json == m


def test_module_get_nonexistent(cli):
    r = cli("module", "get", MISSING)
    assert_error(r, "not_found")


def test_module_list_empty(cli):
    r = cli("module", "list")
    assert r.code == 0, r
    assert r.json == []


def test_module_list_ordering(cli):
    u1 = make_unit(cli, "h1")
    u2 = make_unit(cli, "h2")
    created = []
    for u in (u2, u1, u2, u1, u1):
        created.append(make_module(cli, u))
    r = cli("module", "list")
    assert r.code == 0, r
    assert r.json == sorted(created, key=module_sort_key)


def seed_modules(cli):
    u1 = make_unit(cli, "h1")
    u2 = make_unit(cli, "h2")
    a = make_module(cli, u1, "i2c", IMG1)
    b = make_module(cli, u1, "spi", None)
    c = make_module(cli, u2, "i2c", None)
    d = make_module(cli, u2, "a=b", IMG2)
    return u1, u2, a, b, c, d


def uuids(r):
    assert r.code == 0, r
    assert isinstance(r.json, list), r
    return [m["uuid"] for m in r.json]


def expected(*mods):
    return [m["uuid"] for m in sorted(mods, key=module_sort_key)]


def test_module_list_filter_unit(cli):
    u1, u2, a, b, c, d = seed_modules(cli)
    assert uuids(cli("module", "list", "--unit", u1)) == expected(a, b)
    assert uuids(cli("module", "list", "--unit", u2)) == expected(c, d)
    assert uuids(cli("module", "list", "--unit", MISSING)) == []


def test_module_list_generic_filter_string(cli):
    u1, u2, a, b, c, d = seed_modules(cli)
    assert uuids(cli("module", "list", "--filter", "component_type=i2c")) == expected(a, c)
    assert uuids(cli("module", "list", "--filter", "component_type=I2C")) == []


def test_module_list_generic_filter_splits_on_first_equals(cli):
    u1, u2, a, b, c, d = seed_modules(cli)
    assert uuids(cli("module", "list", "--filter", "component_type=a=b")) == expected(d)


def test_module_list_generic_filter_null(cli):
    u1, u2, a, b, c, d = seed_modules(cli)
    assert uuids(cli("module", "list", "--filter", "firmware_image=null")) == expected(b, c)
    assert uuids(cli("module", "list", "--filter", f"firmware_image={IMG1}")) == expected(a)


def test_module_list_filters_conjunctive(cli):
    u1, u2, a, b, c, d = seed_modules(cli)
    r = cli(
        "module", "list", "--unit", u2, "--filter", "component_type=i2c",
        "--filter", "firmware_image=null",
    )
    assert uuids(r) == expected(c)
    r = cli("module", "list", "--filter", "component_type=i2c", "--filter", "firmware_image=null")
    assert uuids(r) == expected(c)
    r = cli("module", "list", "--unit", u1, "--filter", "component_type=a=b")
    assert uuids(r) == []


def test_module_list_filter_by_unit_uuid_field(cli):
    u1, u2, a, b, c, d = seed_modules(cli)
    assert uuids(cli("module", "list", "--filter", f"unit_uuid={u2}")) == expected(c, d)


def test_module_list_unknown_filter_field_matches_nothing(cli):
    seed_modules(cli)
    assert uuids(cli("module", "list", "--filter", "bogus=x")) == []


def test_module_list_malformed_filter(cli):
    seed_modules(cli)
    r = cli("module", "list", "--filter", "component_type")
    assert_error(r, "validation_error")


# ---------------- module flash ----------------


def test_flash_success_with_known_image(cli):
    unit = make_unit(cli)
    make_module(cli, unit, "i2c", IMG1)
    target = make_module(cli, unit, "spi", None)
    r = cli("module", "flash", target["uuid"], "--image", IMG1)
    assert r.code == 0, r
    expected_obj = dict(target, firmware_image=IMG1)
    assert r.json == expected_obj
    r = cli("module", "get", target["uuid"])
    assert r.code == 0, r
    assert r.json == expected_obj


def test_flash_same_image_on_self(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit, "i2c", IMG1)
    r = cli("module", "flash", m["uuid"], "--image", IMG1)
    assert r.code == 0, r
    assert r.json == m


def test_flash_reflects_most_recent(cli):
    unit = make_unit(cli)
    make_module(cli, unit, "i2c", IMG1)
    make_module(cli, unit, "i2c", IMG2)
    target = make_module(cli, unit, "spi", None)
    assert cli("module", "flash", target["uuid"], "--image", IMG1).code == 0
    r = cli("module", "flash", target["uuid"], "--image", IMG2)
    assert r.code == 0, r
    assert r.json["firmware_image"] == IMG2
    assert cli("module", "get", target["uuid"]).json["firmware_image"] == IMG2


def test_flash_unknown_image_fails(cli):
    unit = make_unit(cli)
    make_module(cli, unit, "i2c", IMG1)
    target = make_module(cli, unit, "spi", None)
    r = cli("module", "flash", target["uuid"], "--image", IMG_UNKNOWN)
    assert_error(r, "flash_failed")
    assert cli("module", "get", target["uuid"]).json["firmware_image"] is None


def test_flash_failed_when_no_images_known(cli):
    unit = make_unit(cli)
    target = make_module(cli, unit)
    r = cli("module", "flash", target["uuid"], "--image", IMG1)
    assert_error(r, "flash_failed")


def test_flash_failed_keeps_previous_image(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit, "i2c", IMG1)
    r = cli("module", "flash", m["uuid"], "--image", IMG_UNKNOWN)
    assert_error(r, "flash_failed")
    assert cli("module", "get", m["uuid"]).json["firmware_image"] == IMG1


def test_flash_replaced_image_no_longer_known(cli):
    unit = make_unit(cli)
    a = make_module(cli, unit, "i2c", IMG1)
    make_module(cli, unit, "i2c", IMG2)
    c = make_module(cli, unit, "i2c", None)
    # a was the only holder of IMG1; after flashing it to IMG2, IMG1 is unknown.
    assert cli("module", "flash", a["uuid"], "--image", IMG2).code == 0
    r = cli("module", "flash", c["uuid"], "--image", IMG1)
    assert_error(r, "flash_failed")


@pytest.mark.parametrize(
    "image",
    [
        "AAAAAAAA-1111-4111-8111-111111111111",
        "aaaaaaaA-1111-4111-8111-111111111111",
        "not-a-uuid",
        "aaaaaaaa111141118111111111111111",
        "aaaaaaaa-1111-4111-8111-1111111111111",
        "zzzzzzzz-1111-4111-8111-111111111111",
    ],
)
def test_flash_invalid_image_format(cli, image):
    unit = make_unit(cli)
    m = make_module(cli, unit, "i2c", IMG1)
    r = cli("module", "flash", m["uuid"], "--image", image)
    assert_error(r, "invalid_image")
    assert cli("module", "get", m["uuid"]).json["firmware_image"] == IMG1


def test_flash_invalid_image_precedes_not_found(cli):
    r = cli("module", "flash", MISSING, "--image", "NOT-A-UUID")
    assert_error(r, "invalid_image")
    r = cli("module", "flash", MISSING, "--image", IMG1.upper())
    assert_error(r, "invalid_image")


def test_flash_nonexistent_module_precedes_flash_failed(cli):
    unit = make_unit(cli)
    make_module(cli, unit, "i2c", IMG1)
    r = cli("module", "flash", MISSING, "--image", IMG_UNKNOWN)
    assert_error(r, "not_found")
    r = cli("module", "flash", MISSING, "--image", IMG1)
    assert_error(r, "not_found")


# ---------------- tags ----------------


def test_tag_create_returns_full_object(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit)
    t = make_tag(cli, m["uuid"], "env", "prod")
    assert set(t.keys()) == TAG_KEYS
    assert UUID_RE.match(t["uuid"])
    assert t["module_uuid"] == m["uuid"]
    assert t["key"] == "env"
    assert t["value"] == "prod"
    assert TS_RE.match(t["created_at"])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"key": "k", "value": "v"},
        {"module_uuid": "MOD", "value": "v"},
        {"module_uuid": "MOD", "key": "k"},
        {"module_uuid": "MOD", "key": "", "value": "v"},
        {"module_uuid": "MOD", "key": "k", "value": ""},
        {"module_uuid": "", "key": "k", "value": "v"},
        {"module_uuid": "MOD", "key": None, "value": "v"},
        {"module_uuid": "MOD", "key": "k", "value": None},
    ],
)
def test_tag_create_validation_error(cli, body):
    unit = make_unit(cli)
    m = make_module(cli, unit)
    body = {k: (m["uuid"] if v == "MOD" else v) for k, v in body.items()}
    r = cli("tag", "create", stdin=body)
    assert_error(r, "validation_error")
    assert cli("tag", "list").json == []


def test_tag_create_nonexistent_module(cli):
    r = cli("tag", "create", stdin={"module_uuid": MISSING, "key": "k", "value": "v"})
    assert_error(r, "not_found")


def test_tag_create_conflict(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit)
    first = make_tag(cli, m["uuid"], "env", "prod")
    r = cli("tag", "create", stdin={"module_uuid": m["uuid"], "key": "env", "value": "dev"})
    assert_error(r, "conflict")
    r = cli("tag", "list")
    assert r.code == 0, r
    assert r.json == [first]


def test_tag_key_case_sensitive_and_per_module(cli):
    unit = make_unit(cli)
    m1 = make_module(cli, unit)
    m2 = make_module(cli, unit)
    make_tag(cli, m1["uuid"], "env")
    make_tag(cli, m1["uuid"], "Env")
    make_tag(cli, m2["uuid"], "env")
    r = cli("tag", "list")
    assert r.code == 0, r
    assert len(r.json) == 3


def test_tag_get(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit)
    t = make_tag(cli, m["uuid"], "k", "v")
    r = cli("tag", "get", t["uuid"])
    assert r.code == 0, r
    assert r.json == t


def test_tag_get_nonexistent(cli):
    assert_error(cli("tag", "get", MISSING), "not_found")


def test_tag_list_empty(cli):
    r = cli("tag", "list")
    assert r.code == 0, r
    assert r.json == []


def seed_tags(cli):
    unit = make_unit(cli)
    m1 = make_module(cli, unit)["uuid"]
    m2 = make_module(cli, unit)["uuid"]
    tags = [
        make_tag(cli, m2, "zeta"),
        make_tag(cli, m1, "beta"),
        make_tag(cli, m2, "alpha"),
        make_tag(cli, m1, "alpha"),
        make_tag(cli, m1, "Beta"),
    ]
    return m1, m2, tags


def test_tag_list_ordering(cli):
    m1, m2, tags = seed_tags(cli)
    r = cli("tag", "list")
    assert r.code == 0, r
    assert r.json == sorted(tags, key=tag_sort_key)


def test_tag_list_filters(cli):
    m1, m2, tags = seed_tags(cli)
    r = cli("tag", "list", "--module", m1)
    assert r.code == 0, r
    assert r.json == sorted([t for t in tags if t["module_uuid"] == m1], key=tag_sort_key)
    r = cli("tag", "list", "--key", "alpha")
    assert r.code == 0, r
    assert r.json == sorted([t for t in tags if t["key"] == "alpha"], key=tag_sort_key)
    r = cli("tag", "list", "--key", "beta")
    assert r.code == 0, r
    assert [t["key"] for t in r.json] == ["beta"]
    r = cli("tag", "list", "--module", m2, "--key", "alpha")
    assert r.code == 0, r
    assert r.json == [t for t in tags if t["module_uuid"] == m2 and t["key"] == "alpha"]
    r = cli("tag", "list", "--module", m2, "--key", "beta")
    assert r.code == 0, r
    assert r.json == []
    r = cli("tag", "list", "--module", MISSING)
    assert r.code == 0, r
    assert r.json == []


def test_tag_delete(cli):
    m1, m2, tags = seed_tags(cli)
    target = tags[1]
    r = cli("tag", "delete", target["uuid"])
    assert r.code == 0, r
    assert r.json == {"deleted": 1}
    assert_error(cli("tag", "get", target["uuid"]), "not_found")
    remaining = [t for t in tags if t["uuid"] != target["uuid"]]
    assert cli("tag", "list").json == sorted(remaining, key=tag_sort_key)
    assert_error(cli("tag", "delete", target["uuid"]), "not_found")


def test_tag_delete_allows_recreate(cli):
    unit = make_unit(cli)
    m = make_module(cli, unit)
    t = make_tag(cli, m["uuid"], "k", "v1")
    assert cli("tag", "delete", t["uuid"]).code == 0
    t2 = make_tag(cli, m["uuid"], "k", "v2")
    assert t2["value"] == "v2"


def test_tag_delete_nonexistent(cli):
    assert_error(cli("tag", "delete", MISSING), "not_found")


@pytest.mark.parametrize("args", [(), ("x",), (MISSING, "--value", "v")])
def test_tag_update_unknown_command(cli, args):
    unit = make_unit(cli)
    m = make_module(cli, unit)
    t = make_tag(cli, m["uuid"], "k", "v")
    real = tuple(t["uuid"] if a == MISSING else a for a in args)
    r = cli("tag", "update", *real, stdin={"value": "new"})
    assert_error(r, "unknown_command")
    assert cli("tag", "get", t["uuid"]).json == t
