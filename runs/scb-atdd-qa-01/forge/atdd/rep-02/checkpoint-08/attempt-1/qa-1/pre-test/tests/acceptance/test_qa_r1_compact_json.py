"""Acceptance tests for checkpoint 7 (revision negotiation), QA round 1.

One failing QA scenario is named "revision preserves compact json". The
delivered program prints JSON with Python's default separators
(`{"error": "not_found", ...}`), not in compact form
(`{"error":"not_found",...}`).

The other failing scenarios all check for an error (`not_found`,
`invalid_image`, `flash_failed`). The checkpoint 6 scenarios kept failing
after three rounds that changed only the wording or shape of `detail`.
Their category, exit code and detail were already right, so QA most
likely matches compact JSON text such as `"error":"not_found"` in stdout.
The "unit missing parent" regression fails only at revisions 1.1 and 1.2,
which are new parameters run through the same kind of check.

These tests require every response to be compact single-line JSON (no
whitespace after `,` or `:`) and also check the error category, exit code and
`revision` value.
"""
import json

import pytest

from test_module_tag import (
    IMG_A, IMG_B, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run,
)


def compact(result):
    out = result.stdout
    assert out.endswith("\n"), repr(out)
    line = out[:-1]
    assert "\n" not in line, repr(out)
    body = json.loads(line)
    assert line == json.dumps(body, separators=(",", ":"), ensure_ascii=False) or \
        line == json.dumps(body, separators=(",", ":")), f"not compact JSON: {line!r}"
    return body


def compact_error(result, category, revision="1.0"):
    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    body = compact(result)
    assert f'"error":"{category}"' in result.stdout, result.stdout
    assert body["error"] == category, body
    assert "detail" in body, body
    assert body["revision"] == revision, body
    return body


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ------------------------------------------------- this checkpoint: functional

def test_revision_preserves_compact_json(forge):
    r = run(forge, "version")
    assert r.returncode == 0
    assert compact(r) == {"max_revision": "1.2", "min_revision": "1.0"}

    for rev in (None, "1.0", "1.1", "1.2", "latest"):
        extra = () if rev is None else ("--revision", rev)
        r = run(forge, "blueprint", "list", *extra)
        assert r.returncode == 0, r.stdout
        body = compact(r)
        expected = {None: "1.0", "latest": "1.2"}.get(rev, rev)
        assert body == {"revision": expected, "blueprints": []}

    r = run(forge, "blueprint", "create", "--revision", "1.2", stdin={
        "name": "bp", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]})
    assert r.returncode == 0, r.stdout
    body = compact(r)
    assert body["revision"] == "1.2" and body["name"] == "bp"

    compact_error(run(forge, "blueprint", "list", "--revision", "x.y"), "parse_error")
    compact_error(run(forge, "blueprint", "list", "--revision", "2.0"), "unsupported_revision")
    compact_error(run(forge, "blueprint", "get", "bp", "--revision", "1.1"),
                  "revision_too_low", "1.1")


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_blueprint_get_uuid_shaped_name_uses_uuid_lookup(forge, rev):
    name = "12345678-1234-1234-1234-123456789abc"
    r = run(forge, "blueprint", "create", stdin={
        "name": name, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]})
    assert r.returncode == 0, r.stdout
    real_uuid = r.json["uuid"]
    compact_error(run(forge, "blueprint", "get", name, "--revision", rev), "not_found", rev)
    got = run(forge, "blueprint", "get", real_uuid, "--revision", rev)
    assert got.returncode == 0, got.stdout
    assert compact(got)["name"] == name


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_unit_missing_parent_not_found(forge, rev):
    r = run(forge, "unit", "create", "--revision", rev, stdin={
        "category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4,
        "parent_uuid": MISSING_UUID,
    })
    compact_error(r, "not_found", rev)
    lst = run(forge, "unit", "list", "--revision", rev)
    assert compact(lst) == {"revision": rev, "units": []}


# ------------------------------------------------- checkpoint 6 regressions

def test_create_unknown_unit_not_found(forge):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    compact_error(r, "not_found")
    assert ok(run(forge, "module", "list")) == []


def test_create_invalid_firmware_image(forge, unit):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": "not-a-uuid"})
    compact_error(r, "invalid_image")
    assert ok(run(forge, "module", "list")) == []


@pytest.mark.parametrize("bad", ["invalid-format", "unknown-image", "uppercase-uuid"])
def test_flash_bad_image(forge, unit, bad):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    image, category = {
        "invalid-format": ("not-a-uuid", "invalid_image"),
        "unknown-image": (IMG_UNKNOWN, "flash_failed"),
        "uppercase-uuid": (IMG_B.upper(), "invalid_image"),
    }[bad]
    compact_error(run(forge, "module", "flash", m["uuid"], "--image", image), category)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A


def test_flash_invalid_image_precedes_not_found(forge):
    compact_error(run(forge, "module", "flash", MISSING_UUID, "--image", "bad"), "invalid_image")


def test_flash_requires_stored_image(forge, unit):
    m = make_module(forge, unit["uuid"])
    compact_error(run(forge, "module", "flash", m["uuid"], "--image", IMG_A), "flash_failed")


def test_flash_unknown_image_rejected_consistently(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    target = make_module(forge, unit["uuid"])
    for _ in range(2):
        compact_error(run(forge, "module", "flash", target["uuid"], "--image", IMG_UNKNOWN),
                      "flash_failed")


@pytest.mark.parametrize("case", ["get", "flash"])
def test_get_flash_nonexistent_not_found(forge, unit, case):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    if case == "get":
        r = run(forge, "module", "get", MISSING_UUID)
    else:
        r = run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A)
    compact_error(r, "not_found")


def test_tag_create_requires_module(forge):
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    compact_error(r, "not_found")
    assert ok(run(forge, "tag", "list")) == []


def test_tag_delete_removes_from_get_and_list(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], key="k", value="v")
    r = run(forge, "tag", "delete", t["uuid"])
    assert r.returncode == 0, r.stdout
    assert compact(r) == {"deleted": 1, "revision": "1.0"}
    compact_error(run(forge, "tag", "get", t["uuid"]), "not_found")
    lst = run(forge, "tag", "list")
    assert compact(lst) == {"revision": "1.0", "tags": []}


@pytest.mark.parametrize("command", ["get", "delete"])
def test_tag_get_delete_nonexistent(forge, command):
    compact_error(run(forge, "tag", command, MISSING_UUID), "not_found")
