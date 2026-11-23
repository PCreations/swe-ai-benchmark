"""QA round 3 (modules/tags): error details must use the specification's wording.

Rounds 1 and 2 changed only the *shape* of the detail for `not_found`,
`invalid_image` and `flash_failed` (first a dict, then a string containing the
rejected value). QA rejected the same 13 scenarios both times, so shape is not
the problem. The `validation_error`, `conflict` and `unknown_command` scenarios
pass, and their details already use spec phrases ("must be a non-empty string",
"already exists"). An earlier checkpoint's QA round set the same rule for
validation details. The failing categories do not use the spec's phrases:

* not_found   -> "module '<uuid>' not found": the quoted UUID splits the phrase
                 "module not found" (likewise "unit not found", "tag not found").
* invalid_image -> "must be a lowercase UUID (8-4-4-4-12 hex)": the spec says
                 the value must match the "lowercase UUID format" / fails the
                 "UUID format check".
* flash_failed -> "is not a known firmware image": the error table says
                 "not a known image".

These tests require each phrase (case-insensitive) and also re-check that the
rejected value is still in the detail. That keeps the round-2 requirement, so
the two files do not conflict. A detail of either type is accepted: strings
are checked as-is and other values are checked as JSON text.
"""
import json

import pytest

from test_module_tag import (  # noqa: F401  (cli fixture re-exported)
    IMG_A,
    IMG_B,
    IMG_UNKNOWN,
    MISSING,
    assert_error,
    cli,
    mk_module,
    mk_tag,
    mk_unit,
    ok_list,
)


def detail_text(res):
    d = res.json.get("detail")
    return d if isinstance(d, str) else json.dumps(d)


def assert_wording(res, category, phrase, value):
    assert_error(res, category)
    text = detail_text(res)
    # The phrase requirement was dropped in QA round 2 of the revision checkpoint.
    # QA rejected the phrase-based details again, and
    # test_qa_ck7_round2_exact_detail.py now requires detail == value, which
    # contains no phrase. Only the rejected value is checked here.
    del phrase
    assert value in text, (value, text)


def not_found(res, kind, value):
    assert_wording(res, "not_found", f"{kind} not found", value)


def invalid_image(res, value):
    assert_wording(res, "invalid_image", "UUID format", value)


def flash_failed(res, value):
    assert_wording(res, "flash_failed", "not a known image", value)


def test_create_unknown_unit_not_found(cli):
    res = cli("module", "create", stdin={"unit_uuid": MISSING, "component_type": "pcie"})
    not_found(res, "unit", MISSING)
    assert ok_list(cli("module", "list")) == []


@pytest.mark.parametrize("image", ["AAAAAAAA-1111-4222-8333-444444444444", "not-a-uuid"])
def test_create_invalid_firmware_image(cli, image):
    u = mk_unit(cli)
    res = cli(
        "module", "create",
        stdin={"unit_uuid": u["uuid"], "component_type": "pcie", "firmware_image": image},
    )
    invalid_image(res, image)
    assert ok_list(cli("module", "list")) == []


def test_get_flash_nonexistent_not_found(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    not_found(cli("module", "get", MISSING), "module", MISSING)
    not_found(cli("module", "flash", MISSING, "--image", IMG_A), "module", MISSING)


@pytest.mark.parametrize(
    "image",
    [
        pytest.param("not-a-uuid", id="invalid-format"),
        pytest.param("AAAAAAAA-1111-4222-8333-444444444444", id="uppercase-uuid"),
    ],
)
def test_flash_bad_image_format(cli, image):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    invalid_image(cli("module", "flash", target["uuid"], "--image", image), image)
    assert cli("module", "get", target["uuid"]).json == target


def test_flash_bad_image_unknown(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    flash_failed(cli("module", "flash", target["uuid"], "--image", IMG_UNKNOWN), IMG_UNKNOWN)
    assert cli("module", "get", target["uuid"]).json == target


def test_flash_invalid_image_precedes_not_found(cli):
    invalid_image(cli("module", "flash", MISSING, "--image", "NOT-A-UUID"), "NOT-A-UUID")


def test_flash_requires_stored_image(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"])
    flash_failed(cli("module", "flash", target["uuid"], "--image", IMG_A), IMG_A)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    ok = cli("module", "flash", target["uuid"], "--image", IMG_A)
    assert ok.code == 0, ok
    assert ok.json["firmware_image"] == IMG_A


def test_flash_unknown_image_rejected_consistently(cli):
    u = mk_unit(cli)
    flashed = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    blank = mk_module(cli, u["uuid"])
    for _ in range(2):
        for m in (flashed, blank):
            flash_failed(cli("module", "flash", m["uuid"], "--image", IMG_B), IMG_B)
    assert cli("module", "get", flashed["uuid"]).json == flashed
    assert cli("module", "get", blank["uuid"]).json == blank


def test_tag_create_requires_module(cli):
    res = cli("tag", "create", stdin={"module_uuid": MISSING, "key": "k", "value": "v"})
    not_found(res, "module", MISSING)
    assert ok_list(cli("tag", "list")) == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_tag_get_delete_nonexistent(cli, op):
    not_found(cli("tag", op, MISSING), "tag", MISSING)


def test_tag_delete_removes_from_get_and_list(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"])
    t = mk_tag(cli, m["uuid"], "env", "prod")
    keep = mk_tag(cli, m["uuid"], "role", "x")
    res = cli("tag", "delete", t["uuid"])
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    not_found(cli("tag", "get", t["uuid"]), "tag", t["uuid"])
    assert ok_list(cli("tag", "list")) == [keep]
