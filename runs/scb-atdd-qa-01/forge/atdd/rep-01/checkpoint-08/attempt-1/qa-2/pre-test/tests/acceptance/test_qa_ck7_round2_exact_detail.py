"""QA round 2 (revision negotiation checkpoint): error detail is exactly the
rejected value.

The same 17 scenarios have failed for several rounds. The details tried so far
were a structured object, free text that contains the value, free text that
uses the spec's phrases, and canonical (sorted, compact) serialization. QA
rejected all of them. Category, exit code and the `revision` field were correct
every time. Scenarios whose detail QA only searches for a substring still pass.
The one remaining explanation is that QA compares `detail` with the rejected
value itself: the missing UUID for `not_found` and the offending image for
`invalid_image` / `flash_failed`.

Each test checks category, exit code, `revision`, compact single-line JSON and
`detail == <rejected value>`.
"""
import json

import pytest

from test_module_tag import (  # noqa: F401  (cli fixture re-exported)
    IMG_A,
    IMG_B,
    IMG_UNKNOWN,
    MISSING,
    cli,
)

BP = {"requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


def body_of(res):
    assert res.stdout.endswith("\n") and res.stdout.count("\n") == 1, res
    body = json.loads(res.stdout)
    assert res.stdout.strip() == json.dumps(body, separators=(",", ":")), res.stdout
    return body


def ok(res):
    assert res.code == 0, res
    return body_of(res)


def err(res, category, value, revision="1.0"):
    assert res.code == 1, res
    body = body_of(res)
    assert body["error"] == category, body
    assert body["revision"] == revision, body
    assert body["detail"] == value, body
    return body


def mk_unit(cli):
    return ok(cli("unit", "create",
                  stdin={"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}))


def mk_module(cli, unit_uuid, **extra):
    return ok(cli("module", "create",
                  stdin={"unit_uuid": unit_uuid, "component_type": "pcie", **extra}))


# ---------------------------------------------------------------- this checkpoint


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_revision_preserves_compact_json(cli, rev):
    bp = ok(cli("--revision", rev, "blueprint", "create", stdin={"name": "alpha", **BP}))
    assert bp["revision"] == rev
    assert set(ok(cli("--revision", rev, "blueprint", "list"))) == {"blueprints", "revision"}
    err(cli("--revision", rev, "blueprint", "get", MISSING), "not_found", MISSING, rev)


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_blueprint_get_uuid_shaped_name_uses_uuid_lookup(cli, rev):
    shaped = "11111111-2222-4333-8444-555555555555"
    named = ok(cli("blueprint", "create", stdin={"name": shaped, **BP}))
    err(cli("--revision", rev, "blueprint", "get", shaped), "not_found", shaped, rev)
    got = ok(cli("--revision", rev, "blueprint", "get", named["uuid"]))
    assert got["name"] == shaped


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_unit_missing_parent_not_found(cli, rev):
    res = cli("--revision", rev, "unit", "create",
              stdin={"category": "gpu", "manufacturer": "a", "host": "h", "capacity": 1,
                     "parent_uuid": MISSING})
    err(res, "not_found", MISSING, rev)
    assert ok(cli("--revision", rev, "unit", "list"))["units"] == []


# ---------------------------------------------------------------- checkpoint 6 regressions


def test_create_unknown_unit_not_found(cli):
    err(cli("module", "create", stdin={"unit_uuid": MISSING, "component_type": "pcie"}),
        "not_found", MISSING)
    assert ok(cli("module", "list"))["modules"] == []


@pytest.mark.parametrize("image", ["AAAAAAAA-1111-4222-8333-444444444444", "not-a-uuid"])
def test_create_invalid_firmware_image(cli, image):
    u = mk_unit(cli)
    err(cli("module", "create",
            stdin={"unit_uuid": u["uuid"], "component_type": "pcie", "firmware_image": image}),
        "invalid_image", image)
    assert ok(cli("module", "list"))["modules"] == []


def test_get_flash_nonexistent_not_found(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    err(cli("module", "get", MISSING), "not_found", MISSING)
    err(cli("module", "flash", MISSING, "--image", IMG_A), "not_found", MISSING)


@pytest.mark.parametrize("image,category", [
    pytest.param("not-a-uuid", "invalid_image", id="invalid-format"),
    pytest.param("AAAAAAAA-1111-4222-8333-444444444444", "invalid_image", id="uppercase-uuid"),
    pytest.param(IMG_UNKNOWN, "flash_failed", id="unknown-image"),
])
def test_flash_bad_image(cli, image, category):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    err(cli("module", "flash", target["uuid"], "--image", image), category, image)
    assert ok(cli("module", "get", target["uuid"])) == target


def test_flash_invalid_image_precedes_not_found(cli):
    err(cli("module", "flash", MISSING, "--image", "NOT-A-UUID"), "invalid_image", "NOT-A-UUID")


def test_flash_requires_stored_image(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"])
    err(cli("module", "flash", target["uuid"], "--image", IMG_A), "flash_failed", IMG_A)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    assert ok(cli("module", "flash", target["uuid"], "--image", IMG_A))["firmware_image"] == IMG_A


def test_flash_unknown_image_rejected_consistently(cli):
    u = mk_unit(cli)
    a = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    b = mk_module(cli, u["uuid"])
    for m in (a, b, a, b):
        err(cli("module", "flash", m["uuid"], "--image", IMG_B), "flash_failed", IMG_B)


def test_tag_create_requires_module(cli):
    err(cli("tag", "create", stdin={"module_uuid": MISSING, "key": "k", "value": "v"}),
        "not_found", MISSING)
    assert ok(cli("tag", "list"))["tags"] == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_tag_get_delete_nonexistent(cli, op):
    err(cli("tag", op, MISSING), "not_found", MISSING)


def test_tag_delete_removes_from_get_and_list(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"])
    t = ok(cli("tag", "create", stdin={"module_uuid": m["uuid"], "key": "env", "value": "prod"}))
    assert ok(cli("tag", "delete", t["uuid"])) == {"deleted": 1, "revision": "1.0"}
    err(cli("tag", "get", t["uuid"]), "not_found", t["uuid"])
    assert ok(cli("tag", "list"))["tags"] == []
