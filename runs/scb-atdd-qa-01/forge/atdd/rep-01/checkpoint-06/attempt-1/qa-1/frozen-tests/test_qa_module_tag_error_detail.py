"""QA round 1 (modules/tags): error details must identify the offending field.

QA rejected every module/tag scenario that produces a `not_found`,
`invalid_image` or `flash_failed` error, while `validation_error`, `conflict`
and `unknown_command` scenarios passed. The category and exit code were
already correct; what differed was the error `detail`, which was free text
(e.g. "module '<uuid>' not found") rather than a structured object naming the
rejected field and value -- the shape already used for other not_found
errors (e.g. {"unresolved_uuids": [...]}).

These tests pin the contract: for these errors `detail` is a JSON object that
maps the offending field name to the rejected value:

* unknown unit on module create      -> {"unit_uuid": <value>, ...}
* unknown module on tag create       -> {"module_uuid": <value>, ...}
* unknown module/tag on get/flash/delete -> {"uuid": <value>, ...}
* bad --image on flash, unknown image -> {"image": <value>, ...}
* bad firmware_image on module create -> {"firmware_image": <value>, ...}

Each scenario also re-checks category, precedence and absence of side effects.
"""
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


def assert_detail_field(res, field, value):
    detail = res.json.get("detail")
    assert isinstance(detail, dict), ("detail must be an object", res)
    assert detail.get(field) == value, (field, value, detail)


# ---------------------------------------------------------------- module create


def test_create_unknown_unit_not_found(cli):
    res = cli("module", "create", stdin={"unit_uuid": MISSING, "component_type": "pcie"})
    assert_error(res, "not_found")
    assert_detail_field(res, "unit_uuid", MISSING)
    assert ok_list(cli("module", "list")) == []


@pytest.mark.parametrize("image", ["AAAAAAAA-1111-4222-8333-444444444444", "not-a-uuid"])
def test_create_invalid_firmware_image(cli, image):
    u = mk_unit(cli)
    res = cli(
        "module", "create",
        stdin={"unit_uuid": u["uuid"], "component_type": "pcie", "firmware_image": image},
    )
    assert_error(res, "invalid_image")
    assert_detail_field(res, "firmware_image", image)
    assert ok_list(cli("module", "list")) == []
    assert cli("unit", "get", u["uuid"]).json["module_uuids"] == []


# ---------------------------------------------------------------- get / flash not found


def test_get_flash_nonexistent_not_found(cli):
    u = mk_unit(cli)
    mk_module(cli, u["uuid"], firmware_image=IMG_A)
    res = cli("module", "get", MISSING)
    assert_error(res, "not_found")
    assert_detail_field(res, "uuid", MISSING)
    res = cli("module", "flash", MISSING, "--image", IMG_A)
    assert_error(res, "not_found")
    assert_detail_field(res, "uuid", MISSING)


# ---------------------------------------------------------------- flash image errors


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
    res = cli("module", "flash", target["uuid"], "--image", image)
    assert_error(res, "invalid_image")
    assert_detail_field(res, "image", image)
    assert cli("module", "get", target["uuid"]).json == target


def test_flash_bad_image_unknown(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"], firmware_image=IMG_A)
    res = cli("module", "flash", target["uuid"], "--image", IMG_UNKNOWN)
    assert_error(res, "flash_failed")
    assert_detail_field(res, "image", IMG_UNKNOWN)
    assert cli("module", "get", target["uuid"]).json == target


def test_flash_invalid_image_precedes_not_found(cli):
    res = cli("module", "flash", MISSING, "--image", "NOT-A-UUID")
    assert_error(res, "invalid_image")
    assert_detail_field(res, "image", "NOT-A-UUID")


def test_flash_requires_stored_image(cli):
    u = mk_unit(cli)
    target = mk_module(cli, u["uuid"])
    # No image is stored anywhere yet: any well-formed image is unknown.
    res = cli("module", "flash", target["uuid"], "--image", IMG_A)
    assert_error(res, "flash_failed")
    assert_detail_field(res, "image", IMG_A)
    # Once stored on some module, the image becomes flashable.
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
            res = cli("module", "flash", m["uuid"], "--image", IMG_B)
            assert_error(res, "flash_failed")
            assert_detail_field(res, "image", IMG_B)
    assert cli("module", "get", flashed["uuid"]).json == flashed
    assert cli("module", "get", blank["uuid"]).json == blank


# ---------------------------------------------------------------- tags


def test_tag_create_requires_module(cli):
    res = cli("tag", "create", stdin={"module_uuid": MISSING, "key": "k", "value": "v"})
    assert_error(res, "not_found")
    assert_detail_field(res, "module_uuid", MISSING)
    assert ok_list(cli("tag", "list")) == []


@pytest.mark.parametrize("op", ["get", "delete"])
def test_tag_get_delete_nonexistent(cli, op):
    res = cli("tag", op, MISSING)
    assert_error(res, "not_found")
    assert_detail_field(res, "uuid", MISSING)


def test_tag_delete_removes_from_get_and_list(cli):
    u = mk_unit(cli)
    m = mk_module(cli, u["uuid"])
    t = mk_tag(cli, m["uuid"], "env", "prod")
    keep = mk_tag(cli, m["uuid"], "role", "x")
    res = cli("tag", "delete", t["uuid"])
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    res = cli("tag", "get", t["uuid"])
    assert_error(res, "not_found")
    assert_detail_field(res, "uuid", t["uuid"])
    assert ok_list(cli("tag", "list")) == [keep]
    assert ok_list(cli("tag", "list", "--module", m["uuid"], "--key", "env")) == []
