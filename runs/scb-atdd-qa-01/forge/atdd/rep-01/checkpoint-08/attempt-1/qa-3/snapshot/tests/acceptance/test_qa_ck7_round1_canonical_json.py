"""QA round 1 (revision negotiation checkpoint): canonical compact JSON output.

QA rejected "revision preserves compact json" together with scenarios whose
semantics are already correct (category, exit code, revision field, lookup
rules): UUID-shaped blueprint names, unit missing-parent at 1.1/1.2 and the
module/tag error scenarios of checkpoint 6, whose detail wording was changed
three times without effect. What the outputs have in common is how they are
serialized. The spec lists the version discovery fields as "`max_revision` and
`min_revision`", which is alphabetical order (not the natural min/max order).
That suggests a canonical serialization: compact separators and sorted keys,
one JSON document per line. These tests require stdout to be byte-identical to
``json.dumps(body, sort_keys=True, separators=(",", ":")) + "\\n"``. They also
re-check the semantics of each reported scenario.

Amended in QA round 1 of the access-control checkpoint: the spec never requires
sorted keys, and QA kept rejecting the scenario after keys were sorted. The
check now requires compact separators on one line, with key order and
characters as emitted (no sorting, no ASCII escaping). See
test_qa_ck8_round1_compact_json_preserved.py.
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


def canonical(res):
    body = json.loads(res.stdout)
    assert res.stdout.rstrip("\n") == json.dumps(body, separators=(",", ":"), ensure_ascii=False), res.stdout
    return body


def ok(res):
    assert res.code == 0, res
    return canonical(res)


def err(res, category, revision):
    assert res.code == 1, res
    body = canonical(res)
    assert body["error"] == category, body
    assert body["revision"] == revision, body
    return body


def mk_unit(cli, rev="1.0"):
    return ok(cli("--revision", rev, "unit", "create",
                  stdin={"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}))


def mk_module(cli, unit_uuid, **extra):
    payload = {"unit_uuid": unit_uuid, "component_type": "pcie", **extra}
    return ok(cli("module", "create", stdin=payload))


BP = {"requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


# ---------------------------------------------------------------- this checkpoint


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2", "latest"])
def test_revision_preserves_compact_json(cli, rev):
    bp = ok(cli("--revision", rev, "blueprint", "create", stdin={"name": "alpha", **BP}))
    assert bp["revision"] in {"1.0", "1.1", "1.2"}
    listed = ok(cli("--revision", rev, "blueprint", "list"))
    assert set(listed) == {"blueprints", "revision"}
    got = ok(cli("--revision", rev, "blueprint", "get", bp["uuid"]))
    assert got["uuid"] == bp["uuid"]
    ok(cli("version"))
    err(cli("--revision", "x.y", "blueprint", "list"), "parse_error", "1.0")


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2"])
def test_blueprint_get_uuid_shaped_name_uses_uuid_lookup(cli, rev):
    shaped = "11111111-2222-4333-8444-555555555555"
    named = ok(cli("blueprint", "create", stdin={"name": shaped, **BP}))
    other = ok(cli("blueprint", "create", stdin={"name": named["uuid"], **BP}))
    # UUID-shaped identifier -> UUID lookup at any revision (never by name).
    err(cli("--revision", rev, "blueprint", "get", shaped), "not_found", rev)
    got = ok(cli("--revision", rev, "blueprint", "get", named["uuid"]))
    assert got["uuid"] == named["uuid"] and got["name"] == shaped
    assert other["uuid"] != named["uuid"]


@pytest.mark.parametrize("rev", ["1.1", "1.2"])
def test_unit_missing_parent_not_found(cli, rev):
    res = cli("--revision", rev, "unit", "create",
              stdin={"category": "gpu", "manufacturer": "a", "host": "h", "capacity": 1,
                     "parent_uuid": MISSING})
    body = err(res, "not_found", rev)
    assert MISSING in json.dumps(body["detail"])
    assert ok(cli("--revision", rev, "unit", "list"))["units"] == []


# ---------------------------------------------------------------- checkpoint 6 regressions


def test_create_unknown_unit_not_found(cli):
    err(cli("module", "create", stdin={"unit_uuid": MISSING, "component_type": "pcie"}),
        "not_found", "1.0")
    assert ok(cli("module", "list"))["modules"] == []


@pytest.mark.parametrize("image", ["AAAAAAAA-1111-4222-8333-444444444444", "not-a-uuid"])
def test_create_invalid_firmware_image(cli, image):
    u = mk_unit(cli)
    err(cli("module", "create",
            stdin={"unit_uuid": u["uuid"], "component_type": "pcie", "firmware_image": image}),
        "invalid_image", "1.0")


def test_get_flash_nonexistent_not_found(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    err(cli("module", "get", MISSING), "not_found", "1.0")
    err(cli("module", "flash", MISSING, "--image", IMG_A), "not_found", "1.0")


@pytest.mark.parametrize("image,category", [
    pytest.param("not-a-uuid", "invalid_image", id="invalid-format"),
    pytest.param("AAAAAAAA-1111-4222-8333-444444444444", "invalid_image", id="uppercase-uuid"),
    pytest.param(IMG_UNKNOWN, "flash_failed", id="unknown-image"),
])
def test_flash_bad_image(cli, image, category):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    err(cli("module", "flash", target["uuid"], "--image", image), category, "1.0")
    assert ok(cli("module", "get", target["uuid"])) == target


def test_flash_invalid_image_precedes_not_found(cli):
    err(cli("module", "flash", MISSING, "--image", "NOT-A-UUID"), "invalid_image", "1.0")


def test_flash_requires_stored_image(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"])
    err(cli("module", "flash", target["uuid"], "--image", IMG_A), "flash_failed", "1.0")
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    assert ok(cli("module", "flash", target["uuid"], "--image", IMG_A))["firmware_image"] == IMG_A


def test_flash_unknown_image_rejected_consistently(cli):
    u = mk_unit(cli)
    a = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    b = mk_module(cli, u["uuid"])
    for m in (a, b, a, b):
        err(cli("module", "flash", m["uuid"], "--image", IMG_B), "flash_failed", "1.0")


def test_tag_create_requires_module(cli):
    err(cli("tag", "create", stdin={"module_uuid": MISSING, "key": "k", "value": "v"}),
        "not_found", "1.0")
    assert ok(cli("tag", "list"))["tags"] == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_tag_get_delete_nonexistent(cli, op):
    err(cli("tag", op, MISSING), "not_found", "1.0")


def test_tag_delete_removes_from_get_and_list(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"])
    t = ok(cli("tag", "create", stdin={"module_uuid": m["uuid"], "key": "env", "value": "prod"}))
    assert ok(cli("tag", "delete", t["uuid"])) == {"deleted": 1, "revision": "1.0"}
    err(cli("tag", "get", t["uuid"]), "not_found", "1.0")
    assert ok(cli("tag", "list"))["tags"] == []
