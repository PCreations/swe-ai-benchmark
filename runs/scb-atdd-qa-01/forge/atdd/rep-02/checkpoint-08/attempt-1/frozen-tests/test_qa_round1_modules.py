"""Acceptance tests reproducing QA round 1 findings for modules and tags.

Every failing QA scenario involves a `not_found`, `invalid_image` or
`flash_failed` response, while scenarios returning `validation_error`,
`conflict` or `unknown_command` pass. The category and exit code are already
correct, so QA must also check the human-readable `detail`, as it did in the
earlier QA round ("name must be a non-empty string").

The current details put the identifier in the middle of the sentence
("module '<uuid>' not found", "image 'X' is not a lowercase UUID",
"image 'X' is not a known firmware image"), so they never contain a plain
phrase naming the failure. These tests require that phrase:

- not_found      -> "<resource> not found" (resource = unit / module / tag)
- invalid_image  -> "invalid image" / "invalid firmware image"
- flash_failed   -> "flash failed" / "unknown image" / "image not found"

Matching is case-insensitive.
"""
import re

import pytest

from conftest import assert_error, detail_text
from test_module_tag import (
    IMG_A, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run,
)

INVALID_IMAGE_RE = re.compile(r"invalid (firmware[ _])?image", re.I)
FLASH_FAILED_RE = re.compile(r"flash failed|unknown (firmware )?image|image not found", re.I)


def assert_not_found(result, resource):
    body = assert_error(result, "not_found")
    # Round 2: also accept "<resource> <id> not found" (see test_qa_round2_modules).
    assert re.search(rf"\b{resource} (\S+ )?not found\b", detail_text(body), re.I), body


def assert_invalid_image(result):
    body = assert_error(result, "invalid_image")
    assert INVALID_IMAGE_RE.search(detail_text(body)), body


def assert_flash_failed(result):
    body = assert_error(result, "flash_failed")
    assert FLASH_FAILED_RE.search(detail_text(body)), body


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ------------------------------------------------------------- module create

def test_qa_create_unknown_unit_not_found(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    assert_not_found(r, "unit")
    assert ok(run(forge, "module", "list")) == []


@pytest.mark.parametrize("bad", ["not-a-uuid", "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE"])
def test_qa_create_invalid_firmware_image(forge, unit, bad):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": bad,
    })
    assert_invalid_image(r)
    assert ok(run(forge, "module", "list")) == []


# ------------------------------------------------------------- module get/flash

@pytest.mark.parametrize("case", ["get", "flash"])
def test_qa_get_flash_nonexistent_not_found(forge, unit, case):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    if case == "get":
        r = run(forge, "module", "get", MISSING_UUID)
    else:
        r = run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A)
    assert_not_found(r, "module")


@pytest.mark.parametrize("bad", [
    "not-a-uuid",                               # invalid-format
    "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE",     # uppercase-uuid
])
def test_qa_flash_bad_image_format(forge, unit, bad):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    assert_invalid_image(run(forge, "module", "flash", m["uuid"], "--image", bad))
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_qa_flash_bad_image_unknown(forge, unit):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    assert_flash_failed(run(forge, "module", "flash", m["uuid"], "--image", IMG_UNKNOWN))
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_qa_flash_invalid_image_precedes_not_found(forge):
    r = run(forge, "module", "flash", MISSING_UUID, "--image", "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE")
    assert_invalid_image(r)


def test_qa_flash_requires_stored_image(forge, unit):
    target = make_module(forge, unit["uuid"])
    # No image stored anywhere yet: flashing fails.
    assert_flash_failed(run(forge, "module", "flash", target["uuid"], "--image", IMG_A))
    # Once IMG_A is stored on some module, the flash succeeds.
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    flashed = ok(run(forge, "module", "flash", target["uuid"], "--image", IMG_A))
    assert flashed["firmware_image"] == IMG_A


def test_qa_flash_unknown_image_rejected_consistently(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    target = make_module(forge, unit["uuid"])
    for _ in range(2):
        assert_flash_failed(run(forge, "module", "flash", target["uuid"], "--image", IMG_UNKNOWN))
        assert ok(run(forge, "module", "get", target["uuid"]))["firmware_image"] is None


# ------------------------------------------------------------- tags

def test_qa_tag_create_requires_module(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    assert_not_found(r, "module")
    assert ok(run(forge, "tag", "list")) == []


@pytest.mark.parametrize("command", ["get", "delete"])
def test_qa_tag_get_delete_nonexistent(forge, command):
    assert_not_found(run(forge, "tag", command, MISSING_UUID), "tag")


def test_qa_tag_delete_removes_from_get_and_list(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], "env", "prod")
    assert ok(run(forge, "tag", "delete", t["uuid"])) == {"deleted": 1}
    assert_not_found(run(forge, "tag", "get", t["uuid"]), "tag")
    assert ok(run(forge, "tag", "list")) == []
