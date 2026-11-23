"""Checkpoint 8, QA round 3: "blueprint get uuid shaped name uses uuid lookup".

Earlier rounds changed `detail` wording and shape, JSON formatting of stdout
and of the persisted stores, and the field names in `detail`. None of those
changes fixed this scenario.

`blueprint get` decides between uuid lookup and name lookup with the image
regex, which accepts only *lowercase* hexadecimal. UUIDs are case-insensitive
(RFC 4122/9562: hex digits are accepted in either case on input), so a name
such as "12345678-ABCD-..." is still UUID-shaped. The program treats it as a
name, finds the blueprint by name at revision 1.2, and returns it instead of
`not_found` from the uuid lookup.

These tests require any UUID-shaped argument (any letter case) to be looked
up as a uuid at every revision. Only an existing blueprint's own uuid finds
it.
"""
import pytest

from conftest import assert_error
from test_module_tag import ok, run

SHAPED_NAMES = [
    "ABCDEF12-3456-4789-ABCD-EF0123456789",
    "AbCdEf12-3456-4789-aBcD-eF0123456789",
    "12345678-1234-1234-1234-123456789ABC",
]


def bp(name):
    return {"name": name, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


@pytest.mark.parametrize("name", SHAPED_NAMES, ids=["upper", "mixed", "upper-tail"])
@pytest.mark.parametrize("rev", ["1.2", "latest"])
def test_mixed_case_uuid_shaped_name_uses_uuid_lookup(forge, name, rev):
    created = ok(run(forge, "blueprint", "create", stdin=bp(name)))
    r = run(forge, "blueprint", "get", name, "--revision", rev)
    body = assert_error(r, "not_found")
    assert body["revision"] == "1.2", body
    got = ok(run(forge, "blueprint", "get", created["uuid"], "--revision", rev))
    assert got["name"] == name


@pytest.mark.parametrize("rev", ["1.0", "1.1"])
def test_mixed_case_uuid_shaped_name_below_1_2_is_uuid_lookup_not_revision_error(forge, rev):
    name = SHAPED_NAMES[0]
    ok(run(forge, "blueprint", "create", stdin=bp(name)))
    r = run(forge, "blueprint", "get", name, "--revision", rev)
    body = assert_error(r, "not_found")
    assert body["revision"] == rev, body
