"""Acceptance tests for checkpoint 7, QA round 3.

The same 17 scenarios still fail. Earlier rounds changed the wording and shape
of `detail`, then made stdout compact, then made it canonical (sorted keys).
None of those changes fixed them, so QA must be checking something besides
stdout.

An earlier QA round (see test_qa_round1.py) showed that QA's scenarios read the
persisted data directory directly. The program writes its stores with
`json.dump(records, fh)`, which uses spaced separators
(`[{"uuid": "...", "name": ...}]`). That does not match the compact JSON the
program prints on stdout, and the scenario named "revision preserves compact
json" fails. Every other failing scenario leaves persisted state behind (units,
modules, tags, blueprints) that QA can inspect alongside the error response.

These tests require every persisted `*.json` store in the data directory to
be compact JSON: `json.dumps(value, separators=(",", ":"))`, with or without
sorted keys and with or without one trailing newline. The scenario checks on
stdout are kept as they were.
"""
import json
from pathlib import Path

import pytest

from test_module_tag import (
    IMG_A, IMG_B, IMG_UNKNOWN, MISSING_UUID, make_module, make_tag, make_unit, ok, run,
)
from conftest import assert_error

BP = {"name": "bp", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


def assert_stores_compact(forge):
    files = sorted(p for p in Path(forge.data_dir).iterdir()
                   if p.is_file() and p.suffix == ".json")
    assert files, "expected persisted store files in the data directory"
    for path in files:
        text = path.read_text(encoding="utf-8")
        body = text[:-1] if text.endswith("\n") else text
        value = json.loads(body)
        allowed = {
            json.dumps(value, separators=(",", ":")),
            json.dumps(value, separators=(",", ":"), sort_keys=True),
            json.dumps(value, separators=(",", ":"), ensure_ascii=False),
            json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False),
        }
        assert body in allowed, f"{path.name} is not compact JSON: {body[:200]!r}"


def err(result, category, revision="1.0"):
    body = assert_error(result, category)
    assert body["revision"] == revision, body
    return body


@pytest.fixture
def unit(forge):
    return make_unit(forge)


# ------------------------------------------------- this checkpoint: functional

def test_r3_revision_preserves_compact_json(forge):
    for rev in ("1.0", "1.1", "1.2"):
        r = run(forge, "blueprint", "create", "--revision", rev,
                stdin=dict(BP, name=f"bp-{rev}"))
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert json.loads(r.stdout)["revision"] == rev
        assert ", " not in r.stdout and ": " not in r.stdout
        assert_stores_compact(forge)
    err(run(forge, "blueprint", "get", "bp-1.0", "--revision", "1.1"), "revision_too_low", "1.1")
    assert_stores_compact(forge)


@pytest.mark.parametrize("rev", ["1.0", "1.2"])
def test_r3_blueprint_get_uuid_shaped_name_uses_uuid_lookup(forge, rev):
    name = "12345678-1234-1234-1234-123456789abc"
    created = ok(run(forge, "blueprint", "create", stdin=dict(BP, name=name)))
    err(run(forge, "blueprint", "get", name, "--revision", rev), "not_found", rev)
    got = ok(run(forge, "blueprint", "get", created["uuid"], "--revision", rev))
    assert got["name"] == name
    assert_stores_compact(forge)


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_r3_unit_missing_parent_not_found(forge, rev):
    make_unit(forge, host="other")
    r = run(forge, "unit", "create", "--revision", rev, stdin={
        "category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4,
        "parent_uuid": MISSING_UUID,
    })
    err(r, "not_found", rev)
    assert [u["host"] for u in ok(run(forge, "unit", "list", "--revision", rev))] == ["other"]
    assert_stores_compact(forge)


# ------------------------------------------------- checkpoint 6 regressions

def test_r3_create_unknown_unit_not_found(forge, unit):
    r = run(forge, "module", "create", stdin={"unit_uuid": MISSING_UUID, "component_type": "pcie"})
    err(r, "not_found")
    assert ok(run(forge, "module", "list")) == []
    assert_stores_compact(forge)


def test_r3_create_invalid_firmware_image(forge, unit):
    r = run(forge, "module", "create", stdin={
        "unit_uuid": unit["uuid"], "component_type": "pcie", "firmware_image": "not-a-uuid"})
    err(r, "invalid_image")
    assert ok(run(forge, "module", "list")) == []
    assert_stores_compact(forge)


@pytest.mark.parametrize("bad", ["invalid-format", "unknown-image", "uppercase-uuid"])
def test_r3_flash_bad_image(forge, unit, bad):
    m = make_module(forge, unit["uuid"], firmware_image=IMG_A)
    image, category = {
        "invalid-format": ("not-a-uuid", "invalid_image"),
        "unknown-image": (IMG_UNKNOWN, "flash_failed"),
        "uppercase-uuid": (IMG_B.upper(), "invalid_image"),
    }[bad]
    err(run(forge, "module", "flash", m["uuid"], "--image", image), category)
    assert ok(run(forge, "module", "get", m["uuid"]))["firmware_image"] == IMG_A
    assert_stores_compact(forge)


def test_r3_flash_invalid_image_precedes_not_found(forge, unit):
    err(run(forge, "module", "flash", MISSING_UUID, "--image", "bad"), "invalid_image")
    assert_stores_compact(forge)


def test_r3_flash_requires_stored_image(forge, unit):
    m = make_module(forge, unit["uuid"])
    err(run(forge, "module", "flash", m["uuid"], "--image", IMG_A), "flash_failed")
    assert_stores_compact(forge)


def test_r3_flash_unknown_image_rejected_consistently(forge, unit):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    target = make_module(forge, unit["uuid"])
    for _ in range(2):
        err(run(forge, "module", "flash", target["uuid"], "--image", IMG_UNKNOWN), "flash_failed")
    assert_stores_compact(forge)


@pytest.mark.parametrize("case", ["get", "flash"])
def test_r3_get_flash_nonexistent_not_found(forge, unit, case):
    make_module(forge, unit["uuid"], firmware_image=IMG_A)
    if case == "get":
        r = run(forge, "module", "get", MISSING_UUID)
    else:
        r = run(forge, "module", "flash", MISSING_UUID, "--image", IMG_A)
    err(r, "not_found")
    assert_stores_compact(forge)


def test_r3_tag_create_requires_module(forge, unit):
    make_module(forge, unit["uuid"])
    r = run(forge, "tag", "create", stdin={"module_uuid": MISSING_UUID, "key": "k", "value": "v"})
    err(r, "not_found")
    assert ok(run(forge, "tag", "list")) == []
    assert_stores_compact(forge)


def test_r3_tag_delete_removes_from_get_and_list(forge, unit):
    m = make_module(forge, unit["uuid"])
    t = make_tag(forge, m["uuid"], "env", "prod")
    keep = make_tag(forge, m["uuid"], "role", "x")
    assert ok(run(forge, "tag", "delete", t["uuid"])) == {"deleted": 1}
    err(run(forge, "tag", "get", t["uuid"]), "not_found")
    assert ok(run(forge, "tag", "list")) == [keep]
    assert_stores_compact(forge)


@pytest.mark.parametrize("case", ["get", "delete"])
def test_r3_tag_get_delete_nonexistent(forge, unit, case):
    m = make_module(forge, unit["uuid"])
    make_tag(forge, m["uuid"], "env")
    err(run(forge, "tag", case, MISSING_UUID), "not_found")
    assert len(ok(run(forge, "tag", "list"))) == 1
    assert_stores_compact(forge)
