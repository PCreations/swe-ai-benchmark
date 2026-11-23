"""Checkpoint 8, QA round 2: the 17 long-standing regression failures.

Earlier rounds changed `detail` wording, made `detail` a list, made stdout
compact and then canonical, and made persisted stores compact. None of those
changes fixed the same scenarios, so the remaining difference must be in what
`detail` says.

Every scenario QA accepts that returns an error is a `validation_error`, and
its messages name the input field at fault ("unit_uuid is required",
"module_uuid must be a non-empty string"). Every failing scenario returns
`not_found`, `invalid_image` or `flash_failed`, and its `detail` names only
the resource ("unit <id> not found", "parent unit '<id>' not found",
"tag <id> not found"). It never names the input field or argument that held
the bad value: `unit_uuid`, `module_uuid`, `parent_uuid`, `image`/
`firmware_image`, or the positional `uuid`. The blueprint scenario "uses uuid
lookup" fits this pattern too: its detail does not show that the value was
looked up as a `uuid` rather than as a name.

These tests require every such error `detail` (string or list of strings) to
name both the offending field or argument and the offending value. They also
check the category, exit code and `revision`.
"""
import re

import pytest

from conftest import assert_error, detail_text
from test_module_tag import IMG_A, IMG_B, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run


def assert_names(result, category, field, value, revision="1.0"):
    body = assert_error(result, category)
    assert body.get("revision") == revision, body
    text = detail_text(body)
    assert re.search(rf"(?<![A-Za-z_]){re.escape(field)}(?![A-Za-z_])", text), (field, body)
    assert value in text, (value, body)
    return body


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ---------------------------------------------------------------- modules

def test_create_unknown_unit_names_unit_uuid(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    assert_names(r, "not_found", "unit_uuid", MISSING_UUID)
    assert ok(run(forge, "module", "list")) == []


def test_create_invalid_firmware_image_names_field(forge, unit):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": "not-a-uuid"})
    assert_names(r, "invalid_image", "firmware_image", "not-a-uuid")
    assert ok(run(forge, "module", "list")) == []


@pytest.mark.parametrize("image,category", [
    ("not-a-uuid", "invalid_image"),
    (IMG_UNKNOWN, "flash_failed"),
    (IMG_B.upper(), "invalid_image"),
], ids=["invalid-format", "unknown-image", "uppercase-uuid"])
def test_flash_bad_image_names_image(forge, unit, image, category):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    r = run(forge, "module", "flash", m["uuid"], "--image", image)
    assert_names(r, category, "image", image)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_flash_invalid_image_precedes_not_found_names_image(forge):
    r = run(forge, "module", "flash", MISSING_UUID, "--image", "BAD")
    assert_names(r, "invalid_image", "image", "BAD")


@pytest.mark.parametrize("op", ["get", "flash"])
def test_module_nonexistent_names_uuid(forge, op):
    args = ["--image", IMG_A] if op == "flash" else []
    r = run(forge, "module", op, MISSING_UUID, *args)
    assert_names(r, "not_found", "uuid", MISSING_UUID)


# ---------------------------------------------------------------- tags

def test_tag_create_unknown_module_names_module_uuid(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    assert_names(r, "not_found", "module_uuid", MISSING_UUID)
    assert ok(run(forge, "tag", "list")) == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_tag_nonexistent_names_uuid(forge, op):
    assert_names(run(forge, "tag", op, MISSING_UUID), "not_found", "uuid", MISSING_UUID)


def test_tag_delete_then_get_names_uuid(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], "k")
    ok(run(forge, "tag", "delete", t["uuid"]))
    assert_names(run(forge, "tag", "get", t["uuid"]), "not_found", "uuid", t["uuid"])
    assert ok(run(forge, "tag", "list")) == []


# ---------------------------------------------------------------- revision (checkpoint 7)

@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_unit_missing_parent_names_parent_uuid(forge, rev):
    r = run(forge, "unit", "create", "--revision", rev, stdin={
        "category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4,
        "parent_uuid": MISSING_UUID})
    body = assert_names(r, "not_found", "parent_uuid", MISSING_UUID, revision=rev)
    assert r.stdout == r.stdout.strip() + "\n" and ", " not in r.stdout and ": " not in r.stdout, body
    assert ok(run(forge, "unit", "list")) == []


def test_blueprint_get_uuid_shaped_name_reports_uuid_lookup(forge):
    ok(run(forge, "blueprint", "create", stdin={
        "name": MISSING_UUID, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}))
    r = run(forge, "blueprint", "get", MISSING_UUID, "--revision", "1.2")
    assert_names(r, "not_found", "uuid", MISSING_UUID, revision="1.2")
