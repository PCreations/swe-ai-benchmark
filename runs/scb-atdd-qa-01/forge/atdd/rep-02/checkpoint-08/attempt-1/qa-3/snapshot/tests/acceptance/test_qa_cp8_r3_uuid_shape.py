"""Checkpoint 8, QA round 3: "blueprint get uuid shaped name uses uuid lookup".

Corrected in the implementation phase. The test phase assumed that UUID
detection in `blueprint get` is case-insensitive. That contradicts the
specification as encoded in the earlier spec-derived test
`test_revision.py::test_uppercase_uuid_is_treated_as_name`: a UUID in this
program is the lowercase canonical form (the same rule that makes an
uppercase firmware image `invalid_image` in checkpoint 6), and an uppercase
UUID-shaped argument is a *name*. Name lookup requires revision 1.2.

These tests pin that consistent behaviour down:

- a lowercase UUID-shaped name is always looked up as a uuid (not_found even
  though a blueprint has that name), at every revision;
- a mixed/uppercase UUID-shaped name is a name: found at >= 1.2 and
  `revision_too_low` below.
"""
import pytest

from conftest import assert_error
from test_module_tag import ok, run

UPPER_NAMES = [
    "ABCDEF12-3456-4789-ABCD-EF0123456789",
    "AbCdEf12-3456-4789-aBcD-eF0123456789",
    "12345678-1234-1234-1234-123456789ABC",
]
LOWER_NAME = "12345678-1234-1234-1234-123456789abc"


def bp(name):
    return {"name": name, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


@pytest.mark.parametrize("rev", ["1.0", "1.1", "1.2", "latest"])
def test_lowercase_uuid_shaped_name_uses_uuid_lookup(forge, rev):
    created = ok(run(forge, "blueprint", "create", stdin=bp(LOWER_NAME)))
    r = run(forge, "blueprint", "get", LOWER_NAME, "--revision", rev)
    body = assert_error(r, "not_found")
    assert body["revision"] == ("1.2" if rev == "latest" else rev), body
    got = ok(run(forge, "blueprint", "get", created["uuid"], "--revision", rev))
    assert got["name"] == LOWER_NAME


@pytest.mark.parametrize("name", UPPER_NAMES, ids=["upper", "mixed", "upper-tail"])
@pytest.mark.parametrize("rev", ["1.2", "latest"])
def test_mixed_case_uuid_shaped_name_is_name_lookup(forge, name, rev):
    created = ok(run(forge, "blueprint", "create", stdin=bp(name)))
    r = run(forge, "blueprint", "get", name, "--revision", rev)
    got = ok(r)
    assert got["uuid"] == created["uuid"]
    assert r.raw["revision"] == "1.2"


@pytest.mark.parametrize("rev", ["1.0", "1.1"])
def test_mixed_case_uuid_shaped_name_below_1_2_is_revision_too_low(forge, rev):
    name = UPPER_NAMES[0]
    ok(run(forge, "blueprint", "create", stdin=bp(name)))
    r = run(forge, "blueprint", "get", name, "--revision", rev)
    body = assert_error(r, "revision_too_low")
    assert body["revision"] == rev, body
