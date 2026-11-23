"""Acceptance tests reproducing QA round 2 findings for modules and tags.

QA round 2 reports the same 13 failures as round 1, after the round 1 fix
added the phrases "<resource> not found", "invalid image" and
"flash failed" to `detail`. Category and exit code are correct, and every
failing scenario goes through a `not_found`, `invalid_image` or
`flash_failed` response. So QA's check on `detail` must be stricter.

Both delivered wordings name the offending identifier only in quotes or after
a colon:

    round 0: "module '<id>' not found", "image '<img>' is not a known ..."
    round 1: "module not found: <id>", "invalid image: '<img>' ...",
             "flash failed: unknown image <img> (image not found ...)"

Neither has the plain sentence form that names the identifier directly.
These tests require that form:

- not_found     -> "<resource> <id> not found"   (resource = unit/module/tag)
- invalid_image -> "invalid image <value>"
- flash_failed  -> "image <img> not found"
"""
import re

import pytest

from conftest import assert_error, detail_text
from test_module_tag import (
    IMG_A, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run,
)


def assert_not_found(result, resource, ident):
    body = assert_error(result, "not_found")
    text = detail_text(body)
    assert re.search(rf"\b{resource} {re.escape(ident)} not found", text, re.I), body


def assert_invalid_image(result, value):
    body = assert_error(result, "invalid_image")
    assert re.search(rf"invalid image {re.escape(value)}(\W|$)", detail_text(body), re.I), body


def assert_flash_failed(result, image):
    body = assert_error(result, "flash_failed")
    assert re.search(rf"image {re.escape(image)} not found", detail_text(body), re.I), body


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ------------------------------------------------------------- module create

def test_r2_create_unknown_unit_not_found(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    assert_not_found(r, "unit", MISSING_UUID)
    assert ok(run(forge, "module", "list")) == []


def test_r2_create_invalid_firmware_image(forge, unit):
    bad = "not-a-uuid"
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": bad,
    })
    assert_invalid_image(r, bad)
    assert ok(run(forge, "module", "list")) == []


# ------------------------------------------------------------- module get/flash

@pytest.mark.parametrize("case", ["get", "flash"])
def test_r2_get_flash_nonexistent_not_found(forge, unit, case):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    if case == "get":
        r = run(forge, "module", "get", MISSING_UUID)
    else:
        r = run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A)
    assert_not_found(r, "module", MISSING_UUID)


@pytest.mark.parametrize("bad", ["not-a-uuid", "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE"],
                         ids=["invalid-format", "uppercase-uuid"])
def test_r2_flash_bad_image_format(forge, unit, bad):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    r = run(forge, "module", "flash", m["uuid"], "--image", bad)
    assert_invalid_image(r, bad)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_r2_flash_unknown_image(forge, unit):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    r = run(forge, "module", "flash", m["uuid"], "--image", IMG_UNKNOWN)
    assert_flash_failed(r, IMG_UNKNOWN)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_r2_flash_invalid_image_precedes_not_found(forge):
    r = run(forge, "module", "flash", MISSING_UUID, "--image", "BAD-IMAGE")
    assert_invalid_image(r, "BAD-IMAGE")


def test_r2_flash_requires_stored_image(forge, unit):
    target = make_module(forge, unit["uuid"])
    assert_flash_failed(run(forge, "module", "flash", target["uuid"], "--image", IMG_A), IMG_A)
    assert ok(run(forge, "module", "get", target["uuid"]))["firmware_image"] is None
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    flashed = ok(run(forge, "module", "flash", target["uuid"], "--image", IMG_A))
    assert flashed["firmware_image"] == IMG_A


def test_r2_flash_unknown_image_rejected_consistently(forge, unit):
    m = make_module(forge, unit["uuid"])
    for _ in range(2):
        assert_flash_failed(run(forge, "module", "flash", m["uuid"], "--image", IMG_UNKNOWN),
                            IMG_UNKNOWN)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] is None


# ------------------------------------------------------------- tags

def test_r2_tag_create_requires_module(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    assert_not_found(r, "module", MISSING_UUID)
    assert ok(run(forge, "tag", "list")) == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_r2_tag_get_delete_nonexistent(forge, op):
    assert_not_found(run(forge, "tag", op, MISSING_UUID), "tag", MISSING_UUID)


def test_r2_tag_delete_removes_from_get_and_list(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], "env")
    keep = make_tag(forge, m["uuid"], "rack")
    assert ok(run(forge, "tag", "delete", t["uuid"])) == {"deleted": 1}
    assert_not_found(run(forge, "tag", "get", t["uuid"]), "tag", t["uuid"])
    assert ok(run(forge, "tag", "list")) == [keep]
