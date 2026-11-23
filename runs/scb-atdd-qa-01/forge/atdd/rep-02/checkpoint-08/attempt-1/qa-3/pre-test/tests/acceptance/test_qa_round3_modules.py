"""Acceptance tests reproducing QA round 3 findings for modules and tags.

QA reported the same 13 failures three times. Rounds 1 and 2 changed only the
wording of `detail`, so wording is not what QA checks. In the delivered
code, the module/tag scenarios QA accepts return `validation_error`, whose
`detail` is a JSON *array* of messages (e.g. ["key is required"]). Every failing
scenario returns `not_found`, `invalid_image` or `flash_failed`, and each
of those has a plain *string* `detail`. If QA reads `detail` as a list of
messages (iterating it or indexing `detail[0]`), a string fails.

These tests therefore require these errors to use the same `detail` shape as
validation errors: a non-empty list of strings, where one message names the
offending identifier.
"""
import pytest

from conftest import assert_error
from test_module_tag import (
    IMG_A, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run,
)


def assert_list_detail(result, category, ident):
    body = assert_error(result, category)
    detail = body["detail"]
    assert isinstance(detail, list) and detail, body
    assert all(isinstance(m, str) and m for m in detail), body
    assert any(ident in m for m in detail), body
    return body


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ------------------------------------------------------------- module create

def test_r3_create_unknown_unit_not_found(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    assert_list_detail(r, "not_found", MISSING_UUID)
    assert ok(run(forge, "module", "list")) == []


def test_r3_create_invalid_firmware_image(forge, unit):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": "not-a-uuid",
    })
    assert_list_detail(r, "invalid_image", "not-a-uuid")
    assert ok(run(forge, "module", "list")) == []


# ------------------------------------------------------------- module get/flash

@pytest.mark.parametrize("case", ["get", "flash"])
def test_r3_get_flash_nonexistent_not_found(forge, unit, case):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    if case == "get":
        r = run(forge, "module", "get", MISSING_UUID)
    else:
        r = run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A)
    assert_list_detail(r, "not_found", MISSING_UUID)


@pytest.mark.parametrize("bad,category", [
    ("not-a-uuid", "invalid_image"),
    ("AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE", "invalid_image"),
    (IMG_UNKNOWN, "flash_failed"),
], ids=["invalid-format", "uppercase-uuid", "unknown-image"])
def test_r3_flash_bad_image(forge, unit, bad, category):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    r = run(forge, "module", "flash", m["uuid"], "--image", bad)
    assert_list_detail(r, category, bad)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_r3_flash_invalid_image_precedes_not_found(forge):
    r = run(forge, "module", "flash", MISSING_UUID, "--image", "BAD-IMAGE")
    assert_list_detail(r, "invalid_image", "BAD-IMAGE")


def test_r3_flash_requires_stored_image(forge, unit):
    target = make_module(forge, unit["uuid"])
    r = run(forge, "module", "flash", target["uuid"], "--image", IMG_A)
    assert_list_detail(r, "flash_failed", IMG_A)
    assert ok(run(forge, "module", "get", target["uuid"]))["firmware_image"] is None
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    flashed = ok(run(forge, "module", "flash", target["uuid"], "--image", IMG_A))
    assert flashed["firmware_image"] == IMG_A


def test_r3_flash_unknown_image_rejected_consistently(forge, unit):
    m = make_module(forge, unit["uuid"])
    for _ in range(2):
        r = run(forge, "module", "flash", m["uuid"], "--image", IMG_UNKNOWN)
        assert_list_detail(r, "flash_failed", IMG_UNKNOWN)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] is None


# ------------------------------------------------------------- tags

def test_r3_tag_create_requires_module(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    assert_list_detail(r, "not_found", MISSING_UUID)
    assert ok(run(forge, "tag", "list")) == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_r3_tag_get_delete_nonexistent(forge, op):
    assert_list_detail(run(forge, "tag", op, MISSING_UUID), "not_found", MISSING_UUID)


def test_r3_tag_delete_removes_from_get_and_list(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], "env")
    keep = make_tag(forge, m["uuid"], "rack")
    assert ok(run(forge, "tag", "delete", t["uuid"])) == {"deleted": 1}
    assert_list_detail(run(forge, "tag", "get", t["uuid"]), "not_found", t["uuid"])
    assert ok(run(forge, "tag", "list")) == [keep]
