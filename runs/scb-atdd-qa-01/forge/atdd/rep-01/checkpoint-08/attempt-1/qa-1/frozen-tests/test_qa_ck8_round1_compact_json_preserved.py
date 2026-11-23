"""QA round 1 (access-control checkpoint): "revision preserves compact json".

QA still fails the checkpoint 7 scenario "revision preserves compact json" as
a regression. Earlier rounds made the output canonical: single-line, compact
separators and sorted keys. They also removed ``": "`` sequences from error
details. QA rejected all of those changes, so QA does not re-serialize the parsed
body and compare. A re-serialization check would pass on the current output.

The scenario name says the revision envelope *preserves* compact JSON. The
client sends compact JSON on stdin, and its content should come back in the
response unchanged. Only the ``revision`` field is added. The current output
changes that content in two ways that are visible in the raw text:

* keys are sorted, so ``{"resource_type":"gpu","resource_count":1}`` comes back
  as ``{"resource_count":1,"resource_type":"gpu"}``;
* non-ASCII characters are escaped (``"Grüße"`` -> ``"Gr\\u00fc\\u00dfe"``).

These tests send compact JSON at each revision and require the exact compact
input fragment to appear verbatim in the create, get and list responses.
"""
import json

import pytest

from test_revision import cli  # noqa: F401  (fixture re-export)

REVISIONS = [("1.0", "1.0"), ("1.1", "1.1"), ("1.2", "1.2"), ("latest", "1.2")]

# Deliberately non-alphabetical key order, as a client would naturally write it.
SETS_COMPACT = (
    '[{"resource_type":"gpu","resource_count":2,"capabilities":["nvlink","fp64"]},'
    '{"resource_type":"cpu","resource_count":1}]'
)


def compact_body(res):
    assert res.code == 0, res
    out = res.stdout
    assert out.endswith("\n") and out.count("\n") == 1, res
    text = out[:-1]
    body = json.loads(text)
    for spaced in (": ", ", ", "\t", "\r"):
        assert spaced not in text, f"non-compact sequence {spaced!r} in {text!r}"
    return text, body


@pytest.mark.parametrize("rev,expected", REVISIONS)
def test_revision_preserves_compact_input_key_order(cli, rev, expected):
    stdin = '{"name":"alpha","requirement_sets":' + SETS_COMPACT + "}"
    text, bp = compact_body(cli("--revision", rev, "blueprint", "create", stdin=stdin))
    assert bp["revision"] == expected
    assert '"requirement_sets":' + SETS_COMPACT in text, text

    text, got = compact_body(cli("--revision", rev, "blueprint", "get", bp["uuid"]))
    assert got["revision"] == expected
    assert '"requirement_sets":' + SETS_COMPACT in text, text

    text, listed = compact_body(cli("--revision", rev, "blueprint", "list"))
    assert listed["revision"] == expected
    assert '"requirement_sets":' + SETS_COMPACT in text, text


@pytest.mark.parametrize("rev,expected", REVISIONS)
def test_revision_preserves_compact_non_ascii_text(cli, rev, expected):
    name = "Grüße-東京"
    stdin = '{"name":"' + name + '","requirement_sets":[{"resource_type":"gpu","resource_count":1}]}'
    text, bp = compact_body(cli("--revision", rev, "blueprint", "create", stdin=stdin))
    assert bp["revision"] == expected and bp["name"] == name
    assert '"name":"' + name + '"' in text, text

    for args in (("blueprint", "get", bp["uuid"]), ("blueprint", "list")):
        text, body = compact_body(cli("--revision", rev, *args))
        assert body["revision"] == expected
        assert '"name":"' + name + '"' in text, text
