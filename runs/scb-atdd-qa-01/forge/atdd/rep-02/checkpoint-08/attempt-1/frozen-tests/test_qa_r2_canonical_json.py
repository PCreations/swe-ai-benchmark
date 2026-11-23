"""Acceptance tests for checkpoint 7 (revision negotiation), QA round 2.

The same 17 scenarios still fail after five rounds. Those rounds changed the
wording of `detail` twice, made `detail` a list, and checked compact separators.
None of those changes fixed them, and every one of these scenarios already
passes the earlier local tests on category, exit code, `revision` and payload.

One property of the output no earlier test checked is key order. The version
discovery response lists its fields in alphabetical order (`max_revision`,
`min_revision`), which points to canonical JSON output: compact separators
*and sorted keys*. The program prints keys in insertion order instead:
errors come out as `{"error":..,"detail":..,"revision":..}`, objects as
`{"uuid":..,"name":..,...,"revision":..}`, and collections as
`{"revision":..,"blueprints":[..]}`. If QA compares stdout with canonical
text, these scenarios fail even though the parsed values are right.

These tests require every response to be canonical JSON: one line,
`json.dumps(body, separators=(",", ":"), sort_keys=True)` followed by a newline.
They also check category, exit code and `revision`.
"""
import json

import pytest

from test_module_tag import (
    IMG_A, IMG_B, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run,
)


def canonical(result):
    out = result.stdout
    assert out.endswith("\n"), repr(out)
    line = out[:-1]
    assert "\n" not in line, repr(out)
    body = json.loads(line)
    expected = json.dumps(body, separators=(",", ":"), sort_keys=True)
    assert line == expected, f"not canonical JSON:\n got  {line!r}\n want {expected!r}"
    return body


def canonical_error(result, category, revision="1.0"):
    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    body = canonical(result)
    assert body["error"] == category, body
    assert "detail" in body, body
    assert body["revision"] == revision, body
    return body


def canonical_ok(result):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return canonical(result)


BP = {"name": "bp", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ------------------------------------------------- this checkpoint: functional

def test_r2_revision_preserves_compact_json(forge):
    assert canonical_ok(run(forge, "version")) == {"max_revision": "1.2", "min_revision": "1.0"}
    for rev in (None, "1.0", "1.1", "1.2", "latest"):
        extra = () if rev is None else ("--revision", rev)
        body = canonical_ok(run(forge, "blueprint", "list", *extra))
        assert body == {"revision": {None: "1.0", "latest": "1.2"}.get(rev, rev), "blueprints": []}
    body = canonical_ok(run(forge, "blueprint", "create", "--revision", "1.2", stdin=BP))
    assert body["revision"] == "1.2" and body["name"] == "bp"
    canonical_error(run(forge, "blueprint", "list", "--revision", "x.y"), "parse_error")
    canonical_error(run(forge, "blueprint", "list", "--revision", "2.0"), "unsupported_revision")
    canonical_error(run(forge, "blueprint", "get", "bp", "--revision", "1.1"),
                    "revision_too_low", "1.1")


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_r2_blueprint_get_uuid_shaped_name_uses_uuid_lookup(forge, rev):
    name = "12345678-1234-1234-1234-123456789abc"
    created = canonical_ok(run(forge, "blueprint", "create", stdin=dict(BP, name=name)))
    canonical_error(run(forge, "blueprint", "get", name, "--revision", rev), "not_found", rev)
    got = canonical_ok(run(forge, "blueprint", "get", created["uuid"], "--revision", rev))
    assert got["name"] == name and got["revision"] == rev


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_r2_unit_missing_parent_not_found(forge, rev):
    r = run(forge, "unit", "create", "--revision", rev, stdin={
        "category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4,
        "parent_uuid": MISSING_UUID,
    })
    canonical_error(r, "not_found", rev)
    assert canonical_ok(run(forge, "unit", "list", "--revision", rev)) == {"revision": rev, "units": []}


# ------------------------------------------------- checkpoint 6 regressions

def test_r2_create_unknown_unit_not_found(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    canonical_error(r, "not_found")
    assert canonical_ok(run(forge, "module", "list")) == {"revision": "1.0", "modules": []}


def test_r2_create_invalid_firmware_image(forge, unit):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": "not-a-uuid"})
    canonical_error(r, "invalid_image")
    assert canonical_ok(run(forge, "module", "list")) == {"revision": "1.0", "modules": []}


@pytest.mark.parametrize("bad", ["invalid-format", "unknown-image", "uppercase-uuid"])
def test_r2_flash_bad_image(forge, unit, bad):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    image, category = {
        "invalid-format": ("not-a-uuid", "invalid_image"),
        "unknown-image": (IMG_UNKNOWN, "flash_failed"),
        "uppercase-uuid": (IMG_B.upper(), "invalid_image"),
    }[bad]
    canonical_error(run(forge, "module", "flash", m["uuid"], "--image", image), category)
    assert canonical_ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_r2_flash_invalid_image_precedes_not_found(forge):
    canonical_error(run(forge, "module", "flash", MISSING_UUID, "--image", "bad"), "invalid_image")


def test_r2_flash_requires_stored_image(forge, unit):
    m = make_module(forge, unit["uuid"])
    canonical_error(run(forge, "module", "flash", m["uuid"], "--image", IMG_A), "flash_failed")


def test_r2_flash_unknown_image_rejected_consistently(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    target = make_module(forge, unit["uuid"])
    for _ in range(2):
        canonical_error(run(forge, "module", "flash", target["uuid"], "--image", IMG_UNKNOWN),
                        "flash_failed")


@pytest.mark.parametrize("case", ["get", "flash"])
def test_r2_get_flash_nonexistent_not_found(forge, unit, case):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    if case == "get":
        r = run(forge, "module", "get", MISSING_UUID)
    else:
        r = run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A)
    canonical_error(r, "not_found")


def test_r2_tag_create_requires_module(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    canonical_error(r, "not_found")
    assert ok(run(forge, "tag", "list")) == []


def test_r2_tag_delete_removes_from_get_and_list(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], key="k", value="v")
    assert canonical_ok(run(forge, "tag", "delete", t["uuid"])) == {"deleted": 1, "revision": "1.0"}
    canonical_error(run(forge, "tag", "get", t["uuid"]), "not_found")
    assert canonical_ok(run(forge, "tag", "list")) == {"revision": "1.0", "tags": []}


@pytest.mark.parametrize("command", ["get", "delete"])
def test_r2_tag_get_delete_nonexistent(forge, command):
    canonical_error(run(forge, "tag", command, MISSING_UUID), "not_found")
