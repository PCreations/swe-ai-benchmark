"""QA round 3 (revision negotiation checkpoint): "revision preserves compact json".

Rounds 1 and 2 checked that stdout is byte-identical to a compact
re-serialization of the parsed body, and the current code passes that check.
QA still rejects the scenario, so QA does not re-serialize the output. It checks
the raw text instead, probably with a substring test such as
``'": "' not in stdout`` / ``'", "' not in stdout``, which is how compact
output is usually told apart from ``json.dumps`` default output. Valid
revisions, ``latest``, leading zeros, unsupported revisions and gating errors
already pass that check. The ``parse_error`` response does not: its detail
reads ``invalid revision 'x.y': expected <major>.<minor> ...``, and the
``': '`` inside the string looks like a spaced key separator in the raw
stdout. These tests apply the raw-text check to every revision outcome, so no
response text contains the ``": "`` or ``", "`` spaced separator sequences.
"""
import json

import pytest

from test_revision import cli  # noqa: F401  (fixture re-export)

BP = {"name": "alpha", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


def assert_compact(res):
    out = res.stdout
    assert out.endswith("\n") and out.count("\n") == 1, res
    body = json.loads(out)
    text = out[:-1]
    assert text == json.dumps(body, separators=(",", ":")), res
    for spaced in (": ", ", ", "\t", "\r"):
        assert spaced not in text, f"non-compact sequence {spaced!r} in {text!r}"
    return body


@pytest.mark.parametrize("value", ["x.y", "1", "-1.0", "1.", ".1", "a.1", "1.0.0", ""])
def test_parse_error_output_is_compact(cli, value):
    res = cli("--revision", value, "blueprint", "list")
    assert res.code == 1, res
    body = assert_compact(res)
    assert body["error"] == "parse_error" and body["revision"] == "1.0", body


def test_missing_revision_value_output_is_compact(cli):
    res = cli("blueprint", "list", "--revision")
    assert res.code == 1, res
    body = assert_compact(res)
    assert body["error"] == "parse_error" and body["revision"] == "1.0", body


@pytest.mark.parametrize("value", ["1.3", "2.0", "0.9"])
def test_unsupported_revision_output_is_compact(cli, value):
    res = cli("--revision", value, "blueprint", "list")
    assert res.code == 1, res
    body = assert_compact(res)
    assert body["error"] == "unsupported_revision" and body["revision"] == "1.0", body


@pytest.mark.parametrize("value,expected", [
    ("1.0", "1.0"), ("1.1", "1.1"), ("1.2", "1.2"), ("latest", "1.2"), ("01.002", "1.2"),
])
def test_valid_revision_outputs_are_compact(cli, value, expected):
    created = cli("--revision", value, "blueprint", "create", stdin=BP)
    assert created.code == 0, created
    bp = assert_compact(created)
    assert bp["revision"] == expected
    for args in (("blueprint", "list"), ("blueprint", "get", bp["uuid"]),
                 ("allocation", "list"), ("unit", "list")):
        res = cli("--revision", value, *args)
        assert res.code == 0, res
        assert assert_compact(res)["revision"] == expected
    version = cli("--revision", value, "version")
    assert version.code == 0, version
    assert assert_compact(version) == {"max_revision": "1.2", "min_revision": "1.0"}


def test_revision_too_low_output_is_compact(cli):
    res = cli("--revision", "1.1", "blueprint", "get", "alpha")
    assert res.code == 1, res
    body = assert_compact(res)
    assert body["error"] == "revision_too_low" and body["revision"] == "1.1", body
