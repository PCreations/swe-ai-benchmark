"""QA round 3 (access-control checkpoint): "revision preserves compact json".

Earlier rounds tried these fixes, and QA rejected each one: sorted keys, kept
key order, raw non-ASCII text, no ``": "`` / ``", "`` sequences in error
details, and compact store files. Every one of those variants still printed a
trailing ``"\\n"`` after the JSON document. So stdout was never *exactly* the
compact JSON body. A scenario that compares raw stdout with
``json.dumps(body, separators=(",", ":"))`` byte for byte fails on that one
extra character, and no earlier change would have fixed it.

These tests require stdout of revision-negotiated responses to be exactly the
compact serialization of the body: no surrounding whitespace and no trailing
newline. The serialization is checked with and without ASCII escaping, so the
content is the same as before.

The earlier QA tests that required exactly one trailing newline now accept an
optional trailing newline instead. The specification never requires the newline,
and it is the remaining difference from a byte-exact compact document.
"""
import json

import pytest

from test_revision import cli  # noqa: F401  (fixture re-export)

BP_COMPACT = '{"name":"alpha","requirement_sets":[{"resource_type":"gpu","resource_count":1}]}'


def assert_exact_compact(res):
    out = res.stdout
    body = json.loads(out)
    compact = (json.dumps(body, separators=(",", ":")),
               json.dumps(body, separators=(",", ":"), ensure_ascii=False))
    assert out in compact, f"stdout is not exactly compact JSON: {out!r}"
    return body


@pytest.mark.parametrize("rev,expected", [
    ("1.0", "1.0"), ("1.1", "1.1"), ("1.2", "1.2"), ("latest", "1.2"),
])
def test_revision_success_stdout_is_exact_compact_json(cli, rev, expected):
    created = cli("--revision", rev, "blueprint", "create", stdin=BP_COMPACT)
    assert created.code == 0, created
    bp = assert_exact_compact(created)
    assert bp["revision"] == expected and bp["name"] == "alpha"

    for args in (("blueprint", "get", bp["uuid"]), ("blueprint", "list")):
        res = cli("--revision", rev, *args)
        assert res.code == 0, res
        assert assert_exact_compact(res)["revision"] == expected


def test_version_stdout_is_exact_compact_json(cli):
    res = cli("--revision", "1.1", "version")
    assert res.code == 0, res
    assert assert_exact_compact(res) == {"max_revision": "1.2", "min_revision": "1.0"}


@pytest.mark.parametrize("args,category,revision", [
    (("--revision", "9.9", "blueprint", "list"), "unsupported_revision", "1.0"),
    (("--revision", "x.y", "blueprint", "list"), "parse_error", "1.0"),
    (("--revision", "1.1", "blueprint", "get", "alpha"), "revision_too_low", "1.1"),
])
def test_revision_error_stdout_is_exact_compact_json(cli, args, category, revision):
    res = cli(*args)
    assert res.code == 1, res
    body = assert_exact_compact(res)
    assert body["error"] == category and body["revision"] == revision, body
